# sqlite: state store of the 0705 gateway

> Vendored copy of the library module `modules/03-data/0301-relational-db/sqlite` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Keeps principals, API keys, capability tokens, sessions, jobs, events, tasks, control flags, and the append-only audit log in one SQLite file, `<data_dir>/gateway.db`, in WAL mode, with SQL migration files that stay portable to Postgres.

Contract: [0301-relational-db.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0301-relational-db.md), version 2. Module version 0.5.0, status in `module.yaml`. Python distribution `gw-store`, package `gw_store`, no third-party dependency.

## Files

| Path | Content |
| --- | --- |
| `src/gw_store/store.py` | `Store`: connection pragmas (WAL, `synchronous = FULL`, foreign keys, 5-second busy timeout), file modes `0700` and `0600`, `PRAGMA quick_check` at open, migrations, `BEGIN IMMEDIATE` transactions that raise `StoreBusy`, repository methods (`registered_keys()` lists the active keys of one `gw-admin register` entry), `record_pgid()` and `recorded_group()` with the boot id from `current_boot_id()`, `recover_after_restart()`, `cleanup()`, `backup()`. |
| `src/gw_store/migrations/0001-init.sql` | Schema of contract 0301. Event and audit ids are `INTEGER PRIMARY KEY` without `AUTOINCREMENT`, so the file parses as Postgres SQL. |
| `src/gw_store/migrations/0002-audit-append-only.sql` | SQLite triggers that reject `UPDATE` and `DELETE` on `audit`. |
| `src/gw_store/migrations/0003-job-pgid-boot.sql` | Column `jobs.pgid_boot`: the host boot id recorded with each `pgid`. |
| `src/gw_store/migrations/0004-api-key-registration.sql` | Column `api_keys.registration`: the `<client>:<server-name>` entry that `gw-admin register` created the key for, so a later registration of the same entry revokes it. |
| `src/gw_store/redact.py` | Redaction of `gwk_`, `gwc_`, `sk-`, `ghp_`, `github_pat_` values and `Bearer` tokens in event payloads, audit details, and error messages before they reach the database or a log line. |
| `tests/test_store.py` | Unit tests: migration order, reopen, newer schema refused, pragmas and modes, key lifecycle, audit append-only and redaction, control upsert, recorded `pgid` with its boot id, restart recovery that skips groups of another or unknown boot, keys recorded per registration. |

## Use in bp-01

- The gateway opens `Store(settings.data_dir)` at start; a failed migration or a failed `quick_check` exits with code 1.
- The job core calls every store method through `asyncio.to_thread`; `StoreBusy` becomes the tool error `conflict` with reason `database busy`.
- `Store.ping()` backs `GET /healthz`: it fails when the file is no longer readable and writable.

## Tests

- Unit: `cd app/packages/sqlite && pytest` in the project test image (see the root `README.md`) (12 tests).
- Contract: `tests/contract/test_0301_relational_db.py` of `0705-mcp-agent-gateway-py/bp-01-default`; results in its `test-report.md`.

## Notes

- Migrations live in the package (`gw_store/migrations/`), not in `src/mcp_gateway/migrations/` as the 0903 contract layout shows; the store owns its schema.
- Migration `0002` uses SQLite trigger syntax and starts with a dialect header, so the pglast portability check (T0301-14) skips it.
- Without `AUTOINCREMENT`, SQLite can reuse the id of the newest deleted event or audit row; the audit table is append-only, and event ids are only compared within one session.
- `jobs.text` and `jobs.answer` are stored as given; redaction applies on read (`transcript`) and to audit details.
- A recorded `pgid` is signalled only when its `pgid_boot` equals the current boot id (Linux `/proc/sys/kernel/random/boot_id`, macOS `sysctl -n kern.boottime`); a row from another boot is cleared at start, a row of unknown boot is never signalled, and `pgid` is cleared once its group is gone.
