# Contract tests for position 0701: unit and integration tests

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0701/README.md` from the library repository `phamviet86/viets-programming` at stack 1.0.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0701_harness.py`, every `blueprints/bp-01-default/` path below maps to the project root (`app/` for the uv project), and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0701` passes these cases before it `fits` this stack. The contract is [0701-unit-integration-test.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md). These cases test the harness itself; write them later in `blueprints/bp-01-default/tests/contract/test_0701_harness.py` plus `tests/check_case_ids.py`.

## Levels

- `real-local`: runs the Compose harness in Docker under `~/Dev/0705-mcp-agent-gateway-py-bp-01` in this container.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0701-01 | `docker compose -f tests/docker/compose.yaml run --rm tests pytest --collect-only -q -m "unit or integration"` | Exit 0 | real-local |
| T0701-02 | `check_case_ids.py` parses every `system-design/contract-tests/*/README.md` table and compares case ids with collected test names | Every `real-local` or `simulated` case has exactly one test named after it; no test lacks a case | real-local |
| T0701-03 | Check the markers of every collected test | Each test has exactly one of `unit`, `integration`, `live` | real-local |
| T0701-04 | Run the deliberately failing sample in `tests/harness_samples/` alone | Exit code 1; `/out/junit.xml` lists the failure | real-local |
| T0701-05 | Run a sample test that records the revision the `mcp_client` fixture gave it | It runs twice, once per revision `2026-07-28` and `2025-11-25`, both over `http://127.0.0.1:<port>/mcp` | real-local |
| T0701-06 | `docker compose -f tests/docker/compose.yaml up -d gateway`, wait for health, then read the listening sockets from the `tests` container | The health check passes; the gateway listens only on `127.0.0.1`; the `tests` container reaches it there | real-local |
| T0701-07 | `pytest -m live` without `LIVE_RUNTIME` | Every test skipped with reason `not-tested-for-real` | real-local |
| T0701-08 | After a full run, inspect the host and the repository | No virtual environment, package install, or test output in the repository; all output under `~/Dev/0705-mcp-agent-gateway-py-bp-01` | real-local |
