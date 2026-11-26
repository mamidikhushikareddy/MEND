import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from bfc.repair import RepairEngine
from bfc.workbench.server import make_server


@pytest.fixture
def server(tmp_path):
    engine = RepairEngine(tmp_path)
    http = make_server(engine, 0)
    thread = threading.Thread(target=http.serve_forever)
    thread.start()
    yield http
    http.shutdown()
    thread.join()
    http.server_close()


def request(server, path, body=None, token=True, origin=None):
    headers = {}
    if token:
        headers["X-BFC-Token"] = server.session_token
    if body is not None:
        headers["Content-Type"] = "application/json"
    if origin:
        headers["Origin"] = origin
    req = Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with urlopen(req, timeout=15) as response:
        return response.status, response.read()


def test_http_repair_and_rollback_workflow(server):
    code, page = request(server, "/")
    assert code == 200 and server.session_token.encode() in page
    for path in ["/app.js", "/style.css"]:
        assert request(server, path)[0] == 200
    _, data = request(
        server,
        "/api/import",
        dict(name="source.csv", csv="event_date,event_id,value\n2025-01-01,1,10\n"),
    )
    sid = json.loads(data)["source_id"]
    _, data = request(
        server, "/api/plan", dict(source_id=sid, start="2025-01-01", end="2025-01-02")
    )
    pid = json.loads(data)["plan_id"]
    _, data = request(server, "/api/stage", dict(plan_id=pid))
    assert json.loads(data)["status"] == "STAGED"
    _, data = request(server, "/api/preview?id=" + pid)
    assert json.loads(data)["can_publish"]
    _, data = request(server, "/api/publish", dict(plan_id=pid))
    assert json.loads(data)["status"] == "PUBLISHED"
    _, data = request(server, "/api/report?id=" + pid)
    assert json.loads(data)["can_rollback"]
    _, data = request(server, "/api/rollback", dict(plan_id=pid))
    assert json.loads(data)["status"] == "ROLLED_BACK"


def test_missing_token_and_cross_origin_changes_are_rejected(server):
    with pytest.raises(HTTPError) as error:
        request(server, "/api/status", token=False)
    assert error.value.code == 403
    with pytest.raises(HTTPError) as error:
        request(server, "/api/plan", {}, origin="https://example.invalid")
    assert error.value.code == 403


def test_bad_source_and_invalid_publication_fail_without_target_changes(server):
    with pytest.raises(HTTPError) as error:
        request(server, "/api/import", dict(csv="invalid", name="bad.csv"))
    assert error.value.code == 400
    with pytest.raises(HTTPError) as error:
        request(server, "/api/publish", dict(plan_id="missing"))
    assert error.value.code == 400
    _, body = request(server, "/api/status")
    assert json.loads(body)["target"]["rows"] == 0


def test_uploaded_workspace_isolated_from_default_target(server):
    _, body = request(server, "/api/inspect", dict(csv="id,name\n001,Asha\n"))
    assert json.loads(body)["columns"] == ["id", "name"]
    _, body = request(
        server,
        "/api/workspaces",
        dict(
            source_csv="id,name\n001,Asha\n",
            target_csv="id,name\n001,wrong\n",
            key_column="id",
            name="User orders",
        ),
    )
    wid = json.loads(body)["workspace_id"]
    req = Request(
        f"http://127.0.0.1:{server.server_port}/api/status",
        headers={"X-BFC-Token": server.session_token, "X-BFC-Workspace": wid},
    )
    with urlopen(req) as response:
        assert json.loads(response.read())["target"]["rows"] == 1
    _, body = request(server, "/api/status")
    assert json.loads(body)["target"]["rows"] == 0
    _, body = request(server, "/api/workspaces")
    assert any(w["id"] == wid for w in json.loads(body))
