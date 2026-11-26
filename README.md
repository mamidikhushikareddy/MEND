# Mend

A data reconciliation workbench for finding differences, validating repairs, and publishing controlled changes.

Mend compares a trusted source dataset with an existing target, identifies affected records, and builds a separate repair candidate before changing the target.

## Features

- **Guided workflow:** separate Input, Compare, Validate and Publish modules.
- **Flexible uploads:** CSV and TSV files with user-defined column mapping.
- **Complete row comparison:** detect missing, changed, unexpected and duplicate records.
- **Isolated workspaces:** keep each source–target pair separate.
- **Validated repairs:** check candidate records against the frozen source.
- **Controlled publication:** recheck the target baseline before applying changes.
- **Guarded rollback:** restore the retained previous version when its checks pass.
- **Exportable results:** download the current target as CSV and repair evidence as JSON.

## Quick start

### Requirements

- Python 3.10 or later.
- A modern browser.
- Internet access for the initial dependency installation.

### Run on Windows

Extract the project, open PowerShell in the folder containing `START_WORKBENCH.cmd`, and run:

```powershell
.\START_WORKBENCH.cmd
```

The launcher prepares the Python environment, checks startup requirements, and opens the application.

Keep the terminal running while using Mend. If the browser does not open automatically, use the HTTP address printed in the terminal.

Stop the server with **Ctrl+C**.

### Run on Linux or macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]' -c constraints-tested.txt
python launch_workbench.py --demo --open --port 0
```

## How it works

| Module | Action | Result |
|---|---|---|
| Input | Upload source and optional target files; map their columns | An isolated dataset workspace |
| Compare | Select a scope and compare complete records | A repair plan containing affected partitions |
| Validate | Build a separate candidate and check it against the source | A validation result and record-level preview |
| Publish | Apply the validated candidate or restore the previous version | An updated target with retained operation history |

### 1. Choose your data

Upload a complete, trusted source and optionally an existing target.

Select a record-key column and, if available, a date column. Without a date column, Mend compares the table as one partition.

### 2. Inspect differences

Review missing records, changed values, duplicates and unexpected records. Matching partitions are excluded from repair execution.

Changing the source or comparison dates clears the previous plan’s eligibility.

### 3. Validate a candidate

Build the proposed replacement separately from the published target.

Inspect the before, source and candidate records. An invalid candidate cannot be published. Optional failure tests demonstrate how omitted, duplicated or changed candidate records are blocked.

### 4. Publish or restore

Publication repeats candidate validation and checks that the target has not changed since planning.

Affected target rows, backups, version counters and publication history are updated in one DuckDB transaction.

Restoration checks the published version, current target content and retained backup before restoring the previous records.

Publication changes the workspace database. It does not overwrite the original uploaded files. Use **Download current target CSV** to export the current result.

## Supported data

Mend accepts UTF-8:

- Comma-separated CSV.
- Tab-separated TSV.
- Semicolon-separated text.
- Pipe-separated text.

All columns are retained as text, preserving leading zeros, blank cells, Unicode and quoted multiline values.

### Input requirements

- Column names must be nonempty and unique.
- Source and target must have the same column names; column order may differ.
- One column must identify each record.
- Source keys must be unique within each selected date.
- Without a date column, source keys must be unique across the table.
- Target duplicates are accepted so they can be detected.

Optional date mapping supports ISO dates and timestamps, `DD/MM/YYYY`, or `MM/DD/YYYY`.

### Limits

| Setting | Limit |
|---|---|
| File size | 4 MB per file |
| Records | 50,000 per file |
| Columns | 100 per file |
| Comparison range | 3,660 dates |

XLSX, PDF, image and arbitrary binary uploads are not supported. Export spreadsheets as UTF-8 CSV before uploading.

### Source completeness

The source must contain every expected record within the selected scope. Target-only records become proposed deletions.

Exact comparison establishes consistency with the selected source; it does not establish that the source itself is correct.

Text values are compared exactly, so `10` and `10.00` are treated as different values.

## Architecture

```mermaid
flowchart TD
    A[Source and optional target files] --> B[Column mapping]
    B --> C[Workspace router]
    C --> D[Comparison and repair plan]
    D --> E[Chunk planner and executor]
    E --> F[(SQLite task ledger)]
    E --> G[(Separate DuckDB candidate)]
    G --> H[Exact row validation]
    H --> I[Guarded publication]
    I --> J[(Target, backups and versions)]
    J --> K[CSV export]
    J --> L[Guarded restoration]
    L --> J
```

The browser communicates with a local Python HTTP API. Each uploaded dataset pair receives its own workspace.

SQLite tracks staging task execution. DuckDB stores source snapshots, candidates, target records, backups and publication history.

See [Architecture](docs/ARCHITECTURE.md) for implementation details.

## Validation

Run the automated checks on Windows:

```powershell
.\RUN_TESTS.cmd
```

Run startup diagnostics:

```powershell
.\CHECK_WORKBENCH.cmd
```

Individual checks can also be run directly:

```bash
python -m pytest -q
python -m ruff check .
python validation/run_acceptance.py
```

Development-only browser validation:

```bash
python validation/check_ui_extended.py --browser PATH_TO_CHROMIUM
```

Browser validation requires Playwright and Chromium. These are not required for normal application use.

## Example data

The included Seattle weather dataset provides a runnable demonstration. Its provenance is recorded in:

```text
examples/seattle-weather-source.json
```

Demonstration faults are deliberately introduced into the local target.

The following synthetic files demonstrate the upload workflow:

```text
examples/orders_source.csv
examples/orders_target.csv
```

Choose `order_id` as the record key and optionally `order_date` as the date column.

## Scope

Mend is a local application with one writer per workspace.

It does not provide:

- Live database connectors or external database writeback.
- Distributed workers or multi-host fencing.
- Multi-user authentication.
- Automatic snapshot and backup retention.
- Tamper-proof audit storage.
- Semantic validation of source correctness.

Transaction exception tests do not establish behavior under power loss.

## Licence

See [LICENSE](LICENSE) for the applicable licence terms and copyright notices.