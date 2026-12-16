"""`GatewayGuard`: the request checks of contract 0602, in order, before any MCP handling.

1 Host allow-list (421) - 2 Origin allow-list (403) - 3 path and method (404, 405) - 4 `/healthz` skips
the rest - 5 no key in the query string (400, version 5) - 6 bearer key or capability token through `0401`
(401, 429, 503) - 7 capability tokens only with a local Host (inside the verifier) - 8 the per-principal rate
limit runs in the job core.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from gw_auth import AuthFailure, KeyVerifier, Principal, www_authenticate
from gw_tooling.front import CURRENT, MAX_BODY, McpFront, RequestInfo

log = logging.getLogger("gw_tooling.guard")

AuditFailure = Callable[[AuthFailure, str, str | None], Awaitable[None]]
Health = Callable[[], Awaitable[bool]]
QUERY_KEYS = frozenset({"key", "token", "api_key", "access_token"})
MCP_PATH = "/mcp"
INVALID_BODY = {"error": "invalid_token", "error_description": "the credentials are missing, invalid, or revoked"}


class FileGate(Protocol):
    """Routes beside the MCP endpoint whose URL carries its own credential (the file channel's one-time tickets).

    The guard checks Host and Origin for them and skips the key check; `handle` answers the request.
    """

    def match(self, path: str) -> bool: ...

    async def handle(self, request: Request) -> Response: ...


@dataclass
class GuardConfig:
    port: int
    public_hostname: str = ""
    public_path: str = ""   # a second endpoint path beside /mcp, for a front proxy that routes by path
    allowed_origins: frozenset[str] = field(default_factory=frozenset)

    @property
    def local_hosts(self) -> frozenset[str]:
        return frozenset({f"127.0.0.1:{self.port}", f"localhost:{self.port}"})

    @property
    def mcp_paths(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(p for p in (MCP_PATH, self.public_path) if p))

    @property
    def allowed_hosts(self) -> frozenset[str]:
        hosts = set(self.local_hosts)
        if self.public_hostname:
            hosts.add(self.public_hostname.lower())
        return frozenset(hosts)


class GatewayGuard:
    """Pure ASGI middleware so that every request passes the checks before routing."""

    def __init__(self, app: ASGIApp, config: GuardConfig, verifier: KeyVerifier, health: Health,
                 audit_failure: AuditFailure | None = None, files: FileGate | None = None) -> None:
        self.app = app
        self.files = files
        self.config = config
        self.verifier = verifier
        self.health = health
        self.audit_failure = audit_failure

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return
        if self.files is not None and self.files.match(scope["path"]):
            response = await self.file_route(scope, receive, self.files)
            await response(scope, receive, send)
            return
        response = await self.check(scope)
        if isinstance(response, Response):
            await response(scope, receive, send)
            return
        token = CURRENT.set(response)
        try:
            await self.app(scope, receive, send)
        finally:
            CURRENT.reset(token)

    async def file_route(self, scope: Scope, receive: Receive, files: FileGate) -> Response:
        """A ticket URL: the Host check, then the Origin check (an allowed origin or the page's own), no key."""
        request = Request(scope, receive)
        host = (request.headers.get("host") or "").strip().lower()
        if host not in self.config.allowed_hosts:
            return PlainTextResponse("", status_code=421)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self.config.allowed_origins \
                and urlsplit(origin).netloc.lower() != host:
            return PlainTextResponse("origin not allowed", status_code=403)
        return await files.handle(request)

    async def check(self, scope: Scope) -> Response | RequestInfo:
        request = Request(scope)
        host = (request.headers.get("host") or "").strip().lower()
        if host not in self.config.allowed_hosts:
            return PlainTextResponse("", status_code=421)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self.config.allowed_origins:
            return PlainTextResponse("origin not allowed", status_code=403)
        path, method = scope["path"], scope["method"]
        if path == "/healthz":
            if method not in ("GET", "HEAD"):
                return PlainTextResponse("method not allowed", status_code=405, headers={"Allow": "GET"})
            return await self.healthz()
        if path not in self.config.mcp_paths:
            return PlainTextResponse("not found", status_code=404)
        if method != "POST":
            return PlainTextResponse("method not allowed: this server has no standalone SSE stream",
                                     status_code=405, headers={"Allow": "POST"})
        if QUERY_KEYS & {k.lower() for k in request.query_params}:
            # step 5: never accept a key in the URL; no WWW-Authenticate, no failed-attempt count
            return JSONResponse({"error": "invalid_request",
                                 "error_description": "send the key in the Authorization header, never in the URL"},
                                status_code=400)
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY:
            return JSONResponse({"error": "request body larger than 4 MiB"}, status_code=413)
        correlation = secrets.token_hex(8)
        local = host in self.config.local_hosts
        cf_ip = request.headers.get("cf-connecting-ip")
        try:
            result = await self.verifier.verify(request.headers.get("authorization"), local)
        except Exception:  # noqa: BLE001
            log.exception("key verification failed correlation=%s", correlation)
            return JSONResponse({"error": "unavailable"}, status_code=503, headers={"Retry-After": "5"})
        if isinstance(result, AuthFailure):
            if self.audit_failure is not None:
                try:
                    await self.audit_failure(result, correlation, cf_ip)
                except Exception:  # noqa: BLE001
                    log.exception("audit of an auth failure failed correlation=%s", correlation)
            if result.status == 429:
                return JSONResponse({"error": "too_many_requests"}, status_code=429,
                                    headers={"Retry-After": str(result.retry_after_s or 1)})
            body = INVALID_BODY if result.error else {"error": "unauthorized",
                                                      "error_description": "send Authorization: Bearer <key>"}
            return JSONResponse(body, status_code=401, headers={"WWW-Authenticate": www_authenticate(result)})
        assert isinstance(result, Principal)
        return RequestInfo(principal=result, correlation=correlation, local_host=local, cf_connecting_ip=cf_ip)

    async def healthz(self) -> Response:
        try:
            ok = await asyncio.wait_for(self.health(), 2.0)
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "degraded"}, status_code=503)


def build_app(front: McpFront, config: GuardConfig, verifier: KeyVerifier, health: Health,
              audit_failure: AuditFailure | None = None, lifespan: Any = None,
              files: FileGate | None = None) -> GatewayGuard:
    """The ASGI app: `GatewayGuard` around a Starlette app with one route per endpoint path (`/mcp`, `public_path`)."""
    routes = [Route(path, front.post_mcp, methods=["POST"]) for path in config.mcp_paths]
    inner = Starlette(routes=routes, lifespan=lifespan)
    return GatewayGuard(inner, config, verifier, health, audit_failure, files)
