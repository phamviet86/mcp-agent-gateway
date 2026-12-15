# sqlite: state store of the 0705 gateway

Keeps principals, API keys, capability tokens, sessions, jobs, events, tasks, control flags, and the append-only audit log in one SQLite file, `<data_dir>/gateway.db`, in WAL mode, with SQL migration files that stay portable to Postgres.

Contract: [0301-relational-db.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0301-relational-db.md), version 7 (stack 1.0.0). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-store`, package `gw_store`, no third-party dependency.

## Files

| Path | Content |
| --- | --- |
| `src/gw_store/store.py` | `Store`: refusal of a 0.x database (`LegacyDatabase`, read through a read-only connection before any pragma, so the file stays byte-identical), connection pragmas (WAL, `synchronous = FULL`, foreign keys, 5-second busy timeout), file modes `0700` and `0600`, `PRAGMA quick_check` at open, migrations, `BEGIN IMMEDIATE` transactions that raise `StoreBusy`, repository methods (`registered_keys()` lists the active keys of one `gw-admin connect` entry; `create_key()` gives the next client number; `create_job()` opens a team with the key's next team number when asked and gives each job the next value of its team's counter `teams.last_job_number`, both in one transaction, and runs the caller's `hook` last in that transaction; `team()`, `team_by_label()`, `teams_of_key()`, `session_team()`, `jobs_of_team()`, `active_in_team()`, `peers_since()`, and `started_by()` read teams and lineage), `record_pgid()` and `recorded_group()` with the boot id from `current_boot_id()`, `recover_after_restart()`, `cleanup()`, `backup()`, and the `runtime_checks` methods `runtime_check()`, `runtime_checks()`, `record_runtime_check()`, `claim_runtime()` (one `UPDATE` that succeeds only when no unexpired activity holds the row), `set_runtime_activity()`, and `running_jobs_of_runtime()`. |
| `src/gw_store/migrations/0001-initial-schema.sql` | The schema of contract 0301 as first shipped in 1.0.0, every table except `runtime_checks`; never edited again (sha256 pinned by `test_shipped_migrations_pinned` and `T0301-23`). Event and audit ids are `INTEGER PRIMARY KEY` without `AUTOINCREMENT`, so the DDL parses as Postgres SQL; the two SQLite triggers at the end reject `UPDATE` and `DELETE` on `audit`. `api_keys.tool_set` defaults to `simple`; `api_keys.number`, `jobs.team_id`, and `jobs.number` are `NOT NULL`; `teams.last_job_number` is the team's job counter. |
| `src/gw_store/migrations/0002-runtime-checks.sql` | `runtime_checks` (contract 0301 version 7, ADR 0024), with `CREATE TABLE IF NOT EXISTS` so a version 1 database that already holds the table only records version 2 (live run 9, finding F8). |
| `src/gw_store/redact.py` | Redaction of `gwk_`, `gwc_`, `sk-`, `ghp_`, `github_pat_` values and `Bearer` tokens in event payloads, audit details, and error messages before they reach the database or a log line. |
| `tests/test_store.py` | Unit tests: the two migration files and their pinned sha256, the upgrade from version 1 with and without an existing `runtime_checks`, reopen, newer schema refused, a 0.x database refused unchanged, `NOT NULL` columns and the `simple` default, pragmas and modes, key lifecycle, audit append-only and redaction, control upsert, recorded `pgid` with its boot id, restart recovery that skips groups of another or unknown boot, keys recorded per registration, client numbers that are never reused, team and job numbering, job numbers never reused after a delete, `runtime_checks` claims and results. |

## Use in bp-01

- The gateway opens `Store(settings.data_dir)` at start; a 0.x database, a failed migration, or a failed `quick_check` exits with code 1.
- The job engine (`gw_jobs`, position 0203) and the tool layer call every store method through `asyncio.to_thread`; `StoreBusy` becomes the tool error `conflict` with reason `database busy`.
- `Store.ping()` backs `GET /healthz`: it fails when the file is no longer readable and writable.

## Tests

- Unit: `cd modules/03-data/0301-relational-db/sqlite && pytest` in the blueprint test image (21 tests on 1.0.0).
- Contract: `tests/contract/test_0301_relational_db.py` of `0705-mcp-agent-gateway-py/bp-01-default`; results in its `test-report.md`.

## Notes

- Migrations live in the package (`gw_store/migrations/`), not in `src/mcp_gateway/migrations/` as the 0903 contract layout shows; the store owns its schema.
- The two audit triggers use SQLite trigger syntax; the pglast portability check (T0301-14) skips `CREATE TRIGGER` statements and parses every other statement.
- Without `AUTOINCREMENT`, SQLite can reuse the id of the newest deleted event or audit row; the audit table is append-only, and event ids are only compared within one session.
- `jobs.text` and `jobs.answer` are stored as given; redaction applies on read (`transcript`) and to audit details.
- A recorded `pgid` is signalled only when its `pgid_boot` equals the current boot id (Linux `/proc/sys/kernel/random/boot_id`, macOS `sysctl -n kern.boottime`); a row from another boot is cleared at start, a row of unknown boot is never signalled, and `pgid` is cleared once its group is gone.
- 1.0.0 starts on a new database: a database whose `schema_migrations` names a file other than `0001-initial-schema.sql` for version 1 is a 0.x database and is refused (contract 0301, Migration rule). There is no upgrade path from 0.x.
- A 1.0.0 database at a lower version is upgraded in place: `migrate()` writes `backups/gateway-pre-migrate-<version>-<time>.db`, then applies the pending files. Never edit a shipped migration file, because an installed database never runs its version again; add the next numbered file and pin its sha256 in both tests.
- Teams are never deleted, so team numbers are not reused; job numbers come from `teams.last_job_number`, so they are not reused either.
