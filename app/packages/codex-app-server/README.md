# codex-app-server: Codex adapter of the 0705 gateway

> Vendored copy of the library module `modules/06-artificial-intelligence/0607-agent-runtime/codex-app-server` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Runs `codex app-server` natively on the gateway host, with the host user's own Codex login, one process per job in its own process group, and drives it with JSON-RPC 2.0 over stdio, one JSON message per line.

Contract: [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md), version 4. Module version 0.5.0, status in `module.yaml`. Python distribution `gw-runtime-codex`, package `gw_runtime_codex`; depends on `gw-tooling` only.

## Interface

- Class `gw_runtime_codex.CodexRuntime(config: RuntimeConfig)`, name `codex`, capabilities `steer`, `interrupt`, `archive`, `delete`, `resume`, `delegate` (`DELEGATION = True`).
- Configuration: `thread/start` sends `cwd`, `developerInstructions`, and `model`; `turn/start` sends `cwd`, `input`, `model`, and `effort`; neither sends `sandbox`, `approvalPolicy`, or `sandboxPolicy`, so codex applies `approval_policy`, `sandbox_mode`, and `sandbox_workspace_write` from the user's `~/.codex/config.toml` ([ADR 0011](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md), <https://learn.chatgpt.com/docs/config-file/config-reference>). With `approvals = "auto"` ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md), [ADR 0013](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0013-unrestricted-workers-under-auto.md)), `thread/start` and `thread/resume` add `approvalPolicy: "never"` and `sandbox: "danger-full-access"`, and `turn/start` adds `approvalPolicy: "never"`: no sandbox and no approval prompts (<https://learn.chatgpt.com/docs/app-server>, <https://learn.chatgpt.com/docs/agent-approvals-security>, <https://learn.chatgpt.com/docs/config-file/config-reference>).
- Permissions under `cli`: `item/commandExecution/requestApproval` and `item/fileChange/requestApproval` get `{"decision": "cancel"}`; `item/permissions/requestApproval` gets `{"permissions": {}}` followed by `turn/interrupt`. Each records a `permission` event and a question from `permission_request()`, so the job ends `needs_input` (<https://learn.chatgpt.com/docs/app-server>).
- Permissions under `auto` (ADR 0013): the two approval requests get `{"decision": "accept"}`; `item/permissions/requestApproval` gets the requested `permissions` back with `scope: "session"`. Each records a `permission` event with `allow` from `permission_allowed()`, which the job core writes to the audit log, and the turn goes on.
- Events: `item/completed` items map to `agent_message`, `command`, `file_change`, and `tool_call`.
- Probe: `codex --version` and `codex login status`.
- The gateway never writes the user's `~/.codex/config.toml`.
- No `background` capability ([ADR 0014](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)): `turn/completed` is "emitted when the model finishes or after a turn/interrupt", and no app-server method waits for background terminals or subagents (<https://learn.chatgpt.com/docs/app-server>), so the job ends at `turn/completed` and the worker instructions keep the foreground rule. `interrupt()` still lists and terminates background terminals (`thread/backgroundTerminals/*`, experimental); terminals left at `turn/completed` are killed with the app-server's process group at the end of the job; a terminal that left that group is not covered (unverified).

## Tests

- Unit: `cd app/packages/codex-app-server && pytest` in the project test image (see the root `README.md`) (14 tests, both approvals modes).
- Contract: live case T0607-20 runs on the user's computer with `LIVE_RUNTIME=codex` and a pinned Codex version; not run (not-tested-for-real).

## Unverified

- The app-server method and field names, carried from the 0.1.0 adapter and the library; regenerate the schema with `codex app-server generate-json-schema` for the pinned version.
- Whether `turn/completed` can arrive while background terminals or subagents still run; no page says.
- The version flag: the CLI reference names none; the adapter tries `--version`.
- That `thread/resume` honours `approvalPolicy` and `sandbox` as `thread/start` does: live run 4 saw it with `workspace-write`; `danger-full-access` has not run live (live case T0607-25).
- That app-server takes the value `danger-full-access`: the app-server page shows only `"sandbox": "workspace-write"`; the spelling comes from `--sandbox danger-full-access` and `sandbox_mode`.
- The JSON shape `{"decision": "accept"}` (the page lists the decision names without a response example), and that `item/permissions/requestApproval` carries the requested permissions in a `permissions` field (the page names only the response field).
- That omitted thread and turn fields fall back to `~/.codex/config.toml`, that `cancel` ends the turn, and the exact shape of an empty grant for `item/permissions/requestApproval`.
- Delegation is on (`DELEGATION = True`): `-c mcp_servers.gateway.url`, `bearer_token_env_var`, and `default_tools_approval_mode="approve"` reached the gateway in the live run of 2026-12-13 with codex 0.174.0. Whether a later codex build still honours `default_tools_approval_mode` is unverified; the adapter still answers an MCP elicitation request with `-32601`.
- Native subagents (`collaboration.spawn_agent`) show as `tool_call` events named `collab/<tool>`; the child threads' own commands and file changes are not forwarded.
