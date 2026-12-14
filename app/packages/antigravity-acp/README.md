# antigravity-acp: Antigravity adapter of the 0705 gateway

> Vendored copy of the library module `modules/06-artificial-intelligence/0607-agent-runtime/antigravity-acp` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Runs `agy acp` natively on the gateway host, with the host user's own Antigravity login, one process per job in its own process group, and plays the ACP client over its stdio with the `agent-client-protocol` package 1.1.0.

Contract: [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md), version 4. Module version 0.5.0, status in `module.yaml`. Python distribution `gw-runtime-antigravity`, package `gw_runtime_antigravity`; depends on `gw-tooling` and `agent-client-protocol==1.1.0`.

## Interface

- Class `gw_runtime_antigravity.AntigravityRuntime(config: RuntimeConfig)`, name `antigravity`, capabilities `interrupt`, `delete`, `resume`, `delegate`; no `steer`, no `archive`.
- Launch: the adapter starts `agy acp` itself, with no `--sandbox` flag, so Antigravity applies the host user's own settings ([ADR 0011](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md)), with `start_new_session=True` and wraps its stdio in `acp.ClientSideConnection`; it does not use `spawn_agent_process`, which trims the environment and starts no new session.
- Permissions: a `request_permission` gets the `cancelled` outcome; the adapter records a `permission` event and a question from `permission_request()`, sends `session/cancel`, and returns `completed` with the question, so the job ends `needs_input`. With `approvals = "auto"` ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)) it answers the `selected` outcome of the `allow_once` option, or of the `allow_always` option when no `allow_once` is offered ([ADR 0013](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0013-unrestricted-workers-under-auto.md), <https://agentclientprotocol.com/protocol/tool-calls#permission-options>), and records a `permission` event with `allow`; only a request without any allow-kind option is declined as above. Set the sandbox and the deny, ask, and allow lists in `~/.gemini/antigravity-cli/settings.json` (<https://antigravity.google/docs/sandbox>, <https://antigravity.google/docs/permissions>).
- Delegation: the gateway MCP entry is an ACP `HttpMcpServer` with an `Authorization: Bearer <capability token>` header.
- The job instructions prefix the first prompt, because ACP has no system prompt slot every agent honours.
- Probe: `agy --version`; `logged_in` is `None`, because no login status command is documented.
- No `background` capability ([ADR 0014](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)): an ACP prompt turn ends with a `stopReason` and `session/cancel` cancels it; the protocol has no background task notion (<https://agentclientprotocol.com/protocol/prompt-turn>), so the worker instructions keep the foreground rule.

## Tests

- Unit: `cd app/packages/antigravity-acp && pytest` in the project test image (see the root `README.md`) (12 tests, both approvals modes).
- Contract: live case T0607-21 runs on the user's computer with `LIVE_RUNTIME=antigravity`; not run (not-tested-for-real).

## Unverified

- That `agy acp` ever offers `allow_always` without `allow_once`: live run 4 saw `allow_once` on 8 of 8 requests (live case T0607-25). The Antigravity permissions page states that its CLI rules also apply to custom `agy acp` clients.
- The session config option ids `model` and `thought_level`, the `agy models` output format, and `agy conversations clean -y <id>` for delete.
- The official documentation URL in `module.yaml`.
