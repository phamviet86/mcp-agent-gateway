# OpenCode ACP runtime

The `gw-runtime-opencode` package provides `gw_runtime_opencode.OpenCodeRuntime` for OpenCode 2.x. It uses `gw_tooling.acp` and `agent-client-protocol==1.1.0`. See [runtime configuration](../../../docs/configuration.md#runtimes-table) and the [tool reference](../../../docs/tools.md#runtimes).

- Start one `opencode acp` process per job, with the service user's profile and automatic updates disabled. Send the team HTTP entry on creation and resume. Prefix the first prompt with the worker instructions.
- Select the model, then remember the offered effort variants for that model. Use `once` for automatic approvals and `reject` for CLI approvals. OpenCode has no OS sandbox. The connector policy still needs live verification.
- Use `_session/steering` only when the agent advertises it. Interrupt with `session/cancel` and process-group cleanup. Delete with a fresh initialized ACP connection. There is no archive or background capability.
- Report prompt token counts in the job result. Store only the latest cumulative session cost as an event. There is no native plan meter.
- Run the [Docker tests](../../../CONTRIBUTING.md#run-the-tests). The fake CLI covers ACP, setup, administration, and tool calls in [the contract suite](../../../tests/contract/test_opencode_and_usage.py).
