# pytest: test kit of the 0705 gateway

Provides the fake runtimes `fake` and `fake-bare`, the real `fake-agent` program they launch, a raw MCP test client for both revisions, and the case-id checker, so every local contract case of stack 0705 runs with pytest in Docker without a vendor login.

Contract: [0701-unit-integration-test.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md), version 2 (stack 1.0.0), and the fake runtimes of [0607-agent-runtime.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-testkit`, package `gw_testkit`, console script `fake-agent`; depends on `gw-tooling` and `httpx==0.29.0`. The blueprint installs it in its `dev` group only.

## Files

| Path | Content |
| --- | --- |
| `src/gw_testkit/fake_agent.py` | `fake-agent`: a JSON-lines runtime that reads one turn and runs its text as commands (`echo`, `wait`, `sleep`, `ask`, `fail`, `write` and `run` (act without asking), `request-write` and `request-run` (send a permission request and act only on `allow`), `spawn-child`, `ignore-term`, `peer <runtime> <text>` (call the runtime tool with the capability token, then `wait` until the peer is final), `peer-detach <runtime> <text>` and its alias `spawn` (answer `started <job>` at once), `token-file`, `call`, `probe-env`, `probe-cwd`, `background` (a task in its own session that outlives the first result; `stop_task` kills it)); a turn may carry `ask_first` (one permission request before the first directive) and `sleep_first`; a `wait` answered as SSE is read from its last `data:` line; sessions under `<cwd>/.fake-sessions/`; `--version` (the content of `FAKE_AGENT_VERSION_FILE` when set, else `0.6.0`), `update` (writes `FAKE_AGENT_NEXT_VERSION` or the next patch version to that file; `FAKE_AGENT_UPDATE_FAIL=1` exits 1), a version that ends in `-broken` fails every turn, `--delete <id>`. |
| `src/gw_testkit/fake_runtime.py` | `FakeRuntime` (every capability including `background`, narrowed by `GW_FAKE_CAPABILITIES`; with `background` a result that arrives while a task runs is held and `interrupt()` sends `stop_task` first) and `FakeBareRuntime` (none); probe input `GW_FAKE_LOGGED_IN`, and turn inputs `GW_FAKE_ASK_FIRST` and `GW_FAKE_SLEEP_FIRST`, each overridden per runtime by a suffix such as `_FAKE_BARE`; a permission request is answered `allow` under `RuntimeConfig.approvals = "auto"` and `cancel` with a lead question under `cli`; `update_plan()` gives `<cli> update` and `mcp_plan()` the job's own entry with `user_entries_off: True`. |
| `src/gw_testkit/stand_in_codex.py` | Stand-in `codex` (`install(folder)`): reads `$CODEX_HOME/config.toml` and the `-c mcp_servers.*` overrides, and exits 1 with "invalid transport in `mcp_servers.<name>`" when a merged entry has no `url` or `command`, as codex 0.174.0 did in live run 7 (2026-12-14); otherwise answers `--version`, `login status`, `mcp list`, and a minimal `app-server` (`initialize`, `model/list`, `thread/start`, `turn/start` answering `ok <enabled server names>`); `STAND_IN_CODEX_LOG` records each argv. Used by the Codex adapter's unit tests and contract case T0607-33. |
| `src/gw_testkit/mcp.py` | `McpClient` on httpx: raw status codes, extra `_meta` keys and headers per `call()`, headers, SSE comment lines, both revisions, `wait_job()`, `wait_task()`. |
| `src/gw_testkit/case_ids.py` | `load_cases()`, `case_of()`, `compare()` for T0701-02: test names `test_<case id>_<short-name>`; a test of a retired case is flagged like a test of an unknown case. |
| `tests/test_testkit.py` | Unit tests: case-id parsing and comparison, `fake-agent` echo, version, failure, permission requests, a background task and its continuation result, and `stop_task`, `peer` and `peer-detach` through a stub gateway, a retired case flagged; the fake runtime in both approvals modes. |

## Use in bp-01

- `tests/conftest.py` of the blueprint starts one `mcp-gateway serve` per integration test with the fake runtimes and creates keys with `gw-admin`.
- `tests/check_case_ids.py` of the blueprint collects the suite and compares it with every `system-design/contract-tests/*/README.md` table.

## Tests

- Unit: `cd modules/07-testing-and-quality/0701-unit-integration-test/pytest && pytest` in the blueprint test image (9 tests on 1.0.0).
- Contract: `tests/contract/test_0701_harness.py` of `0705-mcp-agent-gateway-py/bp-01-default`.

## Notes

- `fake-agent` is the real program of the fake adapters, so cases T0607-01 to T0607-11, T0607-14 to T0607-18, and T0607-23 run `real-local` against it.
