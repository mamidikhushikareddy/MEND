"""Typer CLI: plan, run (with optional injected crash), resume, status, verify."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import typer

from .demo_task import ensure_target, make_task
from .executor import run_job
from .ledger import Ledger
from .log import get_logger
from .planner import plan
from .reconcile import reconcile_demo

app = typer.Typer(add_completion=False, help="Idempotent backfill orchestrator")
logger = get_logger("bfc.cli")


def _parse_date(s: str) -> datetime:
    try:
        return datetime.fromisoformat(s)
    except ValueError as exc:
        raise typer.BadParameter(f"not an ISO date: {s}") from exc


@app.command("plan")
def plan_cmd(
    job: str = typer.Option("demo_backfill"),
    start: str = typer.Option("2025-01-01"),
    end: str = typer.Option("2025-04-11"),
    window_days: int = typer.Option(1),
    ledger: Path = typer.Option(Path("data/ledger.db")),
) -> None:
    """Register the chunk plan in the ledger (idempotent)."""
    ledger.parent.mkdir(parents=True, exist_ok=True)
    chunks = plan(job, _parse_date(start), _parse_date(end), timedelta(days=window_days))
    lg = Ledger(ledger)
    added = lg.register(chunks)
    typer.echo(f"planned {len(chunks)} chunks, {added} newly registered")


@app.command("run")
def run_cmd(
    job: str = typer.Option("demo_backfill"),
    ledger: Path = typer.Option(Path("data/ledger.db")),
    target_db: Path = typer.Option(Path("data/warehouse.duckdb")),
    rows_per_day: int = typer.Option(1000),
    crash_at: str = typer.Option(None, help="Window start ISO at which to crash once"),
    worker: str = typer.Option("worker-1"),
) -> None:
    """Drain runnable chunks. Re-run after a crash to resume; completed
    chunks are never redone."""
    ensure_target(str(target_db))
    fail = {crash_at + "T00:00:00"} if crash_at else set()
    task = make_task(str(target_db), rows_per_day=rows_per_day,
                     fail_windows={f for f in fail})
    lg = Ledger(ledger)
    stats = run_job(lg, job, task, worker=worker)
    typer.echo(
        f"succeeded={stats.succeeded} failed={stats.failed} "
        f"collisions={stats.skipped_collisions} attempts={stats.attempts}"
    )
    counts = lg.counts(job)
    typer.echo(f"ledger: {counts}")
    if counts.get("failed", 0):
        raise typer.Exit(code=1)
    if not counts or any(n for state, n in counts.items() if state != "succeeded"):
        typer.echo("Result: INCOMPLETE; inspect status and resume outstanding chunks")
        raise typer.Exit(code=2)
    raise typer.Exit(code=0)


@app.command("status")
def status_cmd(
    job: str = typer.Option("demo_backfill"),
    ledger: Path = typer.Option(Path("data/ledger.db")),
) -> None:
    lg = Ledger(ledger)
    counts = lg.counts(job)
    typer.echo(f"{job}: {counts or 'no chunks registered'}")
    for r in lg.rows(job):
        if r.state != "succeeded":
            typer.echo(f"  {r.chunk_id} {r.state} attempts={r.attempts}"
                       f" err={r.last_error or '-'}")


@app.command("verify")
def verify_cmd(
    target_db: Path = typer.Option(Path("data/warehouse.duckdb")),
    start: str = typer.Option("2025-01-01"),
    end: str = typer.Option("2025-04-11"),
    rows_per_day: int = typer.Option(1000, min=1),
    report: Path = typer.Option(None, help="Write a per-day reconciliation JSON report"),
) -> None:
    """Check each requested date independently; never modify the warehouse."""
    if report is not None and report.resolve() == target_db.resolve():
        raise typer.BadParameter("report must not overwrite the warehouse")
    try:
        result = reconcile_demo(target_db, start, end, rows_per_day)
    except (ValueError, OSError, duckdb.Error) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"rows={result['rows']} (expected {result['expected_rows']}), "
               f"days={result['present_days']}/{result['expected_days']}, "
               f"duplicate (date,id) pairs={result['duplicate_keys']}")
    for day in result["days"]:
        if not day["valid"]:
            typer.echo(f"  {day['date']}: rows={day['rows']}/{rows_per_day} "
                       f"duplicates={day['duplicate_keys']} nulls={day['null_rows']}")
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"report={report}")
    typer.echo("Result: " + ("VERIFIED" if result["valid"] else "MISMATCH"))
    raise typer.Exit(code=0 if result["valid"] else 1)


if __name__ == "__main__":
    app()
