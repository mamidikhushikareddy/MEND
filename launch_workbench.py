"""Launch the source in this extracted project, even if another copy is installed."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

if __name__ == "__main__":
    if "--check" in sys.argv:
        import importlib.metadata
        import tempfile

        from bfc.repair import RepairEngine
        from bfc.workbench.server import STATIC, make_server

        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            engine = RepairEngine(temp)
            server = make_server(engine, 0)
            port = server.server_port
            server.server_close()
        report = {
            "python": sys.version.split()[0],
            "project": str(ROOT),
            "duckdb": importlib.metadata.version("duckdb"),
            "assets_present": all(
                (STATIC / name).exists()
                for name in ["index.html", "app.js", "bootstrap.js", "style.css"]
            ),
            "dataset_present": (ROOT / "examples/seattle-weather.csv").exists(),
            "database_open": True,
            "loopback_bind": port > 0,
        }
        print(json.dumps(report, indent=2))
        sys.exit(
            0
            if all(
                report[k]
                for k in ["assets_present", "dataset_present", "database_open", "loopback_bind"]
            )
            else 1
        )
    else:
        from bfc.workbench.server import main

        main()
