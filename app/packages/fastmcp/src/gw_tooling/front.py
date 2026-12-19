"""MCP request layer for revisions 2026-07-28 and 2025-11-25 on one Streamable HTTP endpoint.

Contract 0602 and ADR 0010 fallback clause: the task methods of both revisions live in this layer and the
job core sits behind the `Backend` protocol. Requests reach this layer only after `GatewayGuard` passed
them and stored the verified principal in `CURRENT`.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from gw_auth import Principal
from gw_tooling.tools import SchemaError, ToolDef, validate

log = logging.getLogger("gw_tooling")

REV_NEW = "2026-07-28"
REV_OLD = "2025-11-25"
SUPPORTED = [REV_NEW, REV_OLD]
PV_KEY = "io.modelcontextprotocol/protocolVersion"
CAPS_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
TASKS_EXT = "io.modelcontextprotocol/tasks"
RELATED_TASK = "io.modelcontextprotocol/related-task"
LIST_TTL_MS = 60_000
MAX_BODY = 4 * 1024 * 1024
INSTRUCTIONS = (
    "This gateway is a pool of coding workers (Claude Code, Codex, Antigravity, OpenCode sessions) on its host, and you lead "
    "the team. Give each task to a suitable worker with the runtime tool named after it; the first call opens "
    "your team and its receipt names the team label, such as 1.2: pass team with that label in every later call. "
    "Run independent tasks in parallel, then call wait(jobs) or keep working and read results with status. "
    "Answer a worker's questions or pass results between workers with reply; stop a job with stop. "
    "Keys with the full tool set use assign and result instead.")
STREAMED_TOOLS = ("wait",)   # answered as SSE with keepalive comments (contract 0602, Streaming and keepalive)


@dataclass(frozen=True)
class RequestInfo:
    principal: Principal
    correlation: str
    local_host: bool
    cf_connecting_ip: str | None


CURRENT: contextvars.ContextVar[RequestInfo] = contextvars.ContextVar("gw_request")


@dataclass
class CallContext:
    principal: Principal
    revision: str
    correlation: str
    local_host: bool = True
    cf_connecting_ip: str | None = None
    tasks_requested: bool = False
    task_ttl_ms: int | None = None
    client_caps: dict[str, Any] = field(default_factory=dict)
    # The request's `params._meta` as the client sent it (client info, vendor keys such as Codex's
    # `x-codex-turn-metadata`); the job core reads it for the Codex completion message (stack decision 16).
    meta: dict[str, Any] = field(default_factory=dict)
    # The request's `User-Agent` header. Codex sends `codex-mcp-client/<version>` on every request, while its
    # client info arrives only in `initialize`, which the stateless gateway does not keep (live run 6).
    user_agent: str | None = None


class Backend(Protocol):
    def visible_tools(self, principal: Principal) -> list[ToolDef]: ...

    def tool(self, name: str) -> ToolDef | None: ...

    async def call_tool(self, ctx: CallContext, tool: ToolDef, args: dict[str, Any]) -> dict[str, Any]:
        """Return {"kind": "result", "structured": ..., "is_error": bool} or {"kind": "task", "task": {...}}."""

    async def task_get(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None: ...

    async def task_update(self, ctx: CallContext, task_id: str, responses: dict[str, Any]) -> dict[str, Any] | None: ...

    async def task_cancel(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None: ...

    async def task_wait(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None:
        """2025-11-25 `tasks/result`: wait until the task is final, then return its CallToolResult."""

    async def task_list(self, ctx: CallContext) -> list[dict[str, Any]]: ...

    def keepalive_s(self) -> int: ...


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None, http: int = 200) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.http = http


def text_result(structured: Any, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False)}],
            "structuredContent": structured, "isError": is_error}


def tool_error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"kind": "result", "structured": {"error": {"code": code, "message": message, **extra}}, "is_error": True}


def sse_event(payload: dict[str, Any]) -> bytes:
    return f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


class McpFront:
    def __init__(self, backend: Backend, server_name: str = "mcp-agent-gateway", server_version: str = "1.0.0") -> None:
        self.backend = backend
        self.server_name = server_name
        self.server_version = server_version

    def _finish(self, revision: str, result: dict[str, Any], result_type: str = "complete") -> dict[str, Any]:
        if revision == REV_NEW:
            result.setdefault("resultType", result_type)
            meta = dict(result.get("_meta") or {})
            meta[SERVER_INFO_KEY] = {"name": self.server_name, "version": self.server_version}
            result["_meta"] = meta
        return result

    async def post_mcp(self, request: Request) -> Response:
        info = CURRENT.get()
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return JSONResponse({"error": "request body larger than 4 MiB"}, status_code=413)
        try:
            body = json.loads(raw)
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                                status_code=400)
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "invalid request; batches are not supported"}},
                                status_code=400)
        if "id" not in body:
            return Response(status_code=202)
        rid = body["id"]
        request.state.rpc_id = rid
        try:
            result = await self.dispatch(request, info, body)
        except RpcError as err:
            error: dict[str, Any] = {"code": err.code, "message": err.message}
            if err.data is not None:
                error["data"] = err.data
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": error}, status_code=err.http)
        except Exception:  # noqa: BLE001
            log.exception("unhandled fault correlation=%s", info.correlation)
            return JSONResponse({"jsonrpc": "2.0", "id": rid,
                                 "error": {"code": -32603, "message": f"internal error ({info.correlation})"}})
        if isinstance(result, Response):
            return result
        return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})

    def _revision(self, request: Request, method: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        meta = params.get("_meta") or {}
        header = request.headers.get("mcp-protocol-version")
        if not isinstance(meta, dict):
            raise RpcError(-32602, "_meta must be an object", http=400)
        if PV_KEY in meta:
            version = meta[PV_KEY]
            if version not in SUPPORTED:
                raise RpcError(-32022, "unsupported protocol version", {"supported": SUPPORTED, "requested": version},
                               http=400)
            caps = meta.get(CAPS_KEY) or {}
            if not isinstance(caps, dict):
                raise RpcError(-32602, "invalid client capabilities", http=400)
            return str(version), caps
        if method == "initialize":
            return REV_OLD, {}
        if header == REV_NEW:
            raise RpcError(-32602, f"missing _meta {PV_KEY}", http=400)
        if header and header not in SUPPORTED:
            raise RpcError(-32022, "unsupported protocol version", {"supported": SUPPORTED, "requested": header},
                           http=400)
        return REV_OLD, {}

    async def dispatch(self, request: Request, info: RequestInfo, body: dict[str, Any]) -> dict[str, Any] | Response:
        method = str(body["method"])
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        revision, caps = self._revision(request, method, params)
        ctx = CallContext(principal=info.principal, revision=revision, correlation=info.correlation,
                          local_host=info.local_host, cf_connecting_ip=info.cf_connecting_ip, client_caps=caps,
                          meta=dict(params.get("_meta") or {}), user_agent=request.headers.get("user-agent"))
        if method == "initialize":
            return {"protocolVersion": REV_OLD,
                    "capabilities": {"tools": {"listChanged": False},
                                     "tasks": {"list": {}, "cancel": {}, "requests": {"tools": {"call": {}}}}},
                    "serverInfo": {"name": self.server_name, "version": self.server_version},
                    "instructions": INSTRUCTIONS}
        if method == "ping":
            return self._finish(revision, {})
        if method == "server/discover":
            return self._finish(revision, {
                "supportedVersions": SUPPORTED,
                "capabilities": {"tools": {"listChanged": False}, "extensions": {TASKS_EXT: {}}},
                "serverInfo": {"name": self.server_name, "version": self.server_version},
                "instructions": INSTRUCTIONS, "ttlMs": LIST_TTL_MS, "cacheScope": "private"})
        if method == "tools/list":
            tools = [t.listing(revision) for t in self.backend.visible_tools(info.principal)]
            result: dict[str, Any] = {"tools": tools}
            if revision == REV_NEW:
                result.update({"ttlMs": LIST_TTL_MS, "cacheScope": "private"})
            return self._finish(revision, result)
        if method == "tools/call":
            return await self._tools_call(ctx, params, request)
        if method.startswith("tasks/"):
            return await self._tasks(ctx, method, params, request)
        raise RpcError(-32601, f"method not found: {method}")

    async def _tools_call(self, ctx: CallContext, params: dict[str, Any],
                          request: Request | None = None) -> dict[str, Any] | Response:
        name = str(params.get("name", ""))
        args = params.get("arguments")
        args = {} if args is None else args
        tool = self.backend.tool(name)
        if tool is None:
            raise RpcError(-32602, f"unknown tool: {name}")
        principal = ctx.principal
        if principal.kind == "worker":
            if not tool.worker:
                where = "is for client keys only" if tool.tool_set == "simple" else "is in the full set"
                return self._wrap(ctx, tool_error("insufficient_scope", f"workers have the simple tool set; {name} "
                                                  f"{where}", tool_set=tool.tool_set))
        else:
            if tool.tool_set not in (principal.tool_set, "both"):
                return self._wrap(ctx, tool_error("insufficient_scope", f"{name} is in the {tool.tool_set} tool "
                                                  f"set; this key has the {principal.tool_set} set",
                                                  tool_set=tool.tool_set))
            if tool.scope not in principal.scopes:
                return self._wrap(ctx, tool_error("insufficient_scope", f"the key lacks scope {tool.scope}",
                                                  scope=tool.scope))
        if not isinstance(args, dict):
            return self._wrap(ctx, tool_error("invalid_argument", "arguments must be an object", field="arguments"))
        try:
            validate(tool.input_schema, args)
        except SchemaError as err:
            return self._wrap(ctx, tool_error("invalid_argument", err.message, field=err.field))
        if tool.name == "list" and args.get("all") and "admin" not in principal.scopes:
            return self._wrap(ctx, tool_error("insufficient_scope", "list with all needs scope admin", scope="admin"))
        if tool.task_capable:
            if ctx.revision == REV_NEW:
                ctx.tasks_requested = TASKS_EXT in (ctx.client_caps.get("extensions") or {})
            elif isinstance(params.get("task"), dict):
                ctx.tasks_requested = True
                ttl = params["task"].get("ttl")
                ctx.task_ttl_ms = int(ttl) if isinstance(ttl, int) and not isinstance(ttl, bool) else None
        if tool.name in STREAMED_TOOLS and request is not None and \
                "text/event-stream" in request.headers.get("accept", ""):
            return self._stream_call(ctx, tool, args, request)
        outcome = await self.backend.call_tool(ctx, tool, args)
        return self._wrap(ctx, outcome)

    def _stream_call(self, ctx: CallContext, tool: ToolDef, args: dict[str, Any], request: Request) -> Response:
        """A blocking tool call (`wait`) as SSE, with `: ping` comments every `keepalive_s` seconds."""
        rid = request.state.rpc_id

        async def run() -> dict[str, Any]:
            return self._wrap(ctx, await self.backend.call_tool(ctx, tool, args))

        return self._sse(run(), rid)

    def _sse(self, work: Any, rid: Any) -> Response:
        keepalive = self.backend.keepalive_s()

        async def events() -> AsyncIterator[bytes]:
            waiter = asyncio.ensure_future(work)
            try:
                while True:
                    done, _ = await asyncio.wait({waiter}, timeout=keepalive if keepalive > 0 else None)
                    if done:
                        break
                    yield b": ping\n\n"
                try:
                    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "result": waiter.result()}
                except Exception:  # noqa: BLE001
                    log.exception("streamed call failed")
                    payload = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "internal error"}}
                yield sse_event(payload)
            finally:
                if not waiter.done():
                    waiter.cancel()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def _wrap(self, ctx: CallContext, outcome: dict[str, Any]) -> dict[str, Any]:
        if outcome["kind"] == "task":
            task = dict(outcome["task"])
            if ctx.revision == REV_NEW:
                return self._finish(ctx.revision, task, result_type="task")
            return {"task": task}
        return self._finish(ctx.revision, text_result(outcome["structured"], bool(outcome.get("is_error"))))

    async def _tasks(self, ctx: CallContext, method: str, params: dict[str, Any],
                     request: Request) -> dict[str, Any] | Response:
        task_id = str(params.get("taskId", ""))
        if method == "tasks/list":
            if ctx.revision == REV_NEW:
                raise RpcError(-32601, "tasks/list does not exist on 2026-07-28; use the list tool")
            return {"tasks": await self.backend.task_list(ctx)}
        if method == "tasks/result":
            if ctx.revision == REV_NEW:
                raise RpcError(-32601, "tasks/result does not exist on 2026-07-28; poll tasks/get")
            if await self.backend.task_get(ctx, task_id) is None:
                raise RpcError(-32602, "unknown task")
            return self._stream_result(ctx, task_id, request)
        if method == "tasks/get":
            task = await self.backend.task_get(ctx, task_id)
        elif method == "tasks/cancel":
            task = await self.backend.task_cancel(ctx, task_id)
        elif method == "tasks/update":
            if ctx.revision != REV_NEW:
                raise RpcError(-32601, "tasks/update exists only on 2026-07-28")
            responses = params.get("inputResponses") or {}
            if not isinstance(responses, dict):
                raise RpcError(-32602, "inputResponses must be an object")
            task = await self.backend.task_update(ctx, task_id, responses)
        else:
            raise RpcError(-32601, f"method not found: {method}")
        if task is None:
            raise RpcError(-32602, "unknown task")
        if method == "tasks/get" or ctx.revision == REV_OLD:
            return self._finish(ctx.revision, dict(task))
        return self._finish(ctx.revision, {})

    def _stream_result(self, ctx: CallContext, task_id: str, request: Request) -> Response:
        """A blocking 2025-11-25 `tasks/result` as SSE, with `: ping` comments every `keepalive_s` seconds."""
        rid = request.state.rpc_id
        keepalive = self.backend.keepalive_s()

        async def events() -> AsyncIterator[bytes]:
            waiter = asyncio.ensure_future(self.backend.task_wait(ctx, task_id))
            try:
                while True:
                    done, _ = await asyncio.wait({waiter}, timeout=keepalive if keepalive > 0 else None)
                    if done:
                        break
                    yield b": ping\n\n"
                result = waiter.result()
                if result is None:
                    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid,
                                               "error": {"code": -32602, "message": "unknown task"}}
                else:
                    result = dict(result)
                    result["_meta"] = {RELATED_TASK: {"taskId": task_id}}
                    payload = {"jsonrpc": "2.0", "id": rid, "result": result}
                yield sse_event(payload)
            finally:
                if not waiter.done():
                    waiter.cancel()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
