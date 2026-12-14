# Contract tests for position 0301: relational database

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0301/README.md` from the library repository `phamviet86/viets-programming` at stack 0.4.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0301_relational_db.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0301` passes these cases before it `fits` this stack. The contract is [0301-relational-db.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0301-relational-db.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0301_relational_db.py`.

## Levels

- `real-local`: runs against a real SQLite file inside the gateway image in Docker. No case here needs a fake or an outside service.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0301-01 | Start the store on an empty `data_dir` | Every migration applied in order; `schema_migrations` lists them; every table of the contract exists with its columns; principal `owner` exists; `data_dir` mode `0700` and the file mode `0600` | real-local |
| T0301-02 | Read `PRAGMA journal_mode`, `synchronous`, `foreign_keys`, `busy_timeout` on a new connection | `wal`, `2` (FULL), `1`, `5000` | real-local |
| T0301-03 | Start again on a store at the latest version | No migration re-applied; no error | real-local |
| T0301-04 | Start on a database whose `schema_migrations` holds a version above the newest file | Exit code 1 with a message naming both versions; the file is unchanged | real-local |
| T0301-05 | Start with a migration file that has a syntax error | That file's transaction rolled back; earlier ones kept; exit code 1 naming the file; a backup copy written before the attempt | real-local |
| T0301-06 | `UPDATE audit ...` and `DELETE FROM audit ...` from a plain connection | Both raise; rows unchanged | real-local |
| T0301-07 | Delete a session that has jobs, events, and a capability | Jobs, events, and the capability gone by cascade; audit rows remain | real-local |
| T0301-08 | Insert a job referencing a missing session | Foreign key error | real-local |
| T0301-09 | Sessions with the same name for `owner` and `other`, then a duplicate for `owner` | First two succeed; the duplicate fails on unique `(principal, name)` | real-local |
| T0301-10 | `queued` and `running` jobs with tasks, capabilities, and a live `pgid` recorded with the current boot id; open a new store on the same file | Jobs `failed` with `gateway_restart`; tasks final; capabilities revoked; the recorded group got SIGTERM; sessions keep `vendor_id` | real-local |
| T0301-11 | A writer holds `BEGIN IMMEDIATE` for 6 s while the store layer writes | `conflict` with `reason: database busy` after about 5 s; the process stays alive | real-local |
| T0301-12 | Tasks, finished jobs, and audit rows older than `ttl_s` and `audit_retention_days` (clock moved); run the hourly cleanup | Old tasks, jobs, and audit rows removed; newer kept; `audit_no_delete` exists again after the run | real-local |
| T0301-13 | Run the daily backup while a writer is active | `gateway-<YYYYMMDD>.db` exists with no `.tmp` left; it opens and passes `PRAGMA quick_check`; only 7 copies kept after 8 runs | real-local |
| T0301-14 | Parse every migration file with a PostgreSQL parser (`pglast`) | Every DDL statement parses; no `STRICT`, `WITHOUT ROWID`, or JSON function in DDL | real-local |
| T0301-15 | Insert an event and an audit row whose payload holds `gwk_1a2b3c4d_secret`, `gwc_...`, `sk-x`, and `Bearer y` through the store layer | Each value stored as `[redacted]` | real-local |
| T0301-16 | A `running` job and a `done` job whose live `pgid` has a `pgid_boot` from another boot, and a `running` job whose live `pgid` has a null `pgid_boot`; open a new store and recover; then set the current boot id to unknown | Neither live group gets a signal; `pgid` cleared on the rows from another boot and kept on the null-boot row; `finished_jobs_with_pgid` returns no row; with an unknown current boot id no recorded group is trusted | real-local |
