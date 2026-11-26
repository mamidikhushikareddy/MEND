"""Snapshot-based repair for one local DuckDB target and one publication writer.

The upstream SQLite ledger executes staging chunks. Publication and version
checks live together in a DuckDB transaction; SQLite is not a cross-database
commit coordinator. No distributed-write or arbitrary-side-effect guarantee.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb

from .executor import run_job
from .ledger import Ledger
from .planner import plan

SCHEMA = """
CREATE TABLE IF NOT EXISTS fct_events(event_date DATE, event_id BIGINT,
 value UNION(number DOUBLE, text VARCHAR));
CREATE TABLE IF NOT EXISTS repair_sources(
 source_id VARCHAR PRIMARY KEY, source_name VARCHAR, raw_sha256 VARCHAR,
 transform_id VARCHAR, records_json VARCHAR, metadata_json VARCHAR, created_at VARCHAR);
CREATE TABLE IF NOT EXISTS repair_plans(
 plan_id VARCHAR PRIMARY KEY, source_id VARCHAR, status VARCHAR,
 manifest_json VARCHAR, attempt INTEGER DEFAULT 0,
 validation_json VARCHAR DEFAULT '{}', published_versions VARCHAR DEFAULT '{}',
 created_at VARCHAR);
CREATE TABLE IF NOT EXISTS repair_candidates(
 plan_id VARCHAR, attempt INTEGER, event_date DATE, event_id BIGINT,
 value UNION(number DOUBLE, text VARCHAR));
CREATE TABLE IF NOT EXISTS repair_backups(
 plan_id VARCHAR, event_date DATE, event_id BIGINT,
 value UNION(number DOUBLE, text VARCHAR));
CREATE TABLE IF NOT EXISTS repair_versions(
 event_date DATE PRIMARY KEY, generation BIGINT NOT NULL, publication VARCHAR NOT NULL);
CREATE SEQUENCE IF NOT EXISTS repair_audit_seq;
CREATE TABLE IF NOT EXISTS repair_audit(
 event_id BIGINT DEFAULT nextval('repair_audit_seq'), created_at VARCHAR,
 action VARCHAR, plan_id VARCHAR, details_json VARCHAR);
CREATE TABLE IF NOT EXISTS repair_settings(name VARCHAR PRIMARY KEY, value VARCHAR);
"""


class RepairError(ValueError):
    """A request is invalid or its preconditions no longer hold."""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _day(value):
    text = str(value)
    result = date.fromisoformat(text)
    if result.isoformat() != text:
        raise RepairError("Dates must use YYYY-MM-DD")
    return result


def _normal(row):
    day, key, value = row
    if value is not None and isinstance(value, (int, float)) and not math.isfinite(value):
        value = repr(value)
    elif value == 0:
        value = 0.0
    return [str(day), key, value]


def _fingerprint(rows):
    return _digest(sorted((_normal(r) for r in rows), key=_json))


def _groups(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[str(row[0])].append(row)
    return groups


def _compare(expected, actual):
    expected_keys = {r[1] for r in expected}
    actual_keys = {r[1] for r in actual if r[1] is not None}
    exp = {r[1]: r[2] for r in expected}
    grouped = defaultdict(list)
    for r in actual:
        grouped[r[1]].append(r[2])
    changed = sum(
        1 for k in expected_keys & actual_keys if len(grouped[k]) == 1 and grouped[k][0] != exp[k]
    )
    duplicates = sum(n - 1 for n in Counter(r[1] for r in actual).values() if n > 1)
    invalid = sum(
        r[1] is None or r[2] is None or (isinstance(r[2], (int, float)) and not math.isfinite(r[2]))
        for r in actual
    )
    return dict(
        expected_rows=len(expected),
        actual_rows=len(actual),
        missing_keys=len(expected_keys - actual_keys),
        unexpected_keys=len(actual_keys - expected_keys),
        changed_values=changed,
        duplicate_rows=duplicates,
        invalid_rows=invalid,
        valid=_fingerprint(expected) == _fingerprint(actual),
    )


def parse_source(text, kind="canonical"):
    if kind not in ("canonical", "seattle_weather"):
        raise RepairError("Unsupported source adapter")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    required = {"event_date", "event_id", "value"} if kind == "canonical" else {"date", "temp_max"}
    if not reader.fieldnames or not required <= set(reader.fieldnames):
        raise RepairError("CSV requires: " + ", ".join(sorted(required)))
    records, seen = [], set()
    for index, row in enumerate(reader, 2):
        if len(records) >= 50000:
            raise RepairError("This local version accepts at most 50,000 source rows")
        try:
            day = _day(row["event_date"] if kind == "canonical" else row["date"])
            key = int(row["event_id"]) if kind == "canonical" else int(day.strftime("%Y%m%d"))
            value = float(row["value"] if kind == "canonical" else row["temp_max"])
            if not -(2**63) <= key < 2**63 or not math.isfinite(value):
                raise ValueError("Invalid key or non-finite value")
            if (day, key) in seen:
                raise ValueError("Duplicate source key")
            seen.add((day, key))
            records.append((day.isoformat(), key, value))
        except (ValueError, TypeError, KeyError) as exc:
            raise RepairError(f"Invalid source row {index}: {exc}") from exc
    return records


class RepairEngine:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "workbench.duckdb"
        self.ledger_path = self.root / "stage-ledger.db"
        self.lock = threading.RLock()
        with self._con() as con:
            con.execute(SCHEMA)
            for table in ("fct_events", "repair_candidates", "repair_backups"):
                dtype = next(
                    r[2]
                    for r in con.execute(f"PRAGMA table_info('{table}')").fetchall()
                    if r[1] == "value"
                )
                if dtype == "DOUBLE":
                    con.execute(
                        f"ALTER TABLE {table} ALTER value TYPE UNION(number DOUBLE, text VARCHAR) "
                        "USING union_value(number := value)"
                    )

    def _con(self):
        return duckdb.connect(str(self.db))

    @staticmethod
    def _audit(con, action, plan_id, details):
        con.execute(
            "INSERT INTO repair_audit(created_at,action,plan_id,details_json) VALUES (?,?,?,?)",
            [_now(), action, plan_id, _json(details)],
        )

    def _checkpoint(self, name):
        """Test seam for proving transaction rollback on publication failure."""

    def import_source(self, text, name, kind="canonical", metadata=None):
        records = parse_source(text, kind)
        transform = "canonical-v1" if kind == "canonical" else "seattle-temp-max-v1"
        return self.import_records(text, name, records, transform, metadata)

    def import_records(self, text, name, records, transform, metadata=None):
        raw_sha = hashlib.sha256(text.encode()).hexdigest()
        source_id = _digest([raw_sha, transform])[:20]
        with self.lock, self._con() as con:
            con.execute("BEGIN")
            try:
                con.execute(
                    "INSERT INTO repair_sources VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    [
                        source_id,
                        str(name)[:200],
                        raw_sha,
                        transform,
                        _json(records),
                        _json(metadata or {}),
                        _now(),
                    ],
                )
                if transform != "seattle-temp-max-v1":
                    con.execute(
                        "INSERT INTO repair_settings VALUES ('demo','false') "
                        "ON CONFLICT(name) DO UPDATE SET value='false'"
                    )
                self._audit(
                    con,
                    "SOURCE_IMPORTED",
                    None,
                    dict(source_id=source_id, rows=len(records), transform=transform),
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        return source_id

    @staticmethod
    def _source(con, source_id):
        row = con.execute(
            "SELECT records_json,transform_id FROM repair_sources WHERE source_id=?", [source_id]
        ).fetchone()
        if row is None:
            raise RepairError("Unknown source snapshot")
        return json.loads(row[0]), row[1]

    @staticmethod
    def _target(con, start, end):
        return con.execute(
            "SELECT event_date,event_id,value FROM fct_events "
            "WHERE event_date>=? AND event_date<? ORDER BY 1,2,value",
            [start, end],
        ).fetchall()

    @staticmethod
    def _plan(con, plan_id):
        row = con.execute(
            "SELECT source_id,status,manifest_json,attempt,validation_json,"
            "published_versions,created_at FROM repair_plans WHERE plan_id=?",
            [plan_id],
        ).fetchone()
        if row is None:
            raise RepairError("Unknown repair plan")
        return dict(
            plan_id=plan_id,
            source_id=row[0],
            status=row[1],
            manifest=json.loads(row[2]),
            attempt=row[3],
            validation=json.loads(row[4]),
            published_versions=json.loads(row[5]),
            created_at=row[6],
        )

    def create_plan(self, source_id, start, end):
        lo, hi = _day(start), _day(end)
        if not lo < hi or (hi - lo).days > 3660:
            raise RepairError("Choose an increasing range of at most 3,660 days; end is exclusive")
        with self.lock, self._con() as con:
            source, transform = self._source(con, source_id)
            expected = _groups(r for r in source if start <= r[0] < end)
            actual = _groups(self._target(con, start, end))
            partitions = []
            cursor = lo
            while cursor < hi:
                day = cursor.isoformat()
                exp, act = expected.get(day, []), actual.get(day, [])
                report = _compare(exp, act)
                version = con.execute(
                    "SELECT generation FROM repair_versions WHERE event_date=?", [day]
                ).fetchone()
                partitions.append(
                    dict(
                        date=day,
                        before=_fingerprint(act),
                        expected=_fingerprint(exp),
                        generation=version[0] if version else 0,
                        **report,
                    )
                )
                cursor += timedelta(days=1)
            manifest = dict(
                source_id=source_id,
                transform_id=transform,
                start=start,
                end=end,
                partitions=partitions,
                affected=[p["date"] for p in partitions if not p["valid"]],
            )
            plan_id = _digest(manifest)[:20]
            con.execute(
                "INSERT INTO repair_plans(plan_id,source_id,status,manifest_json,created_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                [
                    plan_id,
                    source_id,
                    "PLANNED" if manifest["affected"] else "MATCHED",
                    _json(manifest),
                    _now(),
                ],
            )
            return self._plan(con, plan_id)

    def _validate(self, con, p):
        source, _ = self._source(con, p["source_id"])
        expected = _groups(r for r in source if r[0] in p["manifest"]["affected"])
        actual = _groups(
            con.execute(
                "SELECT event_date,event_id,value FROM repair_candidates "
                "WHERE plan_id=? AND attempt=?",
                [p["plan_id"], p["attempt"]],
            ).fetchall()
        )
        checks = [
            dict(date=day, **_compare(expected.get(day, []), actual.get(day, [])))
            for day in p["manifest"]["affected"]
        ]
        unexpected_dates = sorted(set(actual) - set(p["manifest"]["affected"]))
        return dict(
            valid=all(d["valid"] for d in checks) and not unexpected_dates,
            days=checks,
            unexpected_dates=unexpected_dates,
            scope="Exact rows, keys and numeric values against the frozen source snapshot",
        )

    def stage(self, plan_id, fault="none"):
        if fault not in ("none", "drop_row", "duplicate_row", "change_value"):
            raise RepairError("Unknown staging fault drill")
        with self.lock, self._con() as con:
            p = self._plan(con, plan_id)
            if p["status"] not in ("PLANNED", "STAGED", "STAGING", "VALIDATION_FAILED"):
                raise RepairError("Only an unpublished repair plan can be staged")
            source, _ = self._source(con, p["source_id"])
            grouped = _groups(source)
            attempt = p["attempt"] + 1
            con.execute(
                "UPDATE repair_plans SET attempt=?,status='STAGING',validation_json='{}' "
                "WHERE plan_id=?",
                [attempt, plan_id],
            )
            job = f"repair:{plan_id}:{attempt}"
            windows = [
                c
                for c in plan(
                    job,
                    datetime.fromisoformat(p["manifest"]["start"]),
                    datetime.fromisoformat(p["manifest"]["end"]),
                    timedelta(days=1),
                )
                if c.window_start.date().isoformat() in p["manifest"]["affected"]
            ]
            ledger = Ledger(self.ledger_path)
            try:
                ledger.register(windows)

                def task(_job, ws, _we):
                    day = ws[:10]
                    records = grouped.get(day, [])
                    con.execute("BEGIN")
                    try:
                        con.execute(
                            "DELETE FROM repair_candidates WHERE plan_id=? "
                            "AND attempt=? AND event_date=?",
                            [plan_id, attempt, day],
                        )
                        if records:
                            con.executemany(
                                "INSERT INTO repair_candidates VALUES (?,?,?,?,?)",
                                [(plan_id, attempt, *r) for r in records],
                            )
                        self._checkpoint("before_stage_commit")
                        con.execute("COMMIT")
                    except Exception:
                        con.execute("ROLLBACK")
                        raise

                stats = run_job(ledger, job, task, worker="local-stage-writer")
                if ledger.counts(job) != {"succeeded": len(windows)}:
                    raise RepairError("Staging did not finish; target remains unchanged")
            finally:
                ledger.close()
            sample = con.execute(
                "SELECT event_date,event_id,value FROM repair_candidates "
                "WHERE plan_id=? AND attempt=? LIMIT 1",
                [plan_id, attempt],
            ).fetchone()
            if fault != "none" and sample is None:
                raise RepairError("This fault drill requires a non-empty candidate")
            if fault == "drop_row":
                con.execute(
                    "DELETE FROM repair_candidates WHERE plan_id=? AND attempt=? "
                    "AND event_date=? AND event_id=?",
                    [plan_id, attempt, *sample[:2]],
                )
            elif fault == "duplicate_row":
                con.execute(
                    "INSERT INTO repair_candidates VALUES (?,?,?,?,?)", [plan_id, attempt, *sample]
                )
            elif fault == "change_value":
                con.execute(
                    "UPDATE repair_candidates SET value=? WHERE plan_id=? "
                    "AND attempt=? AND event_date=? AND event_id=?",
                    [
                        (
                            sample[2] + 999
                            if isinstance(sample[2], (int, float))
                            else sample[2] + " changed"
                        ),
                        plan_id,
                        attempt,
                        *sample[:2],
                    ],
                )
            p = self._plan(con, plan_id)
            validation = self._validate(con, p)
            con.execute(
                "UPDATE repair_plans SET status=?,validation_json=? WHERE plan_id=?",
                [
                    "STAGED" if validation["valid"] else "VALIDATION_FAILED",
                    _json(validation),
                    plan_id,
                ],
            )
            self._audit(
                con,
                "STAGED",
                plan_id,
                dict(
                    attempt=attempt,
                    fault_drill=fault,
                    valid=validation["valid"],
                    upstream_ledger_job=job,
                    chunks=stats.succeeded,
                ),
            )
            return self._plan(con, plan_id)

    def publish(self, plan_id):
        with self.lock, self._con() as con:
            con.execute("BEGIN")
            try:
                p = self._plan(con, plan_id)
                if p["status"] == "PUBLISHED":
                    con.execute("ROLLBACK")
                    return p
                if p["status"] != "STAGED" or not self._validate(con, p)["valid"]:
                    raise RepairError("Publication blocked: candidate is not validated")
                versions = {}
                for part in p["manifest"]["partitions"]:
                    day = part["date"]
                    if day not in p["manifest"]["affected"]:
                        continue
                    current = con.execute(
                        "SELECT event_date,event_id,value FROM fct_events WHERE event_date=?", [day]
                    ).fetchall()
                    version = con.execute(
                        "SELECT generation FROM repair_versions WHERE event_date=?", [day]
                    ).fetchone()
                    generation = version[0] if version else 0
                    if _fingerprint(current) != part["before"] or generation != part["generation"]:
                        raise RepairError(
                            f"Publication blocked: target changed since planning ({day})"
                        )
                    con.execute(
                        "INSERT INTO repair_backups SELECT ?,event_date,event_id,value "
                        "FROM fct_events WHERE event_date=?",
                        [plan_id, day],
                    )
                    con.execute("DELETE FROM fct_events WHERE event_date=?", [day])
                    self._checkpoint("after_delete")
                    con.execute(
                        "INSERT INTO fct_events SELECT event_date,event_id,value "
                        "FROM repair_candidates WHERE plan_id=? AND attempt=? "
                        "AND event_date=?",
                        [plan_id, p["attempt"], day],
                    )
                    versions[day] = generation + 1
                    con.execute(
                        "INSERT INTO repair_versions VALUES (?,?,?) ON CONFLICT(event_date) "
                        "DO UPDATE SET generation=excluded.generation, "
                        "publication=excluded.publication",
                        [day, generation + 1, plan_id],
                    )
                con.execute(
                    "UPDATE repair_plans SET status='PUBLISHED',published_versions=? "
                    "WHERE plan_id=?",
                    [_json(versions), plan_id],
                )
                self._audit(con, "PUBLISHED", plan_id, dict(partitions=len(versions)))
                self._checkpoint("before_commit")
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            return self._plan(con, plan_id)

    def rollback(self, plan_id):
        with self.lock, self._con() as con:
            con.execute("BEGIN")
            try:
                p = self._plan(con, plan_id)
                if p["status"] == "ROLLED_BACK":
                    con.execute("ROLLBACK")
                    return p
                if p["status"] != "PUBLISHED":
                    raise RepairError("Only a published plan can be rolled back")
                for part in p["manifest"]["partitions"]:
                    day = part["date"]
                    if day not in p["published_versions"]:
                        continue
                    current = con.execute(
                        "SELECT event_date,event_id,value FROM fct_events WHERE event_date=?", [day]
                    ).fetchall()
                    version = con.execute(
                        "SELECT generation,publication FROM repair_versions WHERE event_date=?",
                        [day],
                    ).fetchone()
                    if (
                        version != (p["published_versions"][day], plan_id)
                        or _fingerprint(current) != part["expected"]
                    ):
                        raise RepairError(f"Rollback blocked: newer target data exists ({day})")
                    backup = con.execute(
                        "SELECT event_date,event_id,value FROM repair_backups "
                        "WHERE plan_id=? AND event_date=?",
                        [plan_id, day],
                    ).fetchall()
                    if _fingerprint(backup) != part["before"]:
                        raise RepairError(f"Rollback blocked: retained backup changed ({day})")
                    con.execute("DELETE FROM fct_events WHERE event_date=?", [day])
                    self._checkpoint("after_delete")
                    con.execute(
                        "INSERT INTO fct_events SELECT event_date,event_id,value "
                        "FROM repair_backups WHERE plan_id=? AND event_date=?",
                        [plan_id, day],
                    )
                    con.execute(
                        "UPDATE repair_versions SET generation=generation+1,publication=? "
                        "WHERE event_date=?",
                        [f"rollback:{plan_id}", day],
                    )
                con.execute(
                    "UPDATE repair_plans SET status='ROLLED_BACK' WHERE plan_id=?", [plan_id]
                )
                self._audit(
                    con, "ROLLED_BACK", plan_id, dict(partitions=len(p["published_versions"]))
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            return self._plan(con, plan_id)

    def bootstrap_demo(self, csv_path, metadata=None):
        with self.lock, self._con() as con:
            if con.execute("SELECT count(*) FROM repair_sources").fetchone()[0]:
                return
        text = Path(csv_path).read_text(encoding="utf-8")
        source_id = self.import_source(
            text, "Seattle daily maximum temperature", "seattle_weather", metadata
        )
        with self.lock, self._con() as con:
            records, _ = self._source(con, source_id)
            con.executemany("INSERT INTO fct_events VALUES (?,?,?)", records)
            con.execute("INSERT INTO repair_settings VALUES ('demo','true') ON CONFLICT DO NOTHING")
        self.corrupt_demo()

    def corrupt_demo(self):
        with self.lock, self._con() as con:
            flag = con.execute("SELECT value FROM repair_settings WHERE name='demo'").fetchone()
            if not flag or flag[0] != "true":
                raise RepairError("Fault injection is available only for the included demo")
            if con.execute("SELECT count(*) FROM repair_plans WHERE status='PUBLISHED'").fetchone()[
                0
            ]:
                raise RepairError("Roll back the published demo repair before repeating the drill")
            records = con.execute(
                "SELECT records_json FROM repair_sources WHERE "
                "transform_id='seattle-temp-max-v1' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if not records:
                raise RepairError("Demo snapshot is unavailable")
            source = json.loads(records[0])
            days = [r[0] for r in source[3:6]]
            con.execute("BEGIN")
            try:
                con.execute("DELETE FROM fct_events WHERE event_date=?", [days[0]])
                con.execute(
                    "UPDATE fct_events SET value=union_extract(value,'number')+50 "
                    "WHERE event_date=?",
                    [days[1]],
                )
                row = source[5]
                con.execute("INSERT INTO fct_events VALUES (?,?,?)", row)
                self._audit(
                    con,
                    "DEMO_CORRUPTION",
                    None,
                    dict(missing_day=days[0], changed_day=days[1], duplicate_day=days[2]),
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise

    def status(self):
        with self.lock, self._con() as con:
            sources = []
            for sid, name, sha, transform, raw, metadata, created in con.execute(
                "SELECT * FROM repair_sources ORDER BY created_at DESC"
            ).fetchall():
                records = json.loads(raw)
                sources.append(
                    dict(
                        source_id=sid,
                        name=name,
                        sha256=sha,
                        transform=transform,
                        rows=len(records),
                        first_date=min((r[0] for r in records), default=None),
                        last_date=max((r[0] for r in records), default=None),
                        metadata=json.loads(metadata),
                        created_at=created,
                    )
                )
            ids = con.execute(
                "SELECT plan_id FROM repair_plans ORDER BY created_at DESC LIMIT 30"
            ).fetchall()
            plans = [self._plan(con, row[0]) for row in ids]
            events = [
                dict(id=i, at=at, action=action, plan_id=pid, details=json.loads(raw))
                for i, at, action, pid, raw in con.execute(
                    "SELECT * FROM repair_audit ORDER BY event_id DESC LIMIT 30"
                ).fetchall()
            ]
            target = con.execute(
                "SELECT count(*),min(event_date),max(event_date) FROM fct_events"
            ).fetchone()
            flag = con.execute("SELECT value FROM repair_settings WHERE name='demo'").fetchone()
            return dict(
                sources=sources,
                plans=plans,
                events=events,
                target=dict(
                    rows=target[0],
                    first_date=str(target[1]) if target[1] else None,
                    last_date=str(target[2]) if target[2] else None,
                ),
                demo=bool(flag and flag[0] == "true"),
                scope="One local DuckDB target; serialized publication; no distributed workers",
            )

    def export_target_csv(self):
        """Export the actual current target, including duplicate rows and original keys."""
        with self.lock, self._con() as con:
            meta = con.execute(
                "SELECT metadata_json FROM repair_sources ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            columns = json.loads(meta[0]).get("columns") if meta else None
            records = con.execute(
                "SELECT event_date,event_id,value FROM fct_events ORDER BY 1,2,value"
            ).fetchall()
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(columns or ["event_date", "event_id", "value"])
            for row in records:
                if columns:
                    try:
                        payload = json.loads(row[2])
                        writer.writerow([payload[c] for c in columns])
                    except (ValueError, TypeError, KeyError) as exc:
                        raise RepairError("Target contains a malformed retained row") from exc
                else:
                    writer.writerow(row)
            return output.getvalue().encode("utf-8")

    def preview(self, plan_id):
        with self.lock, self._con() as con:
            p = self._plan(con, plan_id)
            source, _ = self._source(con, p["source_id"])
            expected = _groups(source)
            candidates = _groups(
                con.execute(
                    "SELECT event_date,event_id,value FROM repair_candidates "
                    "WHERE plan_id=? AND attempt=?",
                    [plan_id, p["attempt"]],
                ).fetchall()
            )
            samples, current_ok, rollback_ok = [], True, True
            for part in p["manifest"]["partitions"]:
                day = part["date"]
                if day not in p["manifest"]["affected"]:
                    continue
                current = con.execute(
                    "SELECT event_date,event_id,value FROM fct_events WHERE event_date=?", [day]
                ).fetchall()
                version = con.execute(
                    "SELECT generation,publication FROM repair_versions WHERE event_date=?", [day]
                ).fetchone()
                current_ok &= (
                    _fingerprint(current) == part["before"]
                    and (version[0] if version else 0) == part["generation"]
                )
                rollback_ok &= (
                    version == (p["published_versions"].get(day), plan_id)
                    and _fingerprint(current) == part["expected"]
                )
                before = current
                if p["status"] in ("PUBLISHED", "ROLLED_BACK"):
                    before = con.execute(
                        "SELECT event_date,event_id,value FROM repair_backups "
                        "WHERE plan_id=? AND event_date=?",
                        [plan_id, day],
                    ).fetchall()
                    rollback_ok &= _fingerprint(before) == part["before"]
                for key in sorted({r[1] for r in before + expected.get(day, [])}, key=str):
                    old = [_normal(r)[2] for r in before if r[1] == key]
                    new = [_normal(r)[2] for r in expected.get(day, []) if r[1] == key]
                    staged = [_normal(r)[2] for r in candidates.get(day, []) if r[1] == key]
                    if old != new and len(samples) < 40:
                        samples.append(
                            dict(date=day, key=key, before=old, source=new, candidate=staged)
                        )
            return dict(
                plan=p,
                samples=samples,
                base_unchanged=bool(current_ok),
                can_publish=p["status"] == "STAGED"
                and p["validation"].get("valid", False)
                and bool(current_ok),
                can_rollback=p["status"] == "PUBLISHED" and bool(rollback_ok),
            )
