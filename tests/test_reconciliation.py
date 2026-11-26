from datetime import datetime, timedelta

import duckdb
import pytest
from typer.testing import CliRunner

from bfc.cli import app
from bfc.demo_task import ensure_target, make_task
from bfc.executor import run_job
from bfc.ledger import Ledger
from bfc.planner import plan
from bfc.reconcile import reconcile_demo


def test_multiday_partial_chunk_replay_and_partition_invariance(tmp_path):
    start, end = datetime(2025, 1, 1), datetime(2025, 1, 6)
    targets = []
    for size in (1, 3):
        db = str(tmp_path / f"w{size}.duckdb")
        ensure_target(db)
        ledger = Ledger(tmp_path / f"l{size}.db")
        ledger.register(plan("j", start, end, timedelta(days=size)))
        task = make_task(db, rows_per_day=10)
        run_job(ledger, "j", task)
        assert reconcile_demo(db, start.isoformat(), end.isoformat(), 10)["valid"]
        with duckdb.connect(db) as con:
            before = con.execute("SELECT * FROM fct_events ORDER BY 1, 2").fetchall()
        task("j", start.isoformat(), (start + timedelta(days=size)).isoformat())
        with duckdb.connect(db) as con:
            after = con.execute("SELECT * FROM fct_events ORDER BY 1, 2").fetchall()
        assert before == after
        targets.append(after)
    assert targets[0] == targets[1]


def test_uneven_days_with_correct_global_total_are_rejected(tmp_path):
    db = str(tmp_path / "w.duckdb")
    ensure_target(db)
    make_task(db, 10)("j", "2025-01-01", "2025-01-03")
    with duckdb.connect(db) as con:
        con.execute("UPDATE fct_events SET event_date='2025-01-02', event_id=100 "
                    "WHERE event_date='2025-01-01' AND event_id=1")
    result = reconcile_demo(db, "2025-01-01", "2025-01-03", 10)
    assert result["rows"] == result["expected_rows"] == 20
    assert result["present_days"] == result["expected_days"] == 2
    assert result["duplicate_keys"] == 0
    assert not result["valid"]
    assert [d["rows"] for d in result["days"]] == [9, 11]


def test_missing_duplicate_and_null_rows_are_reported(tmp_path):
    db = str(tmp_path / "w.duckdb")
    ensure_target(db)
    with duckdb.connect(db) as con:
        con.execute("INSERT INTO fct_events VALUES "
                    "('2025-01-01',1,1),('2025-01-01',1,NULL)")
    result = reconcile_demo(db, "2025-01-01", "2025-01-03", 2)
    assert not result["valid"]
    assert result["days"][0]["duplicate_keys"] == 1
    assert result["days"][0]["null_rows"] == 1
    assert result["days"][1]["rows"] == 0


def test_duplicates_outside_requested_window_do_not_fail_check(tmp_path):
    db = str(tmp_path / "w.duckdb")
    ensure_target(db)
    make_task(db, 2)("j", "2025-01-01", "2025-01-02")
    with duckdb.connect(db) as con:
        con.execute("INSERT INTO fct_events VALUES "
                    "('2024-01-01',1,1),('2024-01-01',1,1)")
    assert reconcile_demo(db, "2025-01-01", "2025-01-02", 2)["valid"]


@pytest.mark.parametrize("start,end,count", [
    ("2025-01-02", "2025-01-01", 2),
    ("2025-01-01", "2025-01-02", 0),
    ("2025-01-01T12:00:00", "2025-01-02", 2),
    ("2025-01-01T00:00:00+00:00", "2025-01-02T00:00:00+00:00", 2),
])
def test_invalid_reconciliation_input_rejected(tmp_path, start, end, count):
    with pytest.raises(ValueError):
        reconcile_demo(tmp_path / "missing.duckdb", start, end, count)


def test_missing_target_is_not_created(tmp_path):
    db = tmp_path / "missing.duckdb"
    with pytest.raises(FileNotFoundError):
        reconcile_demo(db, "2025-01-01", "2025-01-02", 2)
    assert not db.exists()


def test_cli_json_report_and_collision_incomplete_exit(tmp_path):
    runner = CliRunner()
    db, lp = tmp_path / "w.duckdb", tmp_path / "l.db"
    ensure_target(str(db))
    ledger = Ledger(lp)
    ledger.register(plan("demo_backfill", datetime(2025, 1, 1),
                         datetime(2025, 1, 2), timedelta(days=1)))
    ledger.acquire_window_lease("demo_backfill", "2025-01-01T00:00:00",
                                "2025-01-02T00:00:00", "live-load")
    out = runner.invoke(app, ["run", "--ledger", str(lp), "--target-db", str(db)])
    assert out.exit_code == 2 and "INCOMPLETE" in out.output
    report = tmp_path / "nested" / "report.json"
    out = runner.invoke(app, ["verify", "--target-db", str(db), "--start", "2025-01-01",
                             "--end", "2025-01-02", "--report", str(report)])
    assert out.exit_code == 1 and report.exists()
    assert '"valid": false' in report.read_text()
    out = runner.invoke(app, ["verify", "--target-db", str(db), "--report", str(db)])
    assert out.exit_code == 2
    assert db.read_bytes()[:6] != b'{"start'


def test_empty_job_exits_incomplete(tmp_path):
    result = CliRunner().invoke(app, ["run", "--ledger", str(tmp_path / "l.db"),
                                     "--target-db", str(tmp_path / "w.duckdb")])
    assert result.exit_code == 2 and "INCOMPLETE" in result.output
