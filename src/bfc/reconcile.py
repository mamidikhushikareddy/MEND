"""Read-only reconciliation for the bundled demo table, not arbitrary sources."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

import duckdb


def reconcile_demo(db: str | Path, start: str, end: str, rows_per_day: int) -> dict:
    """Verify a half-open range with independent per-day checks.

    Counts, duplicate keys and nulls are checked. This is not a comparison
    against an independent source or a proof that every value is correct.
    """
    lo, hi = map(datetime.fromisoformat, (start, end))
    if (lo.tzinfo is not None or hi.tzinfo is not None or lo.time() != time()
            or hi.time() != time() or hi <= lo or rows_per_day <= 0):
        raise ValueError("use increasing, naive midnight dates and positive rows_per_day")
    if not Path(db).is_file():
        raise FileNotFoundError(f"warehouse does not exist: {db}")
    with duckdb.connect(str(db), read_only=True) as con:
        rows = con.execute(
            """
            SELECT event_date, count(*),
                   count(*) FILTER (WHERE event_id IS NULL OR value IS NULL)
            FROM fct_events WHERE event_date >= ? AND event_date < ? GROUP BY 1
            """, [lo, hi],
        ).fetchall()
        dupes = dict(con.execute(
            """
            SELECT event_date, count(*) FROM (
                SELECT event_date, event_id FROM fct_events
                WHERE event_date >= ? AND event_date < ? AND event_id IS NOT NULL
                GROUP BY 1, 2 HAVING count(*) > 1
            ) GROUP BY 1
            """, [lo, hi],
        ).fetchall())
    actual = {day: (count, nulls) for day, count, nulls in rows}
    days = []
    cursor = lo.date()
    while cursor < hi.date():
        count, nulls = actual.get(cursor, (0, 0))
        duplicates = dupes.get(cursor, 0)
        days.append(dict(date=cursor.isoformat(), rows=count, expected_rows=rows_per_day,
                         duplicate_keys=duplicates, null_rows=nulls,
                         valid=count == rows_per_day and duplicates == 0 and nulls == 0))
        cursor += timedelta(days=1)
    return dict(start=lo.date().isoformat(), end_exclusive=hi.date().isoformat(),
                rows=sum(d["rows"] for d in days), expected_rows=len(days) * rows_per_day,
                expected_days=len(days), present_days=len(actual),
                duplicate_keys=sum(d["duplicate_keys"] for d in days),
                valid=all(d["valid"] for d in days), days=days)
