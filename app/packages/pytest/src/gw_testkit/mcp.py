"""Minimal MCP test client for revisions 2026-07-28 and 2025-11-25 over Streamable HTTP, built on httpx.

Contract tests use it to see raw status codes, headers, SSE comment lines, and JSON-RPC errors, which SDK
clients hide.
"""

from __future__ import annotations

import itertools
import json
import time
from typing import Any

import httpx

REV_NEW = "2026-07-28"
REV_OLD = "2025-11-25"
REVISIONS = (REV_NEW, REV_OLD)
TASKS_EXT = "io.modelcontextprotocol/tasks"
FINAL_STATES = ("done", "needs_input", "failed", "interrupted")
FINAL_TASK = ("completed", "failed", "cancelled", "input_required")


class RpcError(Exception):
    def __init__(self, status: int, error: dict[str, Any]) -> None:
        super().__init__(f"{status} {error}")
        self.status = status
        self.code = error.get("code")
        self.message = error.get("message")
        self.data = error.get("data")


class McpClient:
    def __init__(self, url: str, token: str | None, revision: str = REV_NEW, *, tasks: bool = False,
                 headers: dict[str, str] | None = None, timeout: float = 30.0) -> None:
        self.url = url
        self.token = token
        self.revision = revision
        self.tasks = tasks
        self.headers = headers or {}
        self.http = httpx.Client(timeout=timeout, trust_env=False)
        self.ids = itertools.count(1)
        self.initialized = False
        self.last_initialize_response: httpx.Response | None = None

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> McpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _meta(self) -> dict[str, Any]:
        caps: dict[str, Any] = {"extensions": {TASKS_EXT: {}}} if self.tasks else {}
        return {"io.modelcontextprotocol/protocolVersion": self.revision,
                "io.modelcontextprotocol/clientCapabilities": caps,
                "io.modelcontextprotocol/clientInfo": {"name": "gw-testkit", "version": "0.2.0"}}

    def post(self, body: Any, headers: dict[str, str] | None = None, *, timeout: float | None = None) -> httpx.Response:
        all_headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                       **self.headers, **(headers or {})}
        if self.token:
            all_headers["Authorization"] = f"Bearer {self.token}"
        return self.http.post(self.url, json=body, headers=all_headers,
                              timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)

    def body(self, method: str, params: dict[str, Any] | None = None, *, meta: bool = True
             ) -> tuple[dict[str, Any], dict[str, str]]:
        params = dict(params or {})
        extra: dict[str, str] = {}
        if self.revision == REV_NEW and meta:
            params["_meta"] = {**self._meta(), **params.get("_meta", {})}
            extra["MCP-Protocol-Version"] = REV_NEW
        elif self.revision == REV_OLD and method != "initialize":
            extra["MCP-Protocol-Version"] = REV_OLD
        return {"jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params}, extra

    def raw(self, method: str, params: dict[str, Any] | None = None, *, meta: bool = True,
            headers: dict[str, str] | None = None, timeout: float | None = None) -> httpx.Response:
        if self.revision == REV_OLD and not self.initialized and method not in ("initialize",):
            self.initialize()
        body, extra = self.body(method, params, meta=meta)
        return self.post(body, {**extra, **(headers or {})}, timeout=timeout)

    def request(self, method: str, params: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        resp = self.raw(method, params, **kw)
        if resp.status_code not in (200, 400):
            raise RpcError(resp.status_code, {"code": resp.status_code, "message": resp.text})
        if resp.headers.get("content-type", "").startswith("text/event-stream"):
            body = parse_sse(resp.text)[-1]
        else:
            body = resp.json()
        if "error" in body:
            raise RpcError(resp.status_code, body["error"])
        return body["result"]  # type: ignore[no-any-return]

    def initialize(self) -> dict[str, Any]:
        body, _ = self.body("initialize", {"protocolVersion": REV_OLD,
                                           "capabilities": {"tasks": {}} if self.tasks else {},
                                           "clientInfo": {"name": "gw-testkit", "version": "0.2.0"}})
        resp = self.post(body)
        data = resp.json()
        if "error" in data:
            raise RpcError(resp.status_code, data["error"])
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, {"MCP-Protocol-Version": REV_OLD})
        self.initialized = True
        self.last_initialize_response = resp
        return data["result"]  # type: ignore[no-any-return]

    def list_tools(self) -> list[dict[str, Any]]:
        return self.request("tools/list")["tools"]  # type: ignore[no-any-return]

    def call_raw(self, tool: str, args: dict[str, Any] | None = None, *, task: bool = False,
                 meta: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        """`meta` adds keys to `params._meta` (both revisions), as a client such as Codex sends its own keys."""
        params: dict[str, Any] = {"name": tool, "arguments": args or {}}
        if task and self.revision == REV_OLD:
            params["task"] = {"ttl": 600000}
        if meta:
            params["_meta"] = dict(meta)
        return self.request("tools/call", params, headers=headers)

    def call(self, tool: str, args: dict[str, Any] | None = None, *, meta: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None) -> dict[str, Any]:
        """Return structuredContent; business errors come back as {"error": {...}}."""
        return self.call_raw(tool, args, meta=meta, headers=headers).get("structuredContent") or {}

    def wait_job(self, job: str, states: tuple[str, ...] = FINAL_STATES, timeout: float = 60) -> dict[str, Any]:
        """Poll `result(job)`; a `simple` key, which has no `result`, polls `status(job)` instead."""
        end = time.time() + timeout
        record: dict[str, Any] = {}
        tool = "result"
        while time.time() < end:
            record = self.call(tool, {"job": job})
            if tool == "result" and (record.get("error") or {}).get("code") == "insufficient_scope":
                tool = "status"
                continue
            if record.get("state") in states or "error" in record and "job" not in record:
                return record
            time.sleep(0.3)
        raise AssertionError(f"job {job} did not reach {states}: {record}")

    def wait_task(self, task_id: str, statuses: tuple[str, ...] = FINAL_TASK, timeout: float = 60) -> dict[str, Any]:
        end = time.time() + timeout
        task: dict[str, Any] = {}
        while time.time() < end:
            task = self.request("tasks/get", {"taskId": task_id})
            if task.get("status") in statuses:
                return task
            time.sleep(0.3)
        raise AssertionError(f"task {task_id} did not reach {statuses}: {task}")


def parse_sse(text: str) -> list[dict[str, Any]]:
    """JSON payloads of the `data:` lines of an SSE body, in order."""
    out: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        data = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out
