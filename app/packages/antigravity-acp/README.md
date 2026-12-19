# antigravity-acp: Antigravity adapter of the 0705 gateway

Runs `agy acp` natively on the gateway host, with the host user's own Antigravity login, one process per job in its own process group, and plays the ACP client over its stdio with the `agent-client-protocol` package 1.1.0.

Contract: [0607-agent-runtime.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md), version 7 (stack 1.0.0). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-runtime-antigravity`, package `gw_runtime_antigravity`; depends on `gw-tooling` and `agent-client-protocol==1.1.0`.

## Interface

- Share the stdio ACP client in `gw_tooling.acp` with OpenCode. Read the native meter with `agy usage` for [runtime usage](../../../docs/tools.md#runtimes).

- Class `gw_runtime_antigravity.AntigravityRuntime(config: RuntimeConfig)`, name `antigravity`, capabilities `interrupt`, `delete`, `resume`, `delegate`; no `steer`, no `archive`.
- Launch: the adapter starts `agy acp` itself, with no `--sandbox` flag, so Antigravity applies the host user's own settings ([ADR 0011](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md)), with `start_new_session=True` and wraps its stdio in `acp.ClientSideConnection`; it does not use `spawn_agent_process`, which trims the environment and starts no new session.
- Permissions: a `request_permission` gets the `cancelled` outcome; the adapter records a `permission` event and a question from `permission_request()`, sends `session/cancel`, and returns `completed` with the question, so the job ends `needs_input`. With `approvals = "auto"` ([ADR 0012](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)) it answers the `selected` outcome of the `allow_once` option, or of the `allow_always` option when no `allow_once` is offered ([ADR 0013](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0013-unrestricted-workers-under-auto.md), <https://agentclientprotocol.com/protocol/tool-calls#permission-options>), and records a `permission` event with `allow`; only a request without any allow-kind option is declined as above. Set the sandbox and the deny, ask, and allow lists in `~/.gemini/antigravity-cli/settings.json` (<https://antigravity.google/docs/sandbox>, <https://antigravity.google/docs/permissions>).
- Delegation: the job's own team entry `mcp-agent-gateway-team` is an ACP `HttpMcpServer` with an `Authorization: Bearer <capability token>` header; `session/new` lists only that entry, or none when the job has peers off.
- User MCP entries: the Antigravity CLI reads servers from `~/.gemini/config/mcp_config.json`, `<workspace>/.agents/mcp_config.json`, and enabled plugins (<https://antigravity.google/docs/mcp>). `gw-admin connect` adds no Antigravity entry, and ACP has no field that turns a configured entry off.
- The job instructions prefix the first prompt, because ACP has no system prompt slot every agent honours.
- Probe: `agy --version` and `agy login --status` (exit 0 signed in, 1 not, anything else `None`). Whether it reads the login under launchd is unverified (`T0607-37`).
- Models: `agy models`; `models_source` is `fallback` when it prints no model line.
- Update plan: `<cli> update`, or with `--method installer` `bash -c "curl -fsSL https://antigravity.google/cli/install.sh | bash"`.
- `mcp_plan()` gives the `mcp_entries()` names and `user_entries_off: None`, because what `agy acp` loads from the user's MCP files is unverified.
- No `background` capability ([ADR 0014](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)): an ACP prompt turn ends with a `stopReason` and `session/cancel` cancels it; the protocol has no background task notion (<https://agentclientprotocol.com/protocol/prompt-turn>), so the worker instructions keep the foreground rule.

## Tests

- Unit: `cd modules/06-artificial-intelligence/0607-agent-runtime/antigravity-acp && pytest` in the blueprint test image (13 tests, both approvals modes, the login status, and the update plan).
- Contract: live case T0607-21 runs on the user's computer with `LIVE_RUNTIME=antigravity`; not run (not-tested-for-real).

## Unverified

- That `agy acp` ever offers `allow_always` without `allow_once`: live run 4 saw `allow_once` on 8 of 8 requests (live case T0607-25). The Antigravity permissions page states that its CLI rules also apply to custom `agy acp` clients.
- The session config option ids `model` and `thought_level`, the `agy models` output format, and `agy conversations clean -y <id>` for delete.
- The official documentation URL in `module.yaml`.
- Whether `agy acp` loads the user's global and workspace MCP entries in an ACP session: the MCP page does not say; live case T0607-31 records whether a user entry named `mcp-agent-gateway` or `gateway` reached a worker.
