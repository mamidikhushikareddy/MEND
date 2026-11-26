<div align="center">

# 🧩 Mend

### *Find the difference. Validate the repair. Control the change.*

**Mend** compares trusted source and target datasets to detect **missing, changed, unexpected and duplicate records**. Build a separate repair candidate, validate every row, and publish or restore a version through a guided browser interface.

<p>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.10 or later" />
  <img src="https://img.shields.io/badge/Storage-DuckDB-FFF000?style=for-the-badge&logo=duckdb&logoColor=black" alt="DuckDB storage" />
  <img src="https://img.shields.io/badge/Task%20Ledger-SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white" alt="SQLite task ledger" />
  <img src="https://img.shields.io/badge/Input-CSV%20%7C%20TSV-087F68?style=for-the-badge" alt="CSV and TSV input" />
</p>

<p>
  <a href="#-getting-started">Getting Started</a>
  ·
  <a href="#-how-it-works">Workflow</a>
  ·
  <a href="#-architecture">Architecture</a>
  ·
  <a href="#-validation">Validation</a>
</p>

</div>

---

## 🎯 Why Mend?

Equal row counts can hide incorrect data.

A target can contain a missing record, an altered value and a duplicate while still matching the source’s total record count. Mend compares complete records and identifies the partitions that need attention.

It provides a controlled workflow for:

- Checking historical exports against a trusted source.
- Investigating incomplete or inconsistent data loads.
- Repairing affected partitions.
- Reviewing proposed changes before publication.
- Restoring a retained previous version.

> **Inspect the difference, prove the candidate, then apply the change.**

---

## ✨ Features

### 📥 Flexible Data Uploads

Upload a trusted source and an optional existing target. Map your own record-key and date columns without renaming them to a fixed application schema.

### 🔍 Full-Row Reconciliation

Compare every retained column to identify missing, changed, unexpected and duplicate records.

### 🗂 Isolated Dataset Workspaces

Keep each uploaded source–target pair in a separate workspace with its own target, staging ledger and repair history.

### 🎯 Targeted Repair Planning

Create deterministic plans that select affected partitions and exclude matching partitions from execution.

### 🧪 Separate Candidate Validation

Build proposed replacements separately from the published target. Compare the candidate against the frozen source before publication becomes eligible.

### 🛡 Guarded Publication

Repeat candidate validation and check that the target baseline has not changed before committing the repair.

### ↶ Version Restoration

Restore retained previous records when the current version, published content and backup checks pass.

### 📤 Downloadable Results

Export the actual current target as CSV and the selected repair plan’s evidence as JSON.

---

## 🔄 How It Works

| Module | What you do | What Mend produces |
|---|---|---|
| **Input** | Upload files and map record identity | An isolated dataset workspace |
| **Compare** | Select a scope and inspect differences | A targeted repair plan |
| **Validate** | Build and inspect a separate candidate | Validation results and record previews |
| **Publish** | Apply the repair or restore the previous version | An updated target with operation history |

### 1. Choose the Input

Upload a complete, trusted source and optionally an existing target.

Select:

- A **record-key column**.
- An optional **date column**.
- The date format, when applicable.

Without a target file, the workspace starts with an empty target. Without a date column, Mend treats the table as one partition.

### 2. Compare the Records

Inspect missing keys, changed values, duplicates and unexpected target records.

The repair plan records the selected source, scope, target fingerprints and partition generations.

Changing the source or comparison dates clears the previous plan’s eligibility. Selecting a saved plan restores its actual source and scope.

### 3. Validate the Candidate

Build replacement records separately from the published target.

Review the **before**, **source** and **candidate** values. Optional failure tests deliberately omit, duplicate or change a candidate record to demonstrate validation failures.

An invalid candidate cannot publish.

### 4. Publish or Restore

Publication repeats validation and verifies the target baseline.

Target replacement, backups, version counters and publication history commit together in one DuckDB transaction.

Restoration verifies the current published version and retained backup before restoring the previous records.

### 5. Export the Result

- **Download current target CSV** exports the target’s current state.
- **Export evidence** downloads the selected plan’s details as JSON.

Publication updates the workspace database. It does not overwrite the original uploaded files.

---

## 🏗 Architecture

```mermaid
flowchart TD
    subgraph APPLICATION["Application"]
        UI["Browser UI"]
        API["Local Python HTTP API"]
        ROUTER["Workspace router"]

        UI --> API
        API --> ROUTER
    end

    ROUTER --> ENGINE["Repair engine: import, compare and coordinate"]

    subgraph EXECUTION["Task execution"]
        PLANNER["Affected-partition planner"]
        LEDGER[("SQLite task ledger")]
        EXECUTOR["Claim, execute and retry"]
        TASK["Idempotent candidate task"]

        PLANNER -->|"register chunks"| LEDGER
        LEDGER -->|"claim runnable tasks"| EXECUTOR
        EXECUTOR --> TASK
    end

    ENGINE --> PLANNER
    TASK -->|"replace candidate partition"| DB
    ENGINE <-->|"import, comparison and plans"| DB

    subgraph CONTROLS["Repair controls"]
        VALIDATE["Exact candidate validation"]
        PUBLISH["Guarded publication"]
        RESTORE["Guarded restoration"]
    end

    ENGINE --> VALIDATE
    ENGINE --> PUBLISH
    ENGINE --> RESTORE

    VALIDATE <-->|"read source and candidate"| DB
    PUBLISH <-->|"transactional replacement"| DB
    RESTORE <-->|"verify and restore"| DB

    DB[("Workspace DuckDB database")]
    ENGINE --> EXPORT["CSV and JSON export"]
    DB --> EXPORT
    EXPORT --> DOWNLOAD["Browser download"]
```

### Storage Responsibilities

Each uploaded dataset pair receives an isolated workspace.

| Storage | Responsibility |
|---|---|
| **SQLite** | Staging task states, attempts and window leases |
| **DuckDB** | Frozen sources, plans, candidates, target rows, backups, generations and history |

Candidate rows and published target rows occupy separate tables within the **same workspace DuckDB database**.

SQLite coordinates staging execution. Publication and restoration use DuckDB transactions; there is no cross-database commit coordinator.

See [Architecture](docs/ARCHITECTURE.md) for implementation details.

---

## 🛠 Technology Stack

| Layer | Technology |
|---|---|
| **Interface** | HTML, CSS and JavaScript |
| **HTTP server** | Python standard-library `ThreadingHTTPServer` |
| **Reconciliation and repair** | Python |
| **Workspace storage** | DuckDB |
| **Task ledger** | SQLite |
| **Command-line interface** | Typer |
| **Automated testing** | pytest |
| **Code checks** | Ruff |
| **Browser acceptance testing** | Playwright and Chromium |

Normal application use requires no Node.js build, Docker installation, cloud account or paid API.

---

## 🚀 Getting Started

### Prerequisites

- Python **3.10 or later**.
- A modern browser.
- Internet access for the initial dependency installation.

### 1. Clone the Repository

```bash
git clone https://github.com/mamidikhushikareddy/MEND.git
cd MEND
```

### 2. Start on Windows

Open PowerShell in the project folder:

```powershell
.\START_WORKBENCH.cmd
```

The launcher:

1. Creates a project-local virtual environment.
2. Installs the Python dependencies.
3. Checks startup requirements.
4. Selects an available port.
5. Opens the application in your browser.

Keep the terminal running. If the browser does not open automatically, use the HTTP address printed in the terminal.

Stop the server with **Ctrl+C**.

### Linux or macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]' -c constraints-tested.txt
python launch_workbench.py --demo --open --port 0
```

Open the printed HTTP address. Opening the HTML file directly does not start the application.

---

## 📥 Input Requirements

### Supported Formats

Mend accepts UTF-8 delimited text:

| Format | Delimiter |
|---|---|
| CSV | Comma |
| TSV | Tab |
| Semicolon-separated text | Semicolon |
| Pipe-separated text | Pipe |

All uploaded fields remain text, preserving leading zeros, blank cells, Unicode, quoted delimiters and quoted multiline values.

### Record Identity

Select one column that identifies a record.

- Source keys must be unique within each date.
- Without a date column, source keys must be unique across the entire table.
- Blank record keys are rejected.
- Target duplicates are accepted so they can be detected.

Composite-key configuration is not included. Prepare a unique key column before uploading when multiple fields define record identity.

### Column Mapping

- Column names must be nonempty and unique.
- Source and target must share the same column names.
- Column order may differ.
- Every row must match its file’s header structure.

Values are compared as exact text. For example, `10` and `10.00` are different values.

### Date Mapping

Optional date columns support:

- ISO dates and timestamps.
- `DD/MM/YYYY`.
- `MM/DD/YYYY`.

ISO timestamp dates are used as written, without timezone conversion.

Without a date column, all records use the internal partition `1970-01-01`. The interface sets the corresponding default range.

The **Until** date is exclusive.

### File and Scope Limits

| Setting | Limit |
|---|---|
| File size | 4 MB per file |
| Records | 50,000 per file |
| Columns | 100 per file |
| Comparison range | 3,660 dates |

XLSX, PDF, image and arbitrary binary uploads are not supported. Export spreadsheets as UTF-8 CSV before uploading.

### Source Completeness

The source must contain every expected record within the chosen scope.

Target-only records become proposed deletions. A source partition containing no records is treated as intentionally empty.

Exact comparison establishes consistency with the selected source. It does not establish that the source itself is correct.

---

## 🧪 Try the Examples

### Public Weather Demonstration

The included example contains **1,461 Seattle daily weather observations** covering 2012–2015.

The local demonstration target deliberately contains:

- A missing date.
- A changed value.
- A duplicated record.

Source and target totals can remain equal despite these differences.

Dataset provenance is recorded in:

```text
examples/seattle-weather-source.json
```

These faults are injected into the local target; they are not claimed errors in the published source dataset.

### Upload Your Own Order Example

Use the synthetic instructional files:

```text
examples/orders_source.csv
examples/orders_target.csv
```

Select:

| Field | Column |
|---|---|
| Record key | `order_id` |
| Optional date | `order_date` |

Compare the files, inspect the differences, validate a normal candidate, publish, download the repaired CSV, and restore the previous target.

---

## 📂 Project Structure

| Path | Purpose |
|---|---|
| `src/bfc/workbench/static/` | Browser interface |
| `src/bfc/workbench/server.py` | HTTP API and workspace routing |
| `src/bfc/tabular.py` | File inspection and column mapping |
| `src/bfc/repair.py` | Comparison, staging, publication, restoration and export |
| `src/bfc/planner.py` | Deterministic date-window planning |
| `src/bfc/executor.py` | Task execution and retry handling |
| `src/bfc/ledger.py` | SQLite task states and leases |
| `tests/` | Automated tests |
| `validation/` | Acceptance-check scripts |
| `examples/` | Public dataset and instructional files |
| `docs/` | Architecture and design documentation |
| `launch_workbench.py` | Application launcher and startup diagnostics |

---

## ✅ Validation

### Run the Checks on Windows

```powershell
.\RUN_TESTS.cmd
```

### Run Individual Checks

From the activated project environment:

```bash
python -m pytest -q
python -m ruff check .
python validation/run_acceptance.py
```

Checks cover source comparison, candidate validation, target drift, transactional publication, restoration, workspace isolation and HTTP request guards.

Optional dependencies and operating-system-specific checks may be skipped. A skipped test is not a successful execution.

### Browser Acceptance Testing

```bash
python validation/check_ui_extended.py --browser PATH_TO_CHROMIUM
```

This development-only check requires Playwright and Chromium. Neither is required for normal application use.

It exercises uploads, comparison, validation, publication, CSV export, evidence download, saved-plan selection, restoration, workspace switching and mobile layouts.

---

## ⚙️ Available Commands

| Command | Purpose |
|---|---|
| `.\START_WORKBENCH.cmd` | Prepare the environment and launch the application |
| `.\CHECK_WORKBENCH.cmd` | Check startup requirements |
| `.\RUN_TESTS.cmd` | Run automated validation |
| `python launch_workbench.py --demo --open --port 0` | Launch the included demonstration |
| `python -m pytest -q` | Run the automated test suite |
| `python -m ruff check .` | Check Python code |
| `python validation/run_acceptance.py` | Run the dataset acceptance scenario |

---

## 🔧 Troubleshooting

<details>
<summary><strong>The browser does not open</strong></summary>

Keep the terminal running and open the HTTP address printed by the launcher.

</details>

<details>
<summary><strong>The interface reports a disconnected session</strong></summary>

Confirm that the server is running. Reload the page using its current HTTP address.

</details>

<details>
<summary><strong>An upload is rejected</strong></summary>

Check the file encoding, column names, selected record key, date format and file limits.

Source keys must be unique within the selected partition.

</details>

<details>
<summary><strong>Publication is blocked</strong></summary>

Inspect the candidate validation and target baseline. If the target changed after planning, compare again to create a fresh plan.

</details>

<details>
<summary><strong>Restoration is blocked</strong></summary>

A newer target version, changed published content or changed backup can make restoration ineligible.

</details>

<details>
<summary><strong>Automated validation fails</strong></summary>

Capture the first error from the project folder:

```powershell
.\.venv\Scripts\python.exe -m pytest -x -vv --tb=long
```

</details>

---

## 📌 Operational Scope

Mend runs locally with **one writer per workspace**.

Publication and restoration use content fingerprints and version checks. Snapshots, candidates, backups and history are retained in the workspace.

This version does not include:

- Live database connectors or external database writeback.
- Distributed workers or multi-host fencing.
- Multi-user authentication.
- Automatic snapshot or backup retention.
- Tamper-proof audit storage.
- Semantic validation of source correctness.

The local development server should not be exposed publicly. Transaction exception tests do not establish behavior under power loss.

---

## 📄 Licence

See [LICENSE](LICENSE) and the notices in [LICENSES](LICENSES/) for the applicable licence terms and copyright notices.

---

<div align="center">

### 🧩 Mend

*Clear differences. Validated repairs. Controlled changes.*

</div>
