from concurrent.futures import ThreadPoolExecutor

import pytest

from bfc.repair import RepairEngine, RepairError, _fingerprint, parse_source

CSV = "event_date,event_id,value\n2025-01-01,1,10\n2025-01-01,2,20\n2025-01-03,3,30\n"


@pytest.fixture
def engine(tmp_path):
    return RepairEngine(tmp_path / "repair")


def rows(engine):
    with engine._con() as con:
        return con.execute("SELECT * FROM fct_events ORDER BY 1,2,value").fetchall()


def seed(engine, records):
    with engine._con() as con:
        if records:
            con.executemany("INSERT INTO fct_events VALUES (?,?,?)", records)


def prepare(engine, text=CSV):
    sid = engine.import_source(text, "fixture.csv")
    return engine.create_plan(sid, "2025-01-01", "2025-01-04")


def test_only_damaged_partitions_are_staged_with_existing_ledger(engine):
    seed(engine, [("2025-01-01", 1, 10), ("2025-01-01", 2, 20), ("2025-01-03", 3, 999)])
    p = prepare(engine)
    assert p["manifest"]["affected"] == ["2025-01-03"]
    report = p["manifest"]["partitions"]
    assert report[1]["valid"] and report[1]["expected_rows"] == 0
    assert report[2]["changed_values"] == 1
    p = engine.stage(p["plan_id"])
    assert p["status"] == "STAGED" and p["validation"]["valid"]
    import sqlite3

    with sqlite3.connect(engine.ledger_path) as con:
        assert con.execute("SELECT count(*) FROM chunks").fetchone()[0] == 1
        assert con.execute("SELECT state FROM chunks").fetchone()[0] == "succeeded"


def test_plan_and_source_identities_are_repeatable(engine):
    p = prepare(engine)
    same = prepare(engine)
    assert p["plan_id"] == same["plan_id"]
    assert p["source_id"] == same["source_id"]
    newer = prepare(engine, CSV.replace(",30", ",31"))
    assert newer["plan_id"] != p["plan_id"]
    assert newer["source_id"] != p["source_id"]


def test_source_snapshot_remains_frozen_after_new_import(engine):
    p = prepare(engine)
    engine.import_source(CSV.replace(",30", ",300"), "new.csv")
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    assert rows(engine)[-1][2] == 30


@pytest.mark.parametrize("fault", ["drop_row", "duplicate_row", "change_value"])
def test_failed_candidate_never_changes_target(engine, fault):
    seed(engine, [("2025-01-01", 1, 999)])
    before = rows(engine)
    p = prepare(engine)
    candidate = engine.stage(p["plan_id"], fault)
    assert candidate["status"] == "VALIDATION_FAILED"
    with pytest.raises(RepairError, match="not validated"):
        engine.publish(p["plan_id"])
    assert rows(engine) == before
    good = engine.stage(p["plan_id"])
    assert good["attempt"] == 2 and good["validation"]["valid"]


def test_candidate_is_rechecked_at_publication(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    with engine._con() as con:
        con.execute("UPDATE repair_candidates SET value=999")
    with pytest.raises(RepairError, match="not validated"):
        engine.publish(p["plan_id"])
    assert rows(engine) == []


def test_target_changes_after_plan_block_publication(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    seed(engine, [("2025-01-01", 77, 77)])
    before = rows(engine)
    assert not engine.preview(p["plan_id"])["can_publish"]
    with pytest.raises(RepairError, match="target changed"):
        engine.publish(p["plan_id"])
    assert rows(engine) == before


def test_publish_and_rollback_restore_exact_rows(engine):
    seed(engine, [("2025-01-01", 1, 999), ("2025-01-02", 9, 90)])
    before = rows(engine)
    p = prepare(engine)
    engine.stage(p["plan_id"])
    assert engine.preview(p["plan_id"])["can_publish"]
    engine.publish(p["plan_id"])
    expected = parse_source(CSV)
    assert _fingerprint(rows(engine)) == _fingerprint(expected)
    assert engine.preview(p["plan_id"])["can_rollback"]
    assert engine.publish(p["plan_id"])["status"] == "PUBLISHED"
    assert len(engine.status()["events"]) == 3  # import, stage, publication
    engine.rollback(p["plan_id"])
    assert rows(engine) == before
    assert engine.rollback(p["plan_id"])["status"] == "ROLLED_BACK"


def test_rollback_preserves_newer_target_data(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    with engine._con() as con:
        con.execute("UPDATE fct_events SET value=111 WHERE event_id=1")
    before = rows(engine)
    assert not engine.preview(p["plan_id"])["can_rollback"]
    with pytest.raises(RepairError, match="newer target"):
        engine.rollback(p["plan_id"])
    assert rows(engine) == before


def test_generation_check_blocks_even_identical_content_with_newer_publication(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    with engine._con() as con:
        con.execute("UPDATE repair_versions SET generation=generation+1,publication='newer'")
    with pytest.raises(RepairError, match="newer target"):
        engine.rollback(p["plan_id"])


@pytest.mark.parametrize("checkpoint", ["after_delete", "before_commit"])
def test_failed_publication_rolls_back_all_rows_versions_and_history(engine, checkpoint):
    seed(engine, [("2025-01-01", 1, 999), ("2025-01-02", 9, 90)])
    before = rows(engine)
    p = prepare(engine)
    engine.stage(p["plan_id"])

    def fail(name):
        if name == checkpoint:
            raise RuntimeError("simulated publication failure")

    engine._checkpoint = fail
    with pytest.raises(RuntimeError):
        engine.publish(p["plan_id"])
    assert rows(engine) == before
    with engine._con() as con:
        assert con.execute("SELECT count(*) FROM repair_backups").fetchone()[0] == 0
        assert con.execute("SELECT count(*) FROM repair_versions").fetchone()[0] == 0
        assert con.execute("SELECT status FROM repair_plans").fetchone()[0] == "STAGED"
        assert (
            con.execute("SELECT count(*) FROM repair_audit WHERE action='PUBLISHED'").fetchone()[0]
            == 0
        )


def test_failed_rollback_is_atomic(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    before = rows(engine)
    engine._checkpoint = lambda _name: (_ for _ in ()).throw(RuntimeError("failure"))
    with pytest.raises(RuntimeError):
        engine.rollback(p["plan_id"])
    assert rows(engine) == before
    assert engine.status()["plans"][0]["status"] == "PUBLISHED"


def test_empty_authoritative_source_can_clear_only_requested_range(engine):
    seed(engine, [("2025-01-01", 1, 10), ("2024-01-01", 2, 20)])
    sid = engine.import_source("event_date,event_id,value\n", "empty.csv")
    p = engine.create_plan(sid, "2025-01-01", "2025-01-02")
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    assert len(rows(engine)) == 1 and str(rows(engine)[0][0]) == "2024-01-01"
    engine.rollback(p["plan_id"])
    assert len(rows(engine)) == 2


def test_matched_range_needs_no_execution(engine):
    seed(engine, parse_source(CSV))
    p = prepare(engine)
    assert p["status"] == "MATCHED"
    with pytest.raises(RepairError):
        engine.stage(p["plan_id"])


@pytest.mark.parametrize(
    "text",
    [
        "x,y,z\n1,2,3",
        "event_date,event_id,value\n2025-01-01,1,NaN",
        "event_date,event_id,value\n2025-01-01,1,10\n2025-01-01,1,20",
        "event_date,event_id,value\n2025-01-01,no,10",
        "event_date,event_id,value\n2025-01-01,999999999999999999999999,10",
        "event_date,event_id,value\n2025-02-30,1,10",
    ],
)
def test_bad_source_is_rejected_without_mutation(engine, text):
    with pytest.raises(RepairError):
        engine.import_source(text, "bad.csv")
    assert not engine.status()["sources"]
    assert rows(engine) == []


def test_competing_plans_cannot_overwrite_newer_publication(engine):
    p1 = prepare(engine)
    p2 = prepare(engine, CSV.replace(",30", ",300"))
    engine.stage(p1["plan_id"])
    engine.stage(p2["plan_id"])
    engine.publish(p1["plan_id"])
    with pytest.raises(RepairError, match="target changed"):
        engine.publish(p2["plan_id"])
    assert rows(engine)[-1][2] == 30


def test_concurrent_same_plan_publication_is_idempotent(engine):
    p = prepare(engine)
    engine.stage(p["plan_id"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: engine.publish(p["plan_id"]), range(2)))
    assert all(p["status"] == "PUBLISHED" for p in results)
    with engine._con() as con:
        assert (
            con.execute("SELECT count(*) FROM repair_audit WHERE action='PUBLISHED'").fetchone()[0]
            == 1
        )


def test_transient_staging_failure_retries_without_duplicate_candidate_rows(engine):
    p = prepare(engine)
    failures = []

    def fail_once(name):
        if name == "before_stage_commit" and not failures:
            failures.append(name)
            raise RuntimeError("transient stage failure")

    engine._checkpoint = fail_once
    result = engine.stage(p["plan_id"])
    assert failures and result["status"] == "STAGED"
    assert result["validation"]["valid"]
    with engine._con() as con:
        assert con.execute("SELECT count(*) FROM repair_candidates").fetchone()[0] == 3


def test_changed_backup_blocks_rollback_without_mutating_published_data(engine):
    seed(engine, [("2025-01-01", 1, 999)])
    p = prepare(engine)
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    before = rows(engine)
    with engine._con() as con:
        con.execute("DELETE FROM repair_backups WHERE plan_id=?", [p["plan_id"]])
    assert not engine.preview(p["plan_id"])["can_rollback"]
    with pytest.raises(RepairError, match="backup changed"):
        engine.rollback(p["plan_id"])
    assert rows(engine) == before
