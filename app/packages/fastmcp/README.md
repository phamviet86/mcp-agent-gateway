# fastmcp: MCP front and runtime interface of the 0705 gateway

> Vendored copy of the library module `modules/06-artificial-intelligence/0602-agent-tooling/fastmcp` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Serves the 12 gateway tools over Streamable HTTP at `POST /mcp` on `127.0.0.1`, in MCP revisions 2026-07-28 and 2025-11-25 on the same endpoint, behind the request checks of contract 0602, and defines the `AgentRuntime` Protocol that the 0607 adapters implement.

Contract: [0602-agent-tooling.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md), version 4, and the Protocol part of [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md). Module version 0.5.0, status in `module.yaml`. Python distribution `gw-tooling`, package `gw_tooling`; depends on `gw-auth` and `starlette==1.10.0`.

## Files

| Path | Content |
| --- | --- |
| `src/gw_tooling/guard.py` | `GatewayGuard`, a pure ASGI middleware: `Host` allow-list (421), `Origin` allow-list (403), path and method (404, 405), `GET /healthz`, bearer check through `gw_auth` (401 with `WWW-Authenticate`, 429, 503), 4 MiB body limit. `build_app()` assembles the Starlette app. |
| `src/gw_tooling/front.py` | `McpFront`: JSON-RPC handling (`CallContext.meta` and `CallContext.user_agent` carry the request `_meta` and `User-Agent` header to the job core, for the Codex completion message) for both revisions (`_meta` protocol version selects 2026-07-28, `initialize` selects stateless 2025-11-25), `tools/list`, `tools/call`, both task designs, SSE responses with `: ping` comments every `keepalive_s`. The job core sits behind the `Backend` Protocol. |
| `src/gw_tooling/tools.py` | The 12 `ToolDef` entries in fixed order with scopes, annotations, input and output schemas, and `validate()` for the schema subset they use. |
| `src/gw_tooling/runtime_api.py` | `AgentRuntime` and `RunHandle` Protocols, `JobSpec`, `RuntimeConfig` (`cli`, `approvals`), `RunResult`, adapter errors, `permission_request()` (event and question for a declined permission request), `permission_allowed()` (event for a request allowed under `approvals = "auto"`), `CAPABILITIES` (with `background`, stack decision 15), `background_event()`, `BACKGROUND_STOP_S`, `with_questions()`, `parse_questions()`, `child_env()`, `group_alive()`, `JsonLinesProcess`. |
| `tests/test_tooling.py` | Unit tests: tool table, schema errors, guard hosts, declined and allowed permission requests, child environment, question parsing, result helpers, the `background` capability and event. |

## Use in bp-01

- `mcp_gateway.server.create_app()` builds `McpFront(core)`, wraps it in `GatewayGuard`, and runs it with uvicorn on `127.0.0.1:<port>`.
- `mcp_gateway.core.JobCore` implements `Backend`; the adapters import their types from `gw_tooling.runtime_api`.

## Tests

- Unit: `cd app/packages/fastmcp && pytest` in the project test image (see the root `README.md`) (9 tests).
- Contract: `tests/contract/test_0602_agent_tooling.py` of `0705-mcp-agent-gateway-py/bp-01-default`, every tool case on both revisions.

## Notes

- Deviation (ADR 0010 fallback clause): the MCP request layer is hand-written on Starlette instead of fastmcp's `http_app`, because the gateway needs both revisions and both task designs on one endpoint; whether fastmcp 4.2.9 serves that is unverified. fastmcp is in the blueprint's dev group only. The module id stays `fastmcp` until a later blueprint moves the front onto fastmcp or renames the module.
- Deviation: `list` returns `{"sessions": [...]}`, because MCP structured content must be an object.
