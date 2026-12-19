"""The `AgentRuntime` interface of contract 0607 and the helpers every adapter shares.

Contract: stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md

The job core (position 0602) owns this interface, so it lives in the 0602 module; adapter modules import
it and the job core is their only caller. Nothing here touches the database.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, TypedDict, runtime_checkable

# "background" (stack decision 15, 2026-12-14): the adapter tracks the worker's background tasks, keeps the turn
# open until they end and the worker's final answer arrives, and stops them on interrupt (contract 0607).
Capability = Literal["steer", "interrupt", "archive", "delete", "resume", "delegate", "background"]
CAPABILITIES: tuple[Capability, ...] = ("steer", "interrupt", "archive", "delete", "resume", "delegate", "background")
BACKGROUND_STOP_S = 10.0     # interrupt(): wait this long for stopped background tasks to report their end
Approvals = Literal["cli", "auto"]
APPROVAL_MODES: tuple[Approvals, ...] = ("cli", "auto")
QUESTION_HEADING = "Questions for the lead"
CONFIRM_TIMEOUT_S = 10.0     # wait for the runtime's own stop before killing the group
TERM_GRACE_S = 10.0          # SIGTERM, then SIGKILL after this many seconds
INTERRUPT_LIMIT_S = 25.0     # interrupt() returns within this time
PROBE_TIMEOUT_S = 15.0
CLIENT_KEY_VARS = ("MCP_AGENT_GATEWAY_API_KEY",)   # the variable `gw-admin connect codex` uses by default
# Contract 0607 version 6, Process launch: the worker's own gateway entry, named so it never collides with an
# entry the user added to a client; and the client entry names a user may hold (the default, and a plain `gateway`).
TEAM_ENTRY = "mcp-agent-gateway-team"
USER_GATEWAY_ENTRIES = ("mcp-agent-gateway", "gateway")


class ModelSpec(TypedDict):
    efforts: list[str]
    default: bool
    default_effort: str | None


class RuntimeEvent(TypedDict, total=False):
    kind: str
    text: str
    command: str
    exit_code: int
    path: str
    change: Literal["add", "modify", "delete", "rename"]
    tool: str
    decision: Literal["allow", "deny"]
    usage: dict[str, int | float]
    data: dict[str, object]


@dataclass(frozen=True)
class RuntimeStatus:
    cli_path: str
    version: str | None
    logged_in: bool | None
    auth_method: str | None
    detail: str


@dataclass(frozen=True)
class McpServerEntry:
    name: str
    url: str
    token_env: str


@dataclass(frozen=True)
class JobSpec:
    job_id: str
    session_id: str
    vendor_session_id: str | None
    cwd: str
    text: str
    instructions: str
    model: str
    effort: str | None
    mcp: McpServerEntry | None
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class UpdatePlan:
    """How `gw-admin runtimes update` updates one runtime CLI (contract 0607 version 7, Update plan).

    `method` names the install method the adapter detected or was given (`native`, `npm`, `homebrew`,
    `installer`, or `unknown`). `argv` is the vendor's own update command, or None when the adapter cannot
    tell how the CLI was installed; `advice` then lists the vendor commands for the user to run.
    """

    method: str
    argv: tuple[str, ...] | None
    advice: str


@dataclass(frozen=True)
class McpPlan:
    """The gateway MCP entries a worker would get for one `JobSpec`, read from the launch plan without a process.

    `gateway_entries` holds the gateway entry names the worker receives: `(TEAM_ENTRY,)` for a spec with `mcp`,
    else `()`. `user_entries_off` is True when every gateway entry of the user's own CLI configuration stays
    off, False when one would reach the worker, and None when the vendor does not document what the CLI loads
    (contract 0607 version 7, Contract check).
    """

    gateway_entries: tuple[str, ...]
    user_entries_off: bool | None
    detail: str = ""


@dataclass
class RunResult:
    status: Literal["completed", "interrupted"]
    answer: str
    vendor_session_id: str
    usage: dict[str, int | float] = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeConfig:
    """What the job core gives an adapter at construction, from `[runtimes.<name>]`.

    Sandbox and network settings are not here: each runtime CLI reads them from its own configuration (stack
    decision 11, 2026-12-13). `approvals` (stack decision 12, 2026-12-14) picks how the adapter launches the
    CLI and answers its permission requests:

    - `cli`: the CLI's own configuration decides; a permission request is declined and the job ends
      `needs_input`.
    - `auto` (default, stack decision 13): the adapter launches the CLI in its own unattended mode (contract
      0607, Permission requests) and allows every permission request, so workers start in `cwd` and write and
      run commands wherever the task needs; the gateway sets no limit on the worker (stack decision 14), and
      only the user's own CLI deny rules can stop an action.

    `connectors` is False by default: the worker gets no MCP server or connector of the runtime
    account beside the gateway's own team entry, as far as the runtime lets the adapter limit them (the
    adapter attribute `connectors_enforced` says whether it does). True leaves the CLI as the owner set it up.
    """

    cli: str
    approvals: Approvals = "auto"
    connectors: bool = False
    default_model: str | None = None


class RunHandle(Protocol):
    vendor_session_id: str
    pgid: int

    def events(self) -> AsyncIterator[RuntimeEvent]: ...

    async def steer(self, text: str) -> None: ...

    async def interrupt(self) -> None: ...

    async def result(self) -> RunResult: ...


@runtime_checkable
class AgentRuntime(Protocol):
    name: str
    connectors_enforced: bool   # True when `RuntimeConfig.connectors = False` really cuts the runtime's connectors
    capabilities: frozenset[Capability]

    async def probe(self) -> RuntimeStatus: ...

    async def models(self) -> dict[str, ModelSpec]: ...

    async def usage(self) -> dict[str, object] | None:
        """Native plan windows and optional credits, or None for an unmetered runtime."""
        return None

    async def start(self, spec: JobSpec) -> RunHandle: ...

    async def archive(self, vendor_session_id: str) -> None: ...

    async def unarchive(self, vendor_session_id: str) -> None: ...

    async def delete(self, vendor_session_id: str) -> None: ...

    async def close(self) -> None: ...

    def update_plan(self, method: str | None = None) -> UpdatePlan: ...

    def mcp_plan(self, spec: JobSpec) -> McpPlan: ...


# ---- error model ------------------------------------------------------------------------------


class AdapterError(Exception):
    code = "runtime_failed"


class RuntimeUnavailable(AdapterError):
    code = "runtime_unavailable"


class RuntimeAuthError(AdapterError):
    code = "runtime_auth"


class RuntimeFailed(AdapterError):
    code = "runtime_failed"


class UnsupportedOperation(AdapterError):
    code = "unsupported"


class InvalidOption(AdapterError):
    code = "invalid_argument"


ADVICE = {
    "steer": "Send the text with assign; it queues behind the running turn.",
    "interrupt": "The gateway stops the turn by killing its process group.",
    "archive": "The gateway record was hidden; the vendor session stays as it was.",
    "unarchive": "The gateway record was restored; the vendor session stays as it was.",
    "delete": "The gateway record was removed; the vendor session remains.",
}


def unsupported_advice(runtime: str, operation: str) -> str:
    return f"{runtime} does not support {operation}. {ADVICE.get(operation, '')}".strip()


def require(runtime: AgentRuntime, capability: Capability) -> None:
    if capability not in runtime.capabilities:
        raise UnsupportedOperation(unsupported_advice(runtime.name, capability))


def background_event(task_id: str, status: str, description: str = "") -> RuntimeEvent:
    """The `background` event of contract 0607: a background task of the worker started or ended.

    `status` is `running` when the task starts, else the runtime's terminal status (`completed`, `failed`,
    `stopped`, `killed`).
    """
    event: RuntimeEvent = {"kind": "background", "data": {"task": task_id, "status": status}}
    if description:
        event["text"] = description
    return event


# ---- permission requests ------------------------------------------------------------------------


def permission_event(decision: Literal["allow", "deny"], *, command: str | None = None, path: str | None = None,
                     tool: str | None = None) -> RuntimeEvent:
    """The `permission` event for one permission request a runtime CLI sent at run time."""
    event: RuntimeEvent = {"kind": "permission", "decision": decision}
    if command:
        event["command"] = command
    else:
        event["tool"] = tool or "tool"
        if path:
            event["path"] = path
    return event


def permission_allowed(*, command: str | None = None, path: str | None = None,
                       tool: str | None = None) -> RuntimeEvent:
    """The `permission` event with `decision: allow` that an adapter records under `approvals = "auto"`.

    Stack decisions 12 and 14: the adapter answers the request with the CLI's own allow answer (Claude
    `PermissionResultAllow()`, Codex `{"decision": "accept"}` or the requested permissions, ACP `allow_once`,
    else `allow_always`), and the action goes on; the gateway sets no limit on the worker under `auto`.
    """
    return permission_event("allow", command=command, path=path, tool=tool)


def permission_request(runtime: str, *, command: str | None = None, path: str | None = None,
                       tool: str | None = None, approvals: Approvals = "cli") -> tuple[RuntimeEvent, str]:
    """The `permission` event and the lead question for a permission request the gateway declines.

    Under `approvals = "cli"` (stack decision 11), and under `auto` only for an ACP request that offers no
    allow-kind option (decision 14), the adapter declines or cancels the request, records this event with
    `decision: deny`, and appends the question, so the job ends `needs_input`.
    """
    event = permission_event("deny", command=command, path=path, tool=tool)
    if command:
        target = f"run `{command}`"
    else:
        target = f"change {path}" if path else f"use the tool {tool or 'tool'}"
    if approvals == "auto":
        reason = (f"The {runtime} CLI asked for approval beyond its unattended mode (approvals = \"auto\"), "
                  f"which the gateway does not grant; allow it in the {runtime} CLI configuration")
    else:
        reason = (f"The {runtime} CLI asked for approval, which the gateway does not grant; allow it in the "
                  f"{runtime} CLI configuration or set approvals = \"auto\" for {runtime} in the gateway "
                  f"configuration")
    question = (f"May I {target}? {reason}, or answer with another instruction "
                f"(an answer that only says yes cannot grant it).")
    return event, question


def with_questions(answer: str, questions: Sequence[str]) -> str:
    """Append the questions under the `Questions for the lead` heading; unchanged when there are none."""
    if not questions:
        return answer
    return f"{answer}\n\n## {QUESTION_HEADING}\n\n" + "\n".join(f"- {q}" for q in questions)


# ---- questions --------------------------------------------------------------------------------


def parse_questions(text: str) -> list[str] | None:
    """Return the list under a `Questions for the lead` heading, or None (worker-hub rule)."""
    lines = iter(text.splitlines())
    fence: str | None = None
    for line in lines:
        line = line.strip()
        marker = re.match(r"`{3,}|~{3,}", line)
        if marker:
            if fence is None:
                fence = marker[0]
            elif set(line) == {fence[0]} and len(line) >= len(fence):
                fence = None
            continue
        title = re.sub(r"^#{1,6}\s+|\s+#+$", "", line).strip("*_: ")
        if not fence and title.casefold() == QUESTION_HEADING.casefold():
            break
    else:
        return None
    questions: list[str] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        match = re.fullmatch(r"(?:[-+*]|\d+[.)])\s+(.+)", line)
        if not match:
            break
        questions.append(match[1].strip())
    return questions


# ---- process launch -----------------------------------------------------------------------------


def child_env(spec: JobSpec | None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Service environment minus every `GW_*` variable and the client key variable, plus the job's own entries.

    `MCP_AGENT_GATEWAY_API_KEY` is the variable `gw-admin connect codex` writes for the user's own Codex entry;
    a worker must never hold a client key
    (contract 0607 version 6, Process launch).
    """
    source = dict(os.environ if base is None else base)
    env = {k: v for k, v in source.items() if not k.startswith("GW_") and k not in CLIENT_KEY_VARS}
    env["GW_INSIDE"] = "1"
    env["WORKER_HUB_INSIDE"] = "1"
    if spec is not None:
        if spec.mcp is not None:
            env["GW_MCP_URL"] = spec.mcp.url
            token = spec.env.get(spec.mcp.token_env)
            if token:
                env[spec.mcp.token_env] = token
        for key, value in spec.env.items():
            if spec.mcp is None and key in ("GW_CAP_TOKEN", "GW_MCP_URL"):
                continue
            env[key] = value
    return env


def group_alive(pgid: int | None) -> bool:
    if not pgid or pgid <= 1:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def wait_group_gone(pgid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not group_alive(pgid):
            return True
        await asyncio.sleep(0.1)
    return not group_alive(pgid)


async def kill_group(pgid: int, proc: asyncio.subprocess.Process | None = None,
                     grace: float = TERM_GRACE_S) -> None:
    """SIGTERM the group, wait `grace` seconds, SIGKILL it, and reap the leader (contract 0607)."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    if not await wait_group_gone(pgid, grace):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await wait_group_gone(pgid, 5.0)
    if proc is not None and proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), 5.0)
        except TimeoutError:
            pass


def resolved_cli(cli: str) -> str:
    """The CLI path with every symlink resolved, as `update_plan()` reads it to detect the install method."""
    return os.path.realpath(cli)


def check_cli(cli: str) -> str | None:
    """None when `cli` is an absolute, executable file; else the `detail` text for `probe()`."""
    if not os.path.isabs(cli) or not os.path.isfile(cli) or not os.access(cli, os.X_OK):
        return f"CLI not found at {cli}"
    return None


async def run_status_command(argv: Sequence[str], cwd: str | None = None,
                             timeout: float = PROBE_TIMEOUT_S, *, env: Mapping[str, str] | None = None,
                             stdout_only: bool = False) -> tuple[int, str]:
    """Return the exit code and output, excluding stderr for structured stdout. Use -1 on failure."""
    stderr = asyncio.subprocess.DEVNULL if stdout_only else asyncio.subprocess.STDOUT
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=stderr, cwd=cwd, start_new_session=True,
                                                    env=env if env is not None else child_env(None))
    except OSError as exc:
        return -1, str(exc)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        await kill_group(proc.pid, proc, grace=1.0)
        return -1, "timed out"
    except asyncio.CancelledError:
        await kill_group(proc.pid, proc, grace=1.0)
        raise
    return int(proc.returncode or 0), out.decode(errors="replace")


class JsonLinesProcess:
    """A native child process in its own process group that speaks one JSON object per line on stdio."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.pgid = proc.pid
        self.stderr_tail = ""
        self._stderr_task = asyncio.get_running_loop().create_task(self._drain_stderr())

    @classmethod
    async def spawn(cls, argv: Sequence[str], *, cwd: str, env: Mapping[str, str],
                    limit: int = 64 * 1024 * 1024) -> JsonLinesProcess:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=cwd, env=dict(env), start_new_session=True, limit=limit)
        except OSError as exc:
            raise RuntimeUnavailable(f"cannot start {argv[0]}: {exc}") from exc
        return cls(proc)

    async def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        while line := await self.proc.stderr.readline():
            self.stderr_tail = (self.stderr_tail + line.decode(errors="replace"))[-4000:]

    async def send(self, message: Mapping[str, object]) -> None:
        assert self.proc.stdin is not None
        if self.proc.stdin.is_closing():
            raise RuntimeFailed("the runtime process closed its input")
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        try:
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise RuntimeFailed("the runtime process closed its input") from exc

    async def receive(self) -> dict[str, object] | None:
        assert self.proc.stdout is not None
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                return None
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data

    async def close_input(self) -> None:
        if self.proc.stdin is not None and not self.proc.stdin.is_closing():
            self.proc.stdin.close()

    async def stop(self, timeout: float = 5.0) -> None:
        """Close stdin and wait for the leader; kill the group when it does not exit."""
        if self.proc.returncode is None:
            await self.close_input()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout)
            except TimeoutError:
                await kill_group(self.pgid, self.proc, grace=2.0)

    async def kill(self, grace: float = TERM_GRACE_S) -> None:
        await kill_group(self.pgid, self.proc, grace=grace)


class EventQueue:
    """Async iterator of runtime events that ends with `close()`; the handle's `events()` returns it."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[RuntimeEvent | None] = asyncio.Queue()
        self.closed = False

    def put(self, event: RuntimeEvent) -> None:
        if not self.closed:
            self.queue.put_nowait(event)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.queue.put_nowait(None)

    def __aiter__(self) -> EventQueue:
        return self

    async def __anext__(self) -> RuntimeEvent:
        item = await self.queue.get()
        if item is None:
            raise StopAsyncIteration
        return item
