"""Loopback-only HTTP interface to the serialized repair engine."""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import duckdb

from bfc.repair import RepairEngine, RepairError
from bfc.tabular import create_dataset, inspect_table

STATIC = Path(__file__).with_name("static")


def make_server(engine, port=8765):
    token = secrets.token_urlsafe(32)
    engines = {"default": engine}
    uploads = engine.root / "uploads"

    def workspace(workspace_id):
        if workspace_id == "default":
            return engine
        if len(workspace_id) != 32 or any(c not in "0123456789abcdef" for c in workspace_id):
            raise RepairError("Unknown workspace")
        if workspace_id not in engines:
            if not (uploads / workspace_id / ".ready").exists():
                raise RepairError("Workspace unavailable; select the demo or import again")
            engines[workspace_id] = RepairEngine(uploads / workspace_id)
        return engines[workspace_id]

    def workspaces():
        ids = ["default"] + sorted(
            p.name for p in uploads.glob("*") if p.is_dir() and (p / ".ready").exists()
        )
        result = []
        for wid in ids:
            current = workspace(wid).status()
            result.append(
                dict(
                    id=wid,
                    name=current["sources"][0]["name"]
                    if wid != "default" and current["sources"]
                    else "Included weather demo",
                )
            )
        return result

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, code, body, kind="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; "
                "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            if not isinstance(body, bytes):
                body = json.dumps(body, allow_nan=False).encode()
            self.wfile.write(body)

        def allowed(self, api=False):
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.headers.get("Host") not in hosts:
                self.send(403, {"error": "Use the loopback address shown at launch"})
                return False
            if api and not secrets.compare_digest(self.headers.get("X-BFC-Token", ""), token):
                self.send(403, {"error": "Missing local session token"})
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            if not self.allowed(parsed.path.startswith("/api/")):
                return
            try:
                active = workspace(self.headers.get("X-BFC-Workspace", "default"))
                if parsed.path == "/api/workspaces":
                    self.send(200, workspaces())
                elif parsed.path == "/api/status":
                    self.send(200, active.status())
                elif parsed.path == "/api/export-target":
                    self.send(200, active.export_target_csv(), "text/csv; charset=utf-8")
                elif parsed.path in ("/api/preview", "/api/report"):
                    plan_id = parse_qs(parsed.query).get("id", [""])[0]
                    self.send(200, active.preview(plan_id))
                elif parsed.path == "/":
                    body = (
                        (STATIC / "index.html")
                        .read_text(encoding="utf-8")
                        .replace("__LOCAL_TOKEN__", token)
                    )
                    self.send(200, body.encode(), "text/html; charset=utf-8")
                elif parsed.path == "/architecture":
                    self.send(
                        200, (STATIC / "architecture.html").read_bytes(), "text/html; charset=utf-8"
                    )
                elif parsed.path in ("/app.js", "/bootstrap.js", "/style.css"):
                    kind = (
                        "text/javascript; charset=utf-8"
                        if parsed.path.endswith(".js")
                        else "text/css; charset=utf-8"
                    )
                    self.send(200, (STATIC / parsed.path[1:]).read_bytes(), kind)
                else:
                    self.send(404, {"error": "Not found"})
            except (RepairError, ValueError) as exc:
                self.send(400, {"error": str(exc)})
            except duckdb.Error:
                self.send(409, {"error": "Database is unavailable or locked by another process"})

        def do_POST(self):
            if not self.allowed(True):
                return
            origin = self.headers.get("Origin")
            valid_origins = {
                f"http://127.0.0.1:{self.server.server_port}",
                f"http://localhost:{self.server.server_port}",
            }
            if origin is not None and origin not in valid_origins:
                self.send(403, {"error": "Cross-origin changes are not accepted"})
                return
            try:
                if self.headers.get_content_type() != "application/json":
                    raise RepairError("Use an application/json request")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 20_000_000:
                    raise RepairError("Request must be between 1 byte and 20 MB")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise RepairError("Request must be an object")
                route = urlparse(self.path).path
                active = workspace(self.headers.get("X-BFC-Workspace", "default"))
                if route == "/api/inspect":
                    result = inspect_table(data["csv"])
                elif route == "/api/workspaces":
                    wid = uuid.uuid4().hex
                    child = RepairEngine(uploads / wid)
                    try:
                        sid = create_dataset(
                            child,
                            data["source_csv"],
                            data.get("target_csv"),
                            data.get("name", "Uploaded data"),
                            data["key_column"],
                            data.get("date_column", ""),
                            data.get("date_format", "iso"),
                        )
                    except Exception:
                        shutil.rmtree(uploads / wid)
                        raise
                    (uploads / wid / ".ready").write_text("ready", encoding="utf-8")
                    engines[wid] = child
                    result = dict(workspace_id=wid, source_id=sid)
                elif route == "/api/import":
                    sid = active.import_source(data["csv"], data.get("name", "Imported CSV"))
                    result = dict(source_id=sid)
                elif route == "/api/plan":
                    result = active.create_plan(data["source_id"], data["start"], data["end"])
                elif route == "/api/stage":
                    result = active.stage(data["plan_id"], data.get("fault", "none"))
                elif route == "/api/publish":
                    result = active.publish(data["plan_id"])
                elif route == "/api/rollback":
                    result = active.rollback(data["plan_id"])
                elif route == "/api/corrupt-demo":
                    active.corrupt_demo()
                    result = dict(injected=True)
                else:
                    self.send(404, {"error": "Not found"})
                    return
                self.send(200, result)
            except (RepairError, ValueError, TypeError, KeyError, AttributeError) as exc:
                self.send(400, {"error": str(exc)})
            except duckdb.Error:
                self.send(
                    409,
                    {"error": "Database operation could not complete; reload and inspect state"},
                )

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.session_token = token
    return server


def main():
    parser = argparse.ArgumentParser(description="Backfill Captain repair workbench")
    parser.add_argument("--data-dir", default="data/repair-workbench")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    parser.add_argument(
        "--demo", action="store_true", help="Initialize the included weather repair drill"
    )
    args = parser.parse_args()
    engine = RepairEngine(args.data_dir)
    if args.demo:
        examples = Path(__file__).resolve().parents[3] / "examples"
        metadata = json.loads(
            (examples / "seattle-weather-source.json").read_text(encoding="utf-8")
        )
        engine.bootstrap_demo(examples / "seattle-weather.csv", metadata)
    server = make_server(engine, args.port)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Backfill Captain: {url}", flush=True)
    print(
        f"Local data: {engine.root}\nSingle publication writer. Press Ctrl+C to stop.", flush=True
    )
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
