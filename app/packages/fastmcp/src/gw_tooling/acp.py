"""Internal ACP client shared by the vendor adapters. The adapters supply the ACP SDK."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any, Protocol

from gw_tooling.runtime_api import (
    CONFIRM_TIMEOUT_S, INTERRUPT_LIMIT_S, AdapterError, EventQueue, JobSpec, RunResult, RuntimeAuthError,
    RuntimeConfig, RuntimeEvent, RuntimeFailed, RuntimeUnavailable, UnsupportedOperation, child_env, kill_group,
    permission_allowed, permission_request, unsupported_advice, with_questions,
)

CHANGE_KINDS = {"edit": "modify", "delete": "delete", "move": "rename"}
AUTH_CODE = -32000


# ---- command building ---------------------------------------------------------------------------------


def acp_argv(cli: str) -> list[str]:
    return [cli, "acp"]


def mcp_entries(spec: JobSpec) -> list[Any]:
    from acp.schema import HttpHeader, HttpMcpServer

    if spec.mcp is None:
        return []
    token = spec.env.get(spec.mcp.token_env)
    if not token:
        return []
    return [HttpMcpServer(name=spec.mcp.name, url=spec.mcp.url, type="http",
                          headers=[HttpHeader(name="Authorization", value=f"Bearer {token}")])]


def first_prompt(spec: JobSpec) -> str:
    """ACP has no system prompt slot that every agent honours, so the instructions prefix the first prompt."""
    if spec.vendor_session_id or not spec.instructions:
        return spec.text
    return f"{spec.instructions}\n\n---\n\n{spec.text}"


# ---- event parsing ------------------------------------------------------------------------------------


class ToolTracker:
    """Merge `ToolCallStart` and `ToolCallProgress` updates into contract events when a call ends."""

    def __init__(self) -> None:
        self.calls: dict[str, dict[str, Any]] = {}

    def event(self, update: object) -> list[RuntimeEvent]:
        from acp.schema import AgentMessageChunk, TextContentBlock, ToolCallProgress, ToolCallStart

        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock):
            return [{"kind": "agent_message", "text": update.content.text}]
        if not isinstance(update, (ToolCallStart, ToolCallProgress)):
            return []
        call = self.calls.setdefault(update.tool_call_id, {})
        call.update(update.model_dump(exclude_none=True))
        if call.get("status") not in ("completed", "failed"):
            return []
        self.calls.pop(update.tool_call_id, None)
        kind = call.get("kind")
        if kind == "execute":
            raw_input, output = call.get("raw_input"), call.get("raw_output")
            command = raw_input.get("command") if isinstance(raw_input, dict) else None
            code = output.get("exitCode", output.get("exit_code")) if isinstance(output, dict) else None
            if not isinstance(code, int):  # declined or cancelled: nothing ran
                return []
            return [{"kind": "command", "command": str(command or call.get("title") or ""), "exit_code": code}]
        if kind in CHANGE_KINDS and call["status"] == "completed":
            paths = {str(loc["path"]) for loc in call.get("locations") or [] if isinstance(loc, dict)}
            paths.update(str(b["path"]) for b in call.get("content") or []
                         if isinstance(b, dict) and b.get("type") == "diff")
            return [{"kind": "file_change", "path": p, "change": CHANGE_KINDS[kind]}  # type: ignore[typeddict-item]
                    for p in sorted(paths)]
        return [{"kind": "tool_call", "tool": str(call.get("name") or call.get("title") or kind or "tool")}]


def permission_args(tool_call: Any) -> dict[str, str]:
    kind = getattr(tool_call, "kind", None)
    raw_input = getattr(tool_call, "raw_input", None)
    if kind == "execute":
        command = raw_input.get("command") if isinstance(raw_input, dict) else None
        return {"command": str(command or getattr(tool_call, "title", "") or "")}
    locations = getattr(tool_call, "locations", None) or []
    path = next((str(loc.path) for loc in locations if getattr(loc, "path", None)), "")
    tool = str(getattr(tool_call, "title", None) or kind or "tool")
    if kind in CHANGE_KINDS and path:
        return {"path": path, "tool": tool}
    return {"tool": tool}


def cancelled_outcome() -> Any:
    """The ACP `cancelled` outcome the client owes every pending request once it sends `session/cancel`."""
    from acp import RequestPermissionResponse
    from acp.schema import DeniedOutcome

    return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))


ALLOW_KINDS = ("allow_once", "allow_always")   # preference order under approvals = "auto" (decision 14)


def allow_option(options: list[Any]) -> str | None:
    """The `optionId` of the first `allow_once` option, else of the first `allow_always` option, else None."""
    for kind in ALLOW_KINDS:
        for option in options or []:
            if getattr(option, "kind", None) == kind and getattr(option, "option_id", None):
                return str(option.option_id)
    return None


def allowed_outcome(option_id: str) -> Any:
    """The ACP `selected` outcome for one offered option (approvals = "auto", decisions 12 and 14)."""
    from acp import RequestPermissionResponse
    from acp.schema import AllowedOutcome

    return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected", option_id=option_id))


def classify(exc: Exception) -> AdapterError:
    message = str(exc)
    if getattr(exc, "code", None) == AUTH_CODE or "authentication required" in message.lower():
        return RuntimeAuthError(message)
    return RuntimeFailed(message)


# ---- run ----------------------------------------------------------------------------------------------


class AcpRuntime(Protocol):
    name: str
    config: RuntimeConfig


class AcpRun:
    def __init__(self, runtime: AcpRuntime, spec: JobSpec) -> None:
        self.runtime = runtime
        self.spec = spec
        self.vendor_session_id = spec.vendor_session_id or ""
        self.pgid = 0
        self.proc: asyncio.subprocess.Process | None = None
        self.tools = ToolTracker()
        self.chunks: list[str] = []
        self.questions: list[str] = []
        self.cancelled = False
        self.declined = False
        self.conn: Any = None
        self.queue = EventQueue()
        self.prompt_task: asyncio.Task[Any] | None = None
        self.done: asyncio.Future[RunResult] = asyncio.get_running_loop().create_future()
        self.done.add_done_callback(lambda f: f.cancelled() or f.exception())

    def events(self) -> AsyncIterator[RuntimeEvent]:
        return self.queue

    # ACP client callbacks
    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        if session_id != self.vendor_session_id:
            return
        events = self.tools.event(update)
        if not events:
            self.queue.put({"kind": "activity"})
        for event in events:
            self.queue.put(event)
            if event["kind"] == "agent_message":
                self.chunks.append(event.get("text", ""))

    async def request_permission(self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any) -> Any:
        if self.cancelled or session_id != self.vendor_session_id:
            return cancelled_outcome()
        args = permission_args(tool_call)
        approvals = self.runtime.config.approvals
        allowed = self.allow_option(options) if approvals == "auto" else None
        if allowed is not None:
            self.queue.put(permission_allowed(command=args.get("command"), path=args.get("path") or None,
                                              tool=args.get("tool")))
            return allowed_outcome(allowed)
        event, question = permission_request(self.runtime.name, command=args.get("command"),
                                             path=args.get("path") or None, tool=args.get("tool"),
                                             approvals=approvals)
        self.queue.put(event)
        self.questions.append(question)
        return self.decline(options)

    allow_option = staticmethod(allow_option)

    def decline(self, options: list[Any]) -> Any:
        if not self.declined:
            self.declined = True
            if self.conn is not None:
                asyncio.get_running_loop().create_task(self._cancel_after_decline())
        return cancelled_outcome()

    async def _cancel_after_decline(self) -> None:
        try:
            await self.conn.cancel(session_id=self.vendor_session_id)
        except Exception:  # noqa: BLE001 - the turn may already be over
            pass

    def __getattr__(self, name: str) -> Any:
        # Optional client methods (terminals, files, elicitation) are not offered to the agent.
        from acp import RequestError

        if name.startswith("_") or name == "on_connect":
            raise AttributeError(name)

        async def unsupported(*args: Any, **kwargs: Any) -> Any:
            raise RequestError(-32601, f"{name} is not supported by this client")
        return unsupported

    def environment(self) -> dict[str, str]:
        return child_env(self.spec)

    def handshake(self, response: Any) -> None:
        pass

    async def connect(self) -> None:
        from acp import connect_to_agent

        argv = acp_argv(self.runtime.config.cli)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, cwd=self.spec.cwd, env=self.environment(),
                start_new_session=True, limit=16 * 1024 * 1024)
        except OSError as exc:
            raise RuntimeUnavailable(f"cannot start {argv[0]}: {exc}") from exc
        self.pgid = self.proc.pid
        self.conn = connect_to_agent(self, self.proc.stdin, self.proc.stdout)
        response = await asyncio.wait_for(self.conn.initialize(protocol_version=1), 30)
        self.handshake(response)

    async def configure(self, session: Any) -> None:
        raise NotImplementedError

    async def set_option(self, key: str, value: str) -> Any:
        return await self.conn.set_config_option(config_id=key, session_id=self.vendor_session_id, value=value)

    async def open(self) -> None:
        from acp.schema import TextContentBlock

        try:
            await self.connect()
            servers = mcp_entries(self.spec)
            cwd = os.path.abspath(self.spec.cwd)
            if self.spec.vendor_session_id:
                session = await self.conn.resume_session(session_id=self.spec.vendor_session_id, cwd=cwd,
                                                         mcp_servers=servers)
            else:
                session = await self.conn.new_session(cwd=cwd, mcp_servers=servers)
                self.vendor_session_id = session.session_id
            await self.configure(session)
        except (AdapterError, asyncio.CancelledError):
            await self._kill()
            raise
        except Exception as exc:
            await self._kill()
            error = classify(exc)
            if isinstance(error, RuntimeFailed):
                raise RuntimeUnavailable(str(exc) or f"{self.runtime.name} acp did not accept the session") from exc
            raise error from exc
        self.prompt_task = asyncio.get_running_loop().create_task(self.conn.prompt(
            session_id=self.vendor_session_id, prompt=[TextContentBlock(type="text", text=first_prompt(self.spec))]))
        self.prompt_task.add_done_callback(lambda _t: asyncio.ensure_future(self._finish_prompt()))

    def turn_usage(self, response: Any) -> dict[str, int | float]:
        return {}

    async def _finish_prompt(self) -> None:
        assert self.prompt_task is not None
        answer = with_questions("".join(self.chunks), self.questions)
        try:
            response = self.prompt_task.result()
            reason = getattr(response, "stop_reason", None)
            usage = self.turn_usage(response)
            if usage:
                self.queue.put({"kind": "usage", "usage": usage})
            if self.questions and not self.cancelled and reason in ("cancelled", "end_turn"):
                self._set(RunResult("completed", answer, self.vendor_session_id, usage))
            elif reason == "cancelled" or self.cancelled:
                self._set(RunResult("interrupted", answer, self.vendor_session_id))
            elif reason == "end_turn":
                self._set(RunResult("completed", answer, self.vendor_session_id, usage))
            else:
                self._set(RuntimeFailed(answer or str(reason)))
        except asyncio.CancelledError:
            self._set(RunResult("interrupted", answer, self.vendor_session_id))
        except Exception as exc:  # noqa: BLE001
            self._set(RunResult("interrupted", answer, self.vendor_session_id) if self.cancelled else classify(exc))
        await self.close()

    def _set(self, outcome: RunResult | AdapterError) -> None:
        if not self.done.done():
            if isinstance(outcome, RunResult):
                self.done.set_result(outcome)
            else:
                self.done.set_exception(outcome)
        self.queue.close()

    async def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None and self.proc.stdin is not None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                await self._kill()

    async def _kill(self) -> None:
        if self.pgid:
            await kill_group(self.pgid, self.proc)

    async def steer(self, text: str) -> None:
        raise UnsupportedOperation(unsupported_advice(self.runtime.name, "steer"))

    async def interrupt(self) -> None:
        async def run() -> None:
            self.cancelled = True
            if not self.done.done() and self.conn is not None:
                try:
                    await self.conn.cancel(session_id=self.vendor_session_id)
                    await asyncio.wait_for(asyncio.shield(self.done), CONFIRM_TIMEOUT_S)
                except Exception:  # noqa: BLE001
                    pass
            await self._kill()
            if self.prompt_task is not None and not self.prompt_task.done():
                self.prompt_task.cancel()
            self._set(RunResult("interrupted", "".join(self.chunks), self.vendor_session_id))

        try:
            await asyncio.wait_for(run(), INTERRUPT_LIMIT_S)
        except TimeoutError:
            self._set(RunResult("interrupted", "", self.vendor_session_id))

    async def result(self) -> RunResult:
        return await asyncio.shield(self.done)
