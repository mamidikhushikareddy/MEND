"""Create reproducible acceptance evidence using an isolated, temporary warehouse."""

import hashlib
import json
import platform
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from bfc.repair import RepairEngine, RepairError, _fingerprint

ROOT = Path(__file__).resolve().parents[1]
checks = []


def require(name, ok):
    checks.append(dict(name=name, passed=bool(ok)))
    if not ok:
        raise AssertionError(name)


with TemporaryDirectory() as folder:
    engine = RepairEngine(folder)
    source_file = ROOT / "examples" / "seattle-weather.csv"
    engine.bootstrap_demo(source_file)
    initial = engine.status()
    source = initial["sources"][0]
    p = engine.create_plan(source["source_id"], "2012-01-01", "2012-02-01")
    require("Public dataset contains 1461 source records", source["rows"] == 1461)
    require(
        "Equal total counts do not hide three damaged dates",
        initial["target"]["rows"] == 1461 and len(p["manifest"]["affected"]) == 3,
    )
    require(
        "Plan contains only affected dates",
        p["manifest"]["affected"] == ["2012-01-04", "2012-01-05", "2012-01-06"],
    )
    bad = engine.stage(p["plan_id"], "drop_row")
    require("Missing-row candidate fails validation", bad["status"] == "VALIDATION_FAILED")
    blocked = False
    try:
        engine.publish(p["plan_id"])
    except RepairError:
        blocked = True
    require("Invalid candidate cannot publish", blocked)
    staged = engine.stage(p["plan_id"])
    require("Correct candidate passes exact source comparison", staged["validation"]["valid"])
    with engine._con() as con:
        before = con.execute("SELECT * FROM fct_events ORDER BY 1,2,value").fetchall()
    engine.publish(p["plan_id"])
    matched = engine.create_plan(source["source_id"], "2012-01-01", "2012-02-01")
    require("Published target matches every selected source date", matched["status"] == "MATCHED")
    engine.rollback(p["plan_id"])
    with engine._con() as con:
        after = con.execute("SELECT * FROM fct_events ORDER BY 1,2,value").fetchall()
    require(
        "Rollback restores exact pre-publication records",
        _fingerprint(before) == _fingerprint(after),
    )
    require(
        "History preserves both publication and rollback",
        {"PUBLISHED", "ROLLED_BACK"} <= {x["action"] for x in engine.status()["events"]},
    )

report = dict(
    all_passed=True,
    checks=checks,
    python=sys.version.split()[0],
    platform=platform.platform(),
    duckdb=duckdb.__version__,
    original_repository="https://github.com/kattakeerthnareddy/backfill-captain",
    reference_commit="810b54a8b9e9f4c1d07789d52b4b0d360e31b953",
    source_csv_sha256=hashlib.sha256(source_file.read_bytes()).hexdigest(),
    code_sha256={
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted((ROOT / "src").rglob("*.py"))
    },
    scope="Local single-writer repair; deliberate target faults; no distributed claim",
)
dest = ROOT / "reports" / "repair_acceptance.json"
dest.parent.mkdir(exist_ok=True)
dest.write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps({"all_passed": True, "checks": len(checks), "report": str(dest)}, indent=2))
