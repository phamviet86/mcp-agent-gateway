# fastmcp: MCP front and runtime interface of the 0705 gateway

Serves the gateway tools (the `simple` and `full` sets) over Streamable HTTP at `POST /mcp` on `127.0.0.1`, in MCP revisions 2026-07-28 and 2025-11-25 on the same endpoint, behind the request checks of contract 0602, and defines the `AgentRuntime` Protocol that the 0607 adapters implement.

Contract: [0602-agent-tooling.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md), version 7 (stack 1.0.0), and the Protocol part of [0607-agent-runtime.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-tooling`, package `gw_tooling`; depends on `gw-auth` and `starlette==1.10.0`.

## Files

| Path | Content |
| --- | --- |
| `src/gw_tooling/guard.py` | `GatewayGuard`, a pure ASGI middleware: `Host` allow-list (421), `Origin` allow-list (403), path and method (404, 405), `GET /healthz`, a key in the query string refused with 400 (`key`, `token`, `api_key`, `access_token`), bearer check through `gw_auth` (401 with `WWW-Authenticate`, 429, 503), 4 MiB body limit. `build_app()` assembles the Starlette app. |
| `src/gw_tooling/acp.py` | Internal ACP client for Antigravity and OpenCode. The vendor adapters supply the Python ACP SDK. |
| `src/gw_tooling/front.py` | `McpFront`: JSON-RPC handling (`CallContext.meta` and `CallContext.user_agent` carry the request `_meta` and `User-Agent` header to the tool layer, for the Codex completion message) for both revisions (`_meta` protocol version selects 2026-07-28, `initialize` selects stateless 2025-11-25), `tools/list`, `tools/call` (a tool outside the caller's tool set answers `insufficient_scope` with `tool_set`; a worker calling `runtimes` is told it is for client keys), both task designs, SSE responses with `: ping` comments every `keepalive_s`; `wait` is always answered as SSE (`STREAMED_TOOLS`). The tool layer sits behind the `Backend` Protocol; the server name defaults to `mcp-agent-gateway` and the version to `1.0.0`. |
| `src/gw_tooling/tools.py` | The full set (`full_tools()`: the 12 `ToolDef` entries of 0.5.0 in fixed order) and the simple set (`simple_tools()` and `runtime_tool(name)`: one runtime tool per enabled runtime, then `wait`, `status`, `stop`, `reply`, `runtimes`; a worker gets the set without `runtimes`), each `ToolDef` with its `tool_set`, scopes, annotations, input and output schemas; the descriptions tell a client model the team-leader workflow (open a team, keep its label, assign in parallel, `wait` or work on, read with `status`, relay with `reply`); `validate()` checks the schema subset they use. |
| `src/gw_tooling/runtime_api.py` | `AgentRuntime` and `RunHandle` Protocols, `JobSpec`, `RuntimeConfig` (`cli`, `approvals`), `RunResult`, `UpdatePlan` and `McpPlan` with the Protocol methods `update_plan()` and `mcp_plan()` (contract 0607 version 7), `resolved_cli()`, adapter errors, `permission_request()` (event and question for a declined permission request), `permission_allowed()` (event for a request allowed under `approvals = "auto"`), `CAPABILITIES` (with `background`, stack decision 15), `background_event()`, `BACKGROUND_STOP_S`, `with_questions()`, `parse_questions()`, `child_env()` (drops every `GW_*` variable, `MCP_AGENT_GATEWAY_API_KEY`, and `MCP_GATEWAY_API_KEY`), `group_alive()`, `JsonLinesProcess`. |
| `tests/test_tooling.py` | Unit tests: tool table, schema errors, guard hosts, declined and allowed permission requests, child environment, question parsing, result helpers, the `background` capability and event, the simple tool set and its schemas, the query-string key refusal, the client key kept out of the child environment. |

## Use in bp-01

- `mcp_gateway.server.create_app()` builds `McpFront(core)`, wraps it in `GatewayGuard`, and runs it with uvicorn on `127.0.0.1:<port>`.
- `mcp_gateway.tool_layer.ToolLayer` of bp-01 implements `Backend` over the 0203 engine `gw_jobs.TeamJobEngine`; the adapters import their types from `gw_tooling.runtime_api`.

## Tests

- Unit: `cd modules/06-artificial-intelligence/0602-agent-tooling/fastmcp && pytest` in the blueprint test image (11 tests on 1.0.0).
- Contract: `tests/contract/test_0602_agent_tooling.py` of `0705-mcp-agent-gateway-py/bp-01-default`, every tool case on both revisions.

## Notes

- Deviation (ADR 0010 fallback clause): the MCP request layer is hand-written on Starlette instead of fastmcp's `http_app`, because the gateway needs both revisions and both task designs on one endpoint; whether fastmcp 4.2.9 serves that is unverified. fastmcp is in the blueprint's dev group only. The module id stays `fastmcp` until a later blueprint moves the front onto fastmcp or renames the module.
- Deviation: `list` returns `{"sessions": [...]}`, because MCP structured content must be an object.
