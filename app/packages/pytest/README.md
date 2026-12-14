# pytest: test kit of the 0705 gateway

> Vendored copy of the library module `modules/07-testing-and-quality/0701-unit-integration-test/pytest` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Provides the fake runtimes `fake` and `fake-bare`, the real `fake-agent` program they launch, a raw MCP test client for both revisions, and the case-id checker, so every local contract case of stack 0705 runs with pytest in Docker without a vendor login.

Contract: [0701-unit-integration-test.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md), version 1, and the fake runtimes of [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md). Module version 0.5.0, status in `module.yaml`. Python distribution `gw-testkit`, package `gw_testkit`, console script `fake-agent`; depends on `gw-tooling` and `httpx==0.29.0`. The blueprint installs it in its `dev` group only.

## Files

| Path | Content |
| --- | --- |
| `src/gw_testkit/fake_agent.py` | `fake-agent`: a JSON-lines runtime that reads one turn and runs its text as commands (`echo`, `wait`, `sleep`, `ask`, `fail`, `write` and `run` (act without asking), `request-write` and `request-run` (send a permission request and act only on `allow`), `spawn-child`, `ignore-term`, `delegate`, `spawn`, `token-file`, `call`, `probe-env`, `probe-cwd`, `background` (a task in its own session that outlives the first result; `stop_task` kills it)); sessions under `<cwd>/.fake-sessions/`; `--version`, `--delete <id>`. |
| `src/gw_testkit/fake_runtime.py` | `FakeRuntime` (every capability including `background`, narrowed by `GW_FAKE_CAPABILITIES`; with `background` a result that arrives while a task runs is held and `interrupt()` sends `stop_task` first) and `FakeBareRuntime` (none); probe input `GW_FAKE_LOGGED_IN`, overridden per runtime by a suffix such as `_FAKE_BARE`; a permission request is answered `allow` under `RuntimeConfig.approvals = "auto"` and `cancel` with a lead question under `cli`. |
| `src/gw_testkit/mcp.py` | `McpClient` on httpx: raw status codes, extra `_meta` keys and headers per `call()`, headers, SSE comment lines, both revisions, `wait_job()`, `wait_task()`. |
| `src/gw_testkit/case_ids.py` | `load_cases()`, `case_of()`, `compare()` for T0701-02: test names `test_<case id>_<short-name>`. |
| `tests/test_testkit.py` | Unit tests: case-id parsing and comparison, `fake-agent` echo, version, failure, permission requests, a background task and its continuation result, and `stop_task`; the fake runtime in both approvals modes. |

## Use in bp-01

- `tests/conftest.py` of the blueprint starts one `mcp-gateway serve` per integration test with the fake runtimes and creates keys with `gw-admin`.
- `tests/check_case_ids.py` of the blueprint collects the suite and compares it with every `system-design/contract-tests/*/README.md` table.

## Tests

- Unit: `cd app/packages/pytest && pytest` in the project test image (see the root `README.md`) (7 tests).
- Contract: `tests/contract/test_0701_harness.py` of `0705-mcp-agent-gateway-py/bp-01-default`.

## Notes

- `fake-agent` is the real program of the fake adapters, so cases T0607-01 to T0607-11, T0607-14 to T0607-18, and T0607-23 run `real-local` against it.
