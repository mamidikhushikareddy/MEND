"""Lossless CSV adapter: compare complete textual rows without inferring types."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime

from .repair import RepairError

LIMIT = 50000


def read_table(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > 4_000_000:
        raise RepairError("Each CSV must be UTF-8 text below 4 MB")
    text = text.lstrip("\ufeff")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect, strict=True)
    headers = reader.fieldnames
    if not headers or any(not h.strip() for h in headers) or len(set(headers)) != len(headers):
        raise RepairError("CSV needs non-empty, unique column names")
    if len(headers) > 100:
        raise RepairError("This workbench accepts at most 100 columns")
    rows = []
    try:
        for row in reader:
            if len(rows) >= LIMIT:
                raise RepairError("Each file may contain at most 50,000 records")
            if None in row or any(v is None for v in row.values()):
                raise RepairError(f"CSV row {reader.line_num} does not match its header")
            rows.append(row)
    except csv.Error as exc:
        raise RepairError(f"CSV parsing failed: {exc}") from exc
    return headers, rows


def inspect_table(text):
    headers, rows = read_table(text)
    return dict(columns=headers, rows=len(rows), sample=rows[:5])


def adapt_table(text, key_column, date_column="", date_format="iso", source=True):
    headers, rows = read_table(text)
    if key_column not in headers or (date_column and date_column not in headers):
        raise RepairError("Choose an existing record key and optional date column")
    if date_format not in ("iso", "day_first", "month_first"):
        raise RepairError("Unsupported date format")
    records, seen, identities = [], set(), {}
    for index, row in enumerate(rows, 2):
        key = row[key_column]
        if not key.strip():
            raise RepairError(f"Record key is blank at CSV row {index}")
        # Stable internal identifier; full row including original key is retained.
        numeric = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") >> 1
        if numeric in identities and identities[numeric] != key:
            raise RepairError("Internal key collision; choose a different key column")
        identities[numeric] = key
        day = "1970-01-01"
        if date_column:
            try:
                value = row[date_column]
                if date_format == "iso":
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                else:
                    parsed = datetime.strptime(
                        value, "%d/%m/%Y" if date_format == "day_first" else "%m/%d/%Y"
                    )
                day = parsed.date().isoformat()
            except ValueError as exc:
                raise RepairError(f"Invalid date at CSV row {index}: {row[date_column]}") from exc
        if source and (day, key) in seen:
            raise RepairError(f"Duplicate source key {key!r} on {day}; choose a unique key")
        seen.add((day, key))
        records.append((day, numeric, json.dumps(row, sort_keys=True, ensure_ascii=False)))
    return records, identities, headers


def create_dataset(
    engine, source_text, target_text, name, key_column, date_column="", date_format="iso"
):
    source, source_ids, columns = adapt_table(source_text, key_column, date_column, date_format)
    target, target_ids, target_columns = (
        adapt_table(target_text, key_column, date_column, date_format, source=False)
        if target_text is not None
        else ([], {}, columns)
    )
    if set(columns) != set(target_columns):
        raise RepairError("Source and target must have the same column names; order may differ")
    if any(k in target_ids and target_ids[k] != value for k, value in source_ids.items()):
        raise RepairError("Source and target key collision")
    metadata = dict(
        columns=columns,
        key_column=key_column,
        date_column=date_column,
        date_format=date_format,
        comparison="All CSV columns; exact text values",
        target_rows=len(target),
        partition_mode="date" if date_column else "whole_table",
    )
    # This engine is a newly allocated isolated workspace, never the demo target.
    transform = (
        "tabular-csv-v1:"
        + hashlib.sha256(json.dumps([key_column, date_column, date_format]).encode()).hexdigest()[
            :16
        ]
    )
    sid = engine.import_records(source_text, name, source, transform, metadata)
    with engine.lock, engine._con() as con:
        con.execute("BEGIN")
        try:
            if target:
                con.executemany("INSERT INTO fct_events VALUES (?,?,?)", target)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return sid
