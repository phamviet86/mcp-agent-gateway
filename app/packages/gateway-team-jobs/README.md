# gateway-team-jobs: job and team engine of the 0705 gateway

Runs every job of the 0705 gateway: it queues jobs, starts them on the runtime adapters, places them in teams with labels such as `1.1/3`, enforces the team limits, deadlines, and the kill switch, answers `wait` and `status`, and fails the jobs a restart left running.

Contract: [0203-background-jobs.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0203-background-jobs.md), version 2 (stack 1.0.0, [ADR 0022](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0022-split-the-job-and-team-engine-into-0203.md)). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-jobs`, package `gw_jobs`, no third-party dependency.

## Files

| Path | Content |
| --- | --- |
| `src/gw_jobs/interface.py` | The contract interface, copied verbatim: `Caller`, `SubmitRequest` (with the `in_transaction` hook), `Receipt`, `JobListener`, the `JobEngine` Protocol, `JobState`, `FINAL_STATES`, and `EngineError(code, message, **fields)`. |
| `src/gw_jobs/engine.py` | `TeamJobEngine(settings, store, runtimes, now)`: the operations of the contract (`submit`, `wait`, `status`, `stop`, `reply`, `steer`, `interrupt`, `stop_chain`, `answer`, `result`, `sessions`, `transcript`, `chain`, `archive`, `delete`, `prune`, `catalog`, `smoke_run`, `check_runtime`, `pause`, `resume`), the scheduler with the runtime contract gate (a job waits while its runtime is checked or updated, starts on a version with a passing check, ends `failed` with `contract_failed` on a version with a failed one, and starts one check on a new version), the optional daily check (`EngineSettings.daily_check`), launch and run loop, deadline watch, final-state notification of each subscribed `JobListener`, restart recovery in `start()`, and the control poller that applies `pause`, a disabled principal, and the `stopping` activity of `gw-admin runtimes update`. `EngineSettings` and `RuntimeSetting` are the Protocols the gateway's settings object meets. |
| `src/gw_jobs/rules.py` | `TeamRules`: team and job labels, caller scope, team placement, team limits, chain deadline, `remaining`, starter and `peer_jobs` lineage, the `status` forms (team items carry `summary` and `updated_at`), and `wait`. |
| `src/gw_jobs/instructions.py` | `worker_instructions()`, the text each worker gets, and `TEAM_LIMIT_DEFAULTS`. |
| `src/gw_jobs/smoke.py` | `smoke_run(runtime, root, timeout=120, model=None)`: one smoke job on an adapter, called directly with no session, job, or team row (contract 0607, Smoke run). |
| `src/gw_jobs/conformance.py` | `contract_check(runtime, root, user_entries=())` and `CheckResult`: the six steps of the contract check (`version`, `login`, `models`, `smoke`, `interrupt`, `isolation`), stopping at the first failure ([ADR 0024](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0024-runtime-management.md)). |
| `tests/test_engine.py` | Unit tests with the fake runtimes of `gw-testkit`: the interface, submit and wait, teams and labels, follow-up field checks, `cwd` rules, `wait` arguments, pause, `stop` by team, `max_running`, restart recovery with two listeners (one raising), job numbers never reused, a disabled runtime, the smoke run, a check before the first job on a new version, and a runtime held by an update. |

## Use in bp-01

- `create_app()` in `src/mcp_gateway/server.py` of bp-01 builds `Store`, then `TeamJobEngine`, then the tool layer `ToolLayer` in `src/mcp_gateway/tool_layer.py`, which subscribes as the `JobListener` before `engine.start()`.
- The tool layer calls only the contract interface: it turns each MCP call into a `Caller` and one engine operation, and maps `EngineError` to the tool error with the same code.
- The tool layer writes its MCP task row and the Codex thread inside the job's own transaction through `SubmitRequest.in_transaction`.
- `gw-admin setup` and `gw-admin runtimes check|update` import `contract_check` from this package and store its result through `gw_store`.

## Tests

- Unit: `cd modules/02-server-and-api/0203-background-jobs/gateway-team-jobs && pytest` in the blueprint test image, because the fake runtime launches the installed `fake-agent` program (14 tests on 1.0.0).
- Contract: `tests/contract/test_0203_background_jobs.py` of `0705-mcp-agent-gateway-py/bp-01-default`; results in its `test-report.md`.

## Notes

- Job numbers come from the team's counter `teams.last_job_number` and are never reused, also after `delete` removes a job row.
- A disabled runtime is refused with `disabled_runtime` naming the runtime.
- Cases `T0203-01` to `T0203-38` drive the engine through a real gateway over HTTP, as they did as 0602 cases; only `T0203-39` to `T0203-42` build the engine in-process as the contract-test defaults say.
- Team folders are data (MCP service layout v3): the default root is `<data folder>/teams`. `TeamJobEngine.in_team_area()` lets a `cwd` strictly inside that root pass the `cwd` rules, and `check_root()` gives the contract check the first allowed root, else the team-folder root (made with mode `0700`), so `allowed_roots` may be empty.
- Job and session handles are `secrets.token_hex` values scoped to the caller's principal, stored before the receipt, and expiring with `[results].ttl_s` (case `T0203-60`); the engine never uses MCP roots.
