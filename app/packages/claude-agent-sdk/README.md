# claude-agent-sdk: Claude Code adapter of the 0705 gateway

> Vendored copy of the library module `modules/06-artificial-intelligence/0607-agent-runtime/claude-agent-sdk` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Runs Claude Code natively on the gateway host, with the host user's own login, through the Claude Agent SDK for Python 0.2.193, one CLI process per job in its own process group, with the host user's own Claude Code settings.

Contract: [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md), version 4. Module version 0.5.0, status in `module.yaml`. Python distribution `gw-runtime-claude`, package `gw_runtime_claude`; depends on `gw-tooling` and `claude-agent-sdk==0.2.193`.

## Interface

- Class `gw_runtime_claude.ClaudeRuntime(config: RuntimeConfig)`, name `claude`, capabilities `steer`, `interrupt`, `delete`, `resume`, `delegate`, `background`.
- Launch: the SDK's `cli_path` points at a generated launcher script that writes its pid, calls `os.setsid()`, drops every `GW_*` variable except `GW_INSIDE`, `GW_CAP_TOKEN`, and `GW_MCP_URL`, and `exec`s the configured `claude`. The recorded pid is the process group id the job core kills.
- Options: no `permission_mode`, `setting_sources`, or `sandbox`, so the CLI loads the user, project, and local settings and their `permissions` and `sandbox` blocks ([ADR 0011](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md), <https://code.claude.com/docs/en/agent-sdk/permissions>); `strict_mcp_config=True`; preset `claude_code` system prompt with the job instructions appended; `mcp_servers` is the path of a `0600` file `{"mcpServers": {...}}` in the launcher's `0700` temporary folder (`write_mcp_config()`), so the capability token never appears in the CLI's `--mcp-config` argument; the file is removed when the run ends.
- Permissions: `can_use_tool` runs only when the settings leave a tool call to a prompt; it records a `permission` event and a question from `permission_request()` and returns `PermissionResultDeny(interrupt=True)`, so the job ends `needs_input`. With `approvals = "auto"` ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)) it returns `PermissionResultAllow()` and records a `permission` event with `allow`; deny rules and hooks still run before the callback, while `ask` rules and critical-path removals that reach the callback are allowed. Under [ADR 0013](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0013-unrestricted-workers-under-auto.md) the gateway sets no limit on workers; the adapter still passes no `bypassPermissions`, because the callback already allows every call, and the user's deny rules stay the user's own configuration.
- Delegation: the gateway MCP entry is `{"type": "http", "url": <GW_MCP_URL>, "headers": {"Authorization": "Bearer <capability token>"}}`.
- Background work ([ADR 0014](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)): `Background` tracks `TaskStartedMessage`, `TaskNotificationMessage`, `TaskUpdatedMessage`, and the `background_tasks_changed` system message, as worker-hub's `track_background` does, and emits `background` events. A `ResultMessage` that arrives while a task runs is held; the run ends with the result of the turn after the last task (an empty result with `num_turns` 0 is a batched notification and is skipped), or with the held result when no turn starts within `BACKGROUND_SETTLE_S` (30 s). `interrupt()` calls `client.stop_task()` for each running task and waits up to `BACKGROUND_STOP_S` before `client.interrupt()` and the process-group kill (<https://code.claude.com/docs/en/agent-sdk/python>).
- Probe: `claude --version` and `claude auth status` (exit 0 logged in, 1 not).

## Tests

- Unit: `cd app/packages/claude-agent-sdk && pytest` in the project test image (see the root `README.md`) (13 tests: launcher process group and environment, options, capability token in a `0600` file and off the command line, event mapping, classification, missing CLI, declined permission request, allowed permission request under `auto`, background task tracking, a turn held open until the continuation result, the settle fallback, and `stop_task` on interrupt).
- Contract: live cases T0607-19 and T0607-29 (real background tasks) run on the user's computer with `LIVE_RUNTIME=claude`; not run (not-tested-for-real).

## Unverified

- The `TaskStartedMessage.data` keys `is_backgrounded` and `ambient` and the `background_tasks_changed` message with a `tasks` list come from worker-hub, not an official page; that Claude Code always starts a continuation turn after the last task ends (live case T0607-29).

- That the SDK reuses the native `claude` login with `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` unset.
- That `steer` during a turn changes the answer (drop the capability if T0607-19 shows it does not).
- The delete path: the adapter removes the session file under `~/.claude/projects/`, kept from 0.1.0.
