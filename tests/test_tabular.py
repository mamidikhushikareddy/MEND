import json

import duckdb
import pytest

from bfc.repair import RepairEngine, RepairError
from bfc.tabular import create_dataset, inspect_table

SOURCE = "Order ID,Customer,Amount,Status\n001,Asha,10.00,paid\n002,Zoë,,pending\n"
TARGET = "Status,Amount,Customer,Order ID\npaid,999,Asha,001\npending,,Zoë,002\npending,,Zoë,002\n"


def test_all_csv_columns_and_text_ids_survive_publication_and_rollback(tmp_path):
    engine = RepairEngine(tmp_path)
    sid = create_dataset(engine, SOURCE, TARGET, "Orders", "Order ID")
    p = engine.create_plan(sid, "1970-01-01", "1970-01-02")
    assert p["manifest"]["partitions"][0]["changed_values"] == 1
    assert p["manifest"]["partitions"][0]["duplicate_rows"] == 1
    engine.stage(p["plan_id"])
    engine.publish(p["plan_id"])
    with engine._con() as con:
        values = [
            json.loads(r[0])
            for r in con.execute("SELECT value FROM fct_events ORDER BY event_id").fetchall()
        ]
    assert {r["Order ID"] for r in values} == {"001", "002"}
    assert next(r for r in values if r["Order ID"] == "002") == {
        "Order ID": "002",
        "Customer": "Zoë",
        "Amount": "",
        "Status": "pending",
    }
    engine.rollback(p["plan_id"])
    with engine._con() as con:
        assert con.execute("SELECT count(*) FROM fct_events").fetchone()[0] == 3


@pytest.mark.parametrize("fault", ["drop_row", "duplicate_row", "change_value"])
def test_invalid_generic_candidate_cannot_publish(tmp_path, fault):
    engine = RepairEngine(tmp_path)
    sid = create_dataset(engine, SOURCE, None, "Orders", "Order ID")
    p = engine.create_plan(sid, "1970-01-01", "1970-01-02")
    assert not engine.stage(p["plan_id"], fault)["validation"]["valid"]
    with pytest.raises(RepairError):
        engine.publish(p["plan_id"])


def test_dates_delimiters_and_quoted_multiline_cells(tmp_path):
    engine = RepairEngine(tmp_path)
    text = 'id;date;note\nA;25/11/2026;"hello;\nworld"\n'
    assert inspect_table(text)["sample"][0]["note"] == "hello;\nworld"
    sid = create_dataset(engine, text, None, "Notes", "id", "date", "day_first")
    p = engine.create_plan(sid, "2026-11-25", "2026-11-26")
    assert p["manifest"]["affected"] == ["2026-11-25"]


@pytest.mark.parametrize(
    "text", ["id,id\na,b\n", "id,note\na,x,extra\n", "id,note\n,x\n", "id,note\na,x\na,y\n"]
)
def test_invalid_or_ambiguous_source_is_rejected(tmp_path, text):
    with pytest.raises(RepairError):
        create_dataset(RepairEngine(tmp_path), text, None, "Invalid", "id")


def test_source_target_schema_mismatch_is_rejected(tmp_path):
    with pytest.raises(RepairError, match="same column names"):
        create_dataset(
            RepairEngine(tmp_path), SOURCE, "Order ID,Other\n001,x\n", "Orders", "Order ID"
        )


def test_legacy_numeric_store_migrates_without_changing_data(tmp_path):
    db = tmp_path / "workbench.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE fct_events(event_date DATE,event_id BIGINT,value DOUBLE)")
        con.execute("INSERT INTO fct_events VALUES ('2025-01-01',1,12.5)")
    engine = RepairEngine(tmp_path)
    with engine._con() as con:
        assert con.execute("SELECT value FROM fct_events").fetchone()[0] == 12.5


def test_column_mapping_changes_snapshot_identity(tmp_path):
    text = "id,alternate,value\nA,Z,10\n"
    first = create_dataset(RepairEngine(tmp_path / "a"), text, None, "A", "id")
    second = create_dataset(RepairEngine(tmp_path / "b"), text, None, "B", "alternate")
    assert first != second


def test_weather_bootstrap_and_second_launch_keep_existing_state(tmp_path):
    from pathlib import Path

    csv_path = Path(__file__).resolve().parents[1] / "examples/seattle-weather.csv"
    engine = RepairEngine(tmp_path)
    engine.bootstrap_demo(csv_path)
    state = engine.status()
    assert state["sources"][0]["rows"] == state["target"]["rows"] == 1461
    engine.bootstrap_demo(csv_path)
    assert engine.status()["target"] == state["target"]
