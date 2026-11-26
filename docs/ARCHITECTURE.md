# Backfill Captain: implemented architecture

```mermaid
flowchart TD
    A[Source and optional target CSV] --> B[Column and key mapping]
    B --> C[Four-step browser UI]
    C --> D[Loopback HTTP API]
    D --> E[Workspace router]
    E --> F[Serialized repair engine]
    F --> G[(DuckDB workspace)]
    F --> H[Chunk planner and executor]
    H --> I[(SQLite staging ledger)]
    H --> G
    G --> J[Exact candidate validation]
    J --> K[Transactional publication]
    K --> G
    G --> L[Guarded version restore]
    L --> G
```

Each uploaded dataset pair has its own workspace database and ledger. The included weather example uses the default workspace. The router uses opaque workspace IDs; the browser sends its selection in X-BFC-Workspace. Unfinished imports are excluded from workspace discovery.

| Module | Responsibility |
|---|---|
| launch_workbench.py | Select local source checkout and run startup diagnostics |
| workbench/static | Input, compare, validate and publish views; CSV preview and column mapping |
| workbench/server.py | Loopback HTTP, local token/origin guards, workspace routing |
| tabular.py | Delimited-file parsing, full textual row preservation, keys and date mapping |
| repair.py | Snapshots, exact comparisons, revision identities, candidates, publish and restore |
| planner.py / executor.py | Existing daily chunk planning and retry execution |
| ledger.py | Existing SQLite task states and job-scoped leases |
| cli.py / reconcile.py | Original synthetic-data CLI and per-day numeric verification; separate from generic UI |
| airflow_factory.py | Optional original Airflow integration, not required for local UI |

## Data contract

Supported uploads are UTF-8 CSV, TSV, semicolon or pipe-delimited text with nonempty, unique headers. All fields remain strings. The user chooses one record-key column and optionally a date column; a table without dates uses one internal partition. Keys are unique per source date. The target may contain duplicates so they can be detected. Source and target column names must match; column order may differ. Up to 4 MB, 50,000 rows and 100 columns per file, and 3,660 dates per plan.

The internal signed integer key is derived from a SHA-256 digest of the user key; imports explicitly detect collisions within and across source/target. The original user key and all fields remain in the complete row payload. Full payload equality, rather than the derived key alone, determines record agreement. JSON object ordering is canonicalized; CSV field strings are not coerced to numbers or dates except for the chosen partition field. The numeric weather adapter remains separate and retains its original units.

## State and failure behavior

PLANNED → STAGING → STAGED or VALIDATION_FAILED → PUBLISHED → ROLLED_BACK. MATCHED has no candidate to publish. A failed/restarted staging attempt can be rebuilt from the frozen source. Starting a new attempt clears the old validation result.

Publication repeats candidate validation and checks the target row fingerprints and generation counters. All affected target rows, backups, versions and history change in one DuckDB transaction. Restore verifies version ownership, current published rows and backup fingerprints. Repeated publication or restore of a completed plan is idempotent.

The source is authoritative for the selected range. Missing source rows imply proposed target deletion; neither the software nor exact equality verifies the source's business correctness.

## Boundaries

One local process serializes work. The existing task ledger has job-scoped exact-window leases, no fencing tokens, no coordinated external live writer, and no automatic executor heartbeat. It must not be represented as a general distributed write-safety mechanism. The workbench's safety comes from process serialization plus DuckDB transaction/content/version checks.

No XLSX, PDF, image or arbitrary binary parser is included. No live connectors, multi-user access, multi-host execution, production credential management, immutable audit service or retention policy is implemented. Tests include transaction exceptions; they do not prove repair-publisher behavior under power loss. Windows command files are supplied, but this build is tested on Linux.
