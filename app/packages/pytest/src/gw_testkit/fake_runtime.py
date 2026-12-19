"""`FakeRuntime` and `FakeBareRuntime`: contract 0607 adapters of the fake runtimes.

They launch the real program `fake-agent` as a native subprocess in the job's `cwd`, in its own process
group, exactly as a vendor adapter launches its CLI, so every contract case of position 0607 runs without
a vendor login. `fake` has every capability (narrow it with `GW_FAKE_CAPABILITIES`); `fake-bare` has none.

Probe input, read in the gateway process: `GW_FAKE_LOGGED_IN` (default `1`); a runtime-specific variable
such as `GW_FAKE_LOGGED_IN_FAKE_BARE` overrides it. `GW_FAKE_ASK_FIRST` and `GW_FAKE_SLEEP_FIRST` (with the same
per-runtime override) are read here too and sent in the turn message, since `fake-agent` sees no `GW_*`
variable.

Permission requests: `fake-agent` runs `write` and `run` on its own, as a vendor CLI does when the user's own
configuration allows them, and sends a permission request only for `request-run` and `request-write`. The
adapter honours `RuntimeConfig.approvals` as the vendor adapters do:

- `cli` (stack decision 11): answer `cancel`, record a `permission` event with `decision: deny`, and add a
  lead question, so the job ends `needs_input`.
- `auto` (stack decisions 12 and 14): answer `allow`, record a `permission` event with `decision: allow`, and
  the action proceeds; the fake sets no folder limit and declines no request, as the gateway sets no limit on
  workers under `auto`.

Background tasks (stack decision 15): with the `background` capability the adapter tracks the agent's
`task_started` and `task_notification` messages as the Claude adapter tracks Claude Code's task messages. A
`result` that arrives while a task runs is held, the agent's input stays open, and the turn ends with the
continuation `result` once every task has ended. `interrupt()` sends `stop_task` for each running task and
waits up to `BACKGROUND_STOP_S` for its notification before the process-group kill. Without the capability
(`fake-bare`, or `GW_FAKE_CAPABILITIES` without it) the first `result` ends the turn and closes the input, so a
background task is left running, as work was lost before 0.5.0.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

from gw_tooling.runtime_api import (
    BACKGROUND_STOP_S,
    CAPABILITIES,
    CONFIRM_TIMEOUT_S,
    INTERRUPT_LIMIT_S,
    AdapterError,
    Capability,
    EventQueue,
    JobSpec,
    InvalidOption,
    JsonLinesProcess,
    McpPlan,
    ModelSpec,
    RunResult,
    RuntimeAuthError,
    RuntimeConfig,
    RuntimeEvent,
    RuntimeFailed,
    RuntimeStatus,
    RuntimeUnavailable,
    UnsupportedOperation,
    UpdatePlan,
    background_event,
    check_cli,
    child_env,
    permission_allowed,
    permission_request,
    require,
    run_status_command,
    unsupported_advice,
    with_questions,
)

ALL_CAPABILITIES: frozenset[Capability] = frozenset(CAPABILITIES)
MODELS: dict[str, ModelSpec] = {
    "fake-small": {"efforts": ["low", "high"], "default": True, "default_effort": "low"},
    "fake-large": {"efforts": [], "default": False, "default_effort": None},
}


def _retrieve(future: asyncio.Future[Any]) -> None:
    if not future.cancelled():
        future.exception()


class FakeRun:
    """One turn of `fake-agent`: the `RunHandle` of contract 0607."""

    def __init__(self, runtime: FakeRuntime, proc: JsonLinesProcess, spec: JobSpec) -> None:
        self.runtime = runtime
        self.proc = proc
        self.spec = spec
        self.pgid = proc.pgid
        self.vendor_session_id = ""
        self.queue = EventQueue()
        loop = asyncio.get_running_loop()
        self.started: asyncio.Future[str] = loop.create_future()
        self.done: asyncio.Future[RunResult] = loop.create_future()
        self.started.add_done_callback(_retrieve)
        self.done.add_done_callback(_retrieve)
        self.interrupting = False
        self.questions: list[str] = []
        self.background: set[str] = set()          # running background task ids
        self.held: RunResult | None = None         # a result that arrived while background tasks ran
        self.changed = asyncio.Event()             # set on every background change
        self.reader = loop.create_task(self._read())

    def events(self) -> AsyncIterator[RuntimeEvent]:
        return self.queue

    def _finish(self, result: RunResult) -> None:
        if not self.done.done():
            self.done.set_result(result)
        self.queue.close()

    def _fail(self, error: AdapterError) -> None:
        if not self.started.done():
            self.started.set_exception(error)
        if not self.done.done():
            self.done.set_exception(error)
        self.queue.close()

    async def _read(self) -> None:
        while True:
            message = await self.proc.receive()
            if message is None:
                if self.interrupting:
                    self._finish(RunResult("interrupted", "", self.vendor_session_id))
                elif not self.started.done():
                    self._fail(RuntimeUnavailable(self.proc.stderr_tail.strip()
                                                  or "fake-agent exited before accepting the turn"))
                else:
                    self._fail(RuntimeFailed(self.proc.stderr_tail.strip() or "fake-agent stopped before a result"))
                return
            kind = message.get("type")
            if kind == "started":
                self.vendor_session_id = str(message.get("vendor_session_id"))
                if not self.started.done():
                    self.started.set_result(self.vendor_session_id)
            elif kind == "activity":
                self.queue.put({"kind": "activity"})
            elif kind == "event":
                payload = message.get("event")
                if isinstance(payload, dict):
                    self.queue.put(payload)  # type: ignore[arg-type]
            elif kind == "permission_request":
                await self._answer(message)
            elif kind == "task_started" and "background" in self.runtime.capabilities:
                task_id = str(message.get("task_id"))
                self.background.add(task_id)
                self.queue.put(background_event(task_id, "running", str(message.get("description") or "")))
                self.changed.set()
            elif kind == "task_notification" and "background" in self.runtime.capabilities:
                task_id = str(message.get("task_id"))
                self.background.discard(task_id)
                self.queue.put(background_event(task_id, str(message.get("status") or "completed")))
                self.changed.set()
                if not self.background and self.held is not None and (
                        self.interrupting or self.held.status == "interrupted"):
                    self._finish(RunResult("interrupted", self.held.answer, self.vendor_session_id, self.held.usage))
                    await self.proc.close_input()
            elif kind == "result":
                status = "interrupted" if message.get("status") == "interrupted" else "completed"
                usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
                answer = with_questions(str(message.get("answer", "")), self.questions)
                result = RunResult(status, answer, self.vendor_session_id, dict(usage))  # type: ignore[arg-type, call-overload]
                if self.background:   # decision 15: the worker's background work goes on; hold the turn open
                    self.held = result
                    continue
                self._finish(result)
                await self.proc.close_input()
            elif kind == "error":
                code = str(message.get("code"))
                error: AdapterError = RuntimeAuthError(str(message.get("message"))) if code == "runtime_auth" \
                    else RuntimeFailed(str(message.get("message")))
                self._fail(error)
                await self.proc.close_input()

    async def _answer(self, message: dict[str, Any]) -> None:
        """The fake CLI asked for approval: allow it under `auto` (decision 12), else cancel and ask (decision 11)."""
        command = str(message["command"]) if message.get("command") else None
        path = str(message["path"]) if message.get("path") else None
        tool = str(message.get("tool") or "Write")
        if self.runtime.config.approvals == "auto":
            self.queue.put(permission_allowed(command=command, path=path, tool=tool))
            await self.proc.send({"type": "permission_response", "id": message.get("id"), "decision": "allow"})
            return
        event, question = permission_request(self.runtime.name, command=command, path=path, tool=tool)
        self.queue.put(event)
        self.questions.append(question)
        await self.proc.send({"type": "permission_response", "id": message.get("id"), "decision": "cancel"})

    async def steer(self, text: str) -> None:
        require(self.runtime, "steer")
        if self.done.done():
            raise RuntimeFailed("no running turn")
        await self.proc.send({"type": "steer", "text": text})

    async def interrupt(self) -> None:
        """Protocol stop when the runtime has `interrupt`, then the process-group kill (contract 0607)."""
        async def run() -> None:
            self.interrupting = True
            if "interrupt" in self.runtime.capabilities and not self.done.done():
                try:
                    await self.proc.send({"type": "interrupt"})
                    await self._stop_background()
                    await asyncio.wait_for(asyncio.shield(self.done), CONFIRM_TIMEOUT_S)
                except (TimeoutError, AdapterError):
                    pass
            await self.proc.kill()
            self._finish(RunResult("interrupted", "", self.vendor_session_id))

        try:
            await asyncio.wait_for(run(), INTERRUPT_LIMIT_S)
        except TimeoutError:
            self._finish(RunResult("interrupted", "", self.vendor_session_id))

    async def _stop_background(self) -> None:
        """Send `stop_task` for every running background task and wait for their notifications."""
        if not self.background:
            return
        for task_id in sorted(self.background):
            await self.proc.send({"type": "stop_task", "task_id": task_id})
        deadline = asyncio.get_running_loop().time() + BACKGROUND_STOP_S
        while self.background:
            self.changed.clear()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                return

    async def result(self) -> RunResult:
        return await asyncio.shield(self.done)


class FakeRuntime:
    name = "fake"
    default_capabilities: frozenset[Capability] = ALL_CAPABILITIES
    connectors_enforced = True   # records its connectors setting in FAKE_AGENT_CONNECTORS; `fake-bare` does not

    def __init__(self, config: RuntimeConfig, name: str | None = None) -> None:
        self.config = config
        if name:
            self.name = name
        self.capabilities: frozenset[Capability] = self._capabilities()
        self.runs: set[FakeRun] = set()

    def _env(self, key: str, default: str) -> str:
        specific = f"{key}_{self.name.upper().replace('-', '_')}"
        return os.environ.get(specific, os.environ.get(key, default))

    def _capabilities(self) -> frozenset[Capability]:
        if self.default_capabilities != ALL_CAPABILITIES:
            return self.default_capabilities
        value = os.environ.get("GW_FAKE_CAPABILITIES")
        if value is None:
            return ALL_CAPABILITIES
        parts = {p.strip() for p in value.split(",") if p.strip()}
        return frozenset(c for c in ALL_CAPABILITIES if c in parts)

    async def probe(self) -> RuntimeStatus:
        missing = check_cli(self.config.cli)
        if missing:
            return RuntimeStatus(self.config.cli, None, False, None, missing)
        code, output = await run_status_command([self.config.cli, "--version"])
        version = output.strip().split()[-1] if code == 0 and output.strip() else None
        logged_in = self._env("GW_FAKE_LOGGED_IN", "1") != "0"
        detail = "ok" if logged_in else "not logged in"
        return RuntimeStatus(self.config.cli, version, logged_in, "fake", detail)

    async def usage(self) -> None:
        return None

    async def models(self) -> dict[str, ModelSpec]:
        return {name: {"efforts": list(spec["efforts"]), "default": spec["default"],
                       "default_effort": spec["default_effort"]} for name, spec in MODELS.items()}

    async def start(self, spec: JobSpec) -> FakeRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        if self._env("GW_FAKE_LOGGED_IN", "1") == "0":
            raise RuntimeAuthError(f"{self.name}: not logged in")
        env = child_env(spec)
        env["FAKE_AGENT_CONNECTORS"] = "on" if self.config.connectors else "off"
        proc = await JsonLinesProcess.spawn([self.config.cli], cwd=spec.cwd, env=env)
        run = FakeRun(self, proc, spec)
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        try:
            turn: dict[str, Any] = {"type": "turn", "job": spec.job_id, "session": spec.session_id,
                                    "text": spec.text, "resume": spec.vendor_session_id, "model": spec.model,
                                    "effort": spec.effort, "capabilities": sorted(self.capabilities)}
            # GW_FAKE_ASK_FIRST and GW_FAKE_SLEEP_FIRST (contract 0607 version 5, smoke run cases) are read here,
            # because the child environment drops every GW_* variable of the gateway.
            if self._env("GW_FAKE_ASK_FIRST", ""):
                turn["ask_first"] = self._env("GW_FAKE_ASK_FIRST", "")
            if self._env("GW_FAKE_SLEEP_FIRST", ""):
                turn["sleep_first"] = float(self._env("GW_FAKE_SLEEP_FIRST", "0"))
            await proc.send(turn)
            await asyncio.wait_for(asyncio.shield(run.started), 15)
        except (TimeoutError, AdapterError) as exc:
            await proc.kill(grace=1.0)
            if isinstance(exc, AdapterError):
                raise
            raise RuntimeUnavailable("fake-agent did not accept the turn") from exc
        return run

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def delete(self, vendor_session_id: str) -> None:
        require(self, "delete")
        proc = await asyncio.create_subprocess_exec(self.config.cli, "--delete", vendor_session_id,
                                                    env=child_env(None))
        await proc.wait()

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        """`fake-agent update` (contract 0607 version 7): the fake has one install method, `native`."""
        if method not in (None, "native"):
            raise InvalidOption(f"{self.name} has no install method {method}; the only method is native")
        return UpdatePlan("native", (self.config.cli, "update"), f"run {self.config.cli} update")

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        """The fake passes only the job's own entry to `fake-agent` and loads no user configuration."""
        own = (spec.mcp.name,) if spec.mcp is not None and spec.env.get(spec.mcp.token_env) else ()
        return McpPlan(own, True, "fake-agent reads no MCP configuration of its own")

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)


class FakeBareRuntime(FakeRuntime):
    name = "fake-bare"
    default_capabilities: frozenset[Capability] = frozenset()
    connectors_enforced = False   # stands in for a runtime that cannot limit its connectors (Antigravity)


__all__ = ["ALL_CAPABILITIES", "MODELS", "FakeBareRuntime", "FakeRun", "FakeRuntime", "UnsupportedOperation",
           "unsupported_advice"]
