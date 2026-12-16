"""`AntigravityRuntime`: contract 0607 adapter for Antigravity `agy acp` through the ACP Python SDK.

Native launch: the adapter starts the configured `agy` CLI itself as `agy acp`, in `spec.cwd`, with
`start_new_session=True`, so the process leads its own process group, and wraps its stdio in an
`acp.ClientSideConnection` (package `agent-client-protocol` 1.1.0). The gateway MCP entry is an ACP
`HttpMcpServer` whose `Authorization` header carries the capability token.

MCP entries (contract 0607, Process launch): `session/new` carries only the job's own team entry,
`mcp-agent-gateway-team`, or an empty `mcpServers` list. The Antigravity CLI reads MCP servers from the global
`~/.gemini/config/mcp_config.json`, the workspace `<workspace>/.agents/mcp_config.json`, and enabled plugins
(https://antigravity.google/docs/mcp); that page does not say whether `agy acp` loads them in a session, so
whether a gateway entry the user added there reaches a worker is unverified (live case T0607-31 records it).
`gw-admin connect` never adds an Antigravity entry, and ACP offers no field that turns one off.

Connectors (`[runtimes] connectors`) are not enforced. The CLI reads MCP servers from
`~/.gemini/config/mcp_config.json`, `<workspace>/.agents/mcp_config.json`, and plugins
(https://antigravity.google/docs/settings?tab=cli); the only ways the docs give to turn a server off are
`agy mcp disable` and `agy plugin disable`, which rewrite the user's own files
(https://antigravity.google/docs/cli/reference), and `agy acp` takes no flag, environment variable, or `session/new`
field that limits them (https://antigravity.google/docs/cli/acp). The gateway does not edit `~/.gemini`, so with
connectors off the worker may still get the user's Antigravity MCP servers: `connectors_enforced` is False, the
catalog says `not enforced`, and the gateway logs a warning at start.

Runtime-owned safety (stack decision 11, 2026-12-13): no `--sandbox`, `--mode`, or full-access flag. The
user's `~/.gemini/antigravity-cli/settings.json` (`enableTerminalSandbox`, the deny, ask, and allow lists)
decides sandbox and approvals (https://antigravity.google/docs/sandbox,
https://antigravity.google/docs/permissions); that `agy acp` reads those settings is not documented
(unverified). A `session/request_permission` that still arrives is answered with the `cancelled` outcome
after a `session/cancel` (https://agentclientprotocol.com/protocol/prompt-turn), recorded as a `permission`
event, and turned into a lead question, so the job ends `needs_input`.

Optional auto approval (stack decision 12, 2026-12-14): with `approvals = "auto"` in `[runtimes.antigravity]`,
the adapter answers `session/request_permission` with the `selected` outcome of the option whose kind is
`allow_once` (https://agentclientprotocol.com/protocol/tool-calls#requesting-permission: "Clients MAY
automatically allow or reject permission requests according to the user settings"), records a `permission`
event with `decision: allow`, and the tool runs. The Antigravity deny list blocks an action before any request
(Deny > Ask > Allow, https://antigravity.google/docs/permissions), so it still applies.

Unrestricted workers (stack decision 14, 2026-12-14): under `auto` the gateway sets no limit of its own. When a
request offers no `allow_once` option, the adapter selects the `allow_always` option instead (both are ACP
`PermissionOptionKind` values, https://agentclientprotocol.com/protocol/tool-calls#permission-options); only a
request that offers no allow-kind option at all is declined as under `cli`.

Background work (stack decision 15, 2026-12-14): no `background` capability. An ACP prompt turn ends with a
`stopReason` and `session/cancel` cancels it (https://agentclientprotocol.com/protocol/prompt-turn); ACP has no
background task notion, so the job ends with the turn and the worker instructions keep the foreground rule.

Unverified vendor facts (contract 0607): the config option ids `model` and `thought_level`, and
`agy conversations clean -y <id>` for delete. The version command `agy --version` is named on the
getting-started page, and `agy login --status` (exit 0 signed in, 1 otherwise) on the CLI reference page
(https://antigravity.google/docs/getting-started?tab=cli, https://antigravity.google/docs/cli/reference, read
2026-12-15); `agy login --status` worked under launchd in a logged-in macOS session on 2026-12-16 (agy 1.5.32).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from collections.abc import AsyncIterator
from typing import Any

from gw_tooling.runtime_api import (
    CONFIRM_TIMEOUT_S,
    INTERRUPT_LIMIT_S,
    AdapterError,
    Capability,
    EventQueue,
    InvalidOption,
    JobSpec,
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
    check_cli,
    child_env,
    kill_group,
    permission_allowed,
    permission_request,
    require,
    run_status_command,
    unsupported_advice,
    with_questions,
)

EFFORTS = ("low", "medium", "high", "xhigh")
CHANGE_KINDS = {"edit": "modify", "delete": "delete", "move": "rename"}
AUTH_CODE = -32000


# ---- command building ---------------------------------------------------------------------------------


def acp_argv(cli: str) -> list[str]:
    """No sandbox, mode, or full-access flag: the user's Antigravity settings apply (decision 11)."""
    return [cli, "acp"]


def models_argv(cli: str) -> list[str]:
    return [cli, "models"]


def delete_argv(cli: str, vendor_session_id: str) -> list[str]:
    if not vendor_session_id or vendor_session_id.startswith("-"):
        raise RuntimeFailed("invalid Antigravity conversation id")
    return [cli, "conversations", "clean", "-y", vendor_session_id]


def brain_dir(vendor_session_id: str, home: Path | None = None) -> Path | None:
    """`agy conversations clean` leaves `~/.gemini/antigravity-cli/brain/<id>/` (seen live on 2026-12-13)."""
    if not re.fullmatch(r"[0-9a-f-]{36}", vendor_session_id):
        return None
    return (home or Path.home()) / ".gemini" / "antigravity-cli" / "brain" / vendor_session_id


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


def login_status_argv(cli: str) -> list[str]:
    """`agy login --status`: exit 0 when signed in, 1 otherwise (https://antigravity.google/docs/cli/reference)."""
    return [cli, "login", "--status"]


def parse_login_status(code: int) -> tuple[bool | None, str]:
    if code == 0:
        return True, "ok"
    if code == 1:
        return False, "not logged in"
    return None, f"agy login --status exited with status {code}; login status unknown"


# `agy update` "Update Antigravity CLI to the latest version." (https://antigravity.google/docs/cli/reference);
# the installer is the one on https://antigravity.google/docs/cli/install. Both read 2026-12-15.
INSTALLER = "curl -fsSL https://antigravity.google/cli/install.sh | bash"


def update_plan(cli: str, method: str | None = None) -> UpdatePlan:
    if method not in (None, "native", "installer"):
        raise InvalidOption(f"antigravity has no install method {method}; use native or installer")
    if method == "installer":
        return UpdatePlan("installer", ("bash", "-c", INSTALLER), INSTALLER)
    return UpdatePlan("native", (cli, "update"), f"agy update; or rerun the installer: {INSTALLER}")


def model_lines(stdout: str) -> int:
    """How many `<id>\t<label>` lines `agy models` printed; 0 means the list did not parse."""
    return sum(1 for line in stdout.splitlines() if all(line.partition("\t")))


def parse_models(stdout: str) -> dict[str, ModelSpec]:
    """`agy models` lines are `<id>\\t<label>`; `-low` ... `-xhigh` suffixes group under the base model."""
    grouped: dict[str, set[str]] = {}
    for line in stdout.splitlines():
        model, tab, label = line.partition("\t")
        if not (model and tab and label):
            continue
        base, _, effort = model.rpartition("-")
        if effort in EFFORTS and base:
            grouped.setdefault(base, set()).add(effort)
        else:
            grouped.setdefault(model, set())
    models: dict[str, ModelSpec] = {"default": {"efforts": list(EFFORTS), "default": True, "default_effort": None}}
    for model, efforts in grouped.items():
        if model != "default":
            models[model] = {"efforts": [e for e in EFFORTS if e in efforts], "default": False,
                             "default_effort": None}
    return models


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


class AntigravityRun:
    def __init__(self, runtime: AntigravityRuntime, spec: JobSpec) -> None:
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
        events = self.tools.event(update)
        if not events:
            self.queue.put({"kind": "activity"})
        for event in events:
            self.queue.put(event)
            if event["kind"] == "agent_message":
                self.chunks.append(event.get("text", ""))

    async def request_permission(self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any) -> Any:
        """`approvals = "cli"`: cancel the turn and ask the lead (decision 11).

        `approvals = "auto"`: select the `allow_once` option, or `allow_always` when no `allow_once` is
        offered, so the tool runs (decisions 12 and 14); decline only when no allow-kind option is offered.
        """
        args = permission_args(tool_call)
        approvals = self.runtime.config.approvals
        allowed = allow_option(options) if approvals == "auto" else None
        if allowed is not None:
            self.queue.put(permission_allowed(command=args.get("command"), path=args.get("path") or None,
                                              tool=args.get("tool")))
            return allowed_outcome(allowed)
        event, question = permission_request("antigravity", command=args.get("command"),
                                             path=args.get("path") or None, tool=args.get("tool"),
                                             approvals=approvals)
        self.queue.put(event)
        self.questions.append(question)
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

    async def open(self) -> None:
        from acp import PROTOCOL_VERSION, ClientSideConnection, RequestError
        from acp.schema import TextContentBlock

        argv = acp_argv(self.runtime.config.cli)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, cwd=self.spec.cwd, env=child_env(self.spec),
                start_new_session=True, limit=16 * 1024 * 1024)
        except OSError as exc:
            raise RuntimeUnavailable(f"cannot start {argv[0]}: {exc}") from exc
        self.pgid = self.proc.pid
        self.conn = ClientSideConnection(self, self.proc.stdin, self.proc.stdout)
        servers = mcp_entries(self.spec)
        try:
            await asyncio.wait_for(self.conn.initialize(protocol_version=PROTOCOL_VERSION), 30)
            if self.spec.vendor_session_id:
                await self.conn.resume_session(session_id=self.spec.vendor_session_id, cwd=self.spec.cwd,
                                               mcp_servers=servers)
            else:
                created = await self.conn.new_session(cwd=self.spec.cwd, mcp_servers=servers)
                self.vendor_session_id = created.session_id
            if self.spec.model and self.spec.model != "default":
                await self.conn.set_config_option(config_id="model", session_id=self.vendor_session_id,
                                                  value=self.spec.model)
            if self.spec.effort:
                await self.conn.set_config_option(config_id="thought_level", session_id=self.vendor_session_id,
                                                  value=self.spec.effort)
        except (RequestError, TimeoutError, ConnectionError, OSError) as exc:
            await self._kill()
            error = classify(exc)
            if isinstance(error, RuntimeFailed):
                raise RuntimeUnavailable(str(exc) or "agy acp did not accept the session") from exc
            raise error from exc
        self.prompt_task = asyncio.get_running_loop().create_task(self.conn.prompt(
            session_id=self.vendor_session_id, prompt=[TextContentBlock(type="text", text=first_prompt(self.spec))]))
        self.prompt_task.add_done_callback(lambda _t: asyncio.ensure_future(self._finish_prompt()))

    async def _finish_prompt(self) -> None:
        assert self.prompt_task is not None
        answer = with_questions("".join(self.chunks), self.questions)
        try:
            response = self.prompt_task.result()
            reason = getattr(response, "stop_reason", None)
            if self.questions and not self.cancelled and reason in ("cancelled", "end_turn"):
                self._set(RunResult("completed", answer, self.vendor_session_id))
            elif reason == "cancelled" or self.cancelled:
                self._set(RunResult("interrupted", answer, self.vendor_session_id))
            elif reason == "end_turn":
                self._set(RunResult("completed", answer, self.vendor_session_id))
            else:
                self._set(RuntimeFailed(answer or str(reason)))
        except asyncio.CancelledError:
            self._set(RunResult("interrupted", answer, self.vendor_session_id))
        except Exception as exc:  # noqa: BLE001
            self._set(RunResult("interrupted", answer, self.vendor_session_id) if self.cancelled else classify(exc))
        await self._close()

    def _set(self, outcome: RunResult | AdapterError) -> None:
        if not self.done.done():
            if isinstance(outcome, RunResult):
                self.done.set_result(outcome)
            else:
                self.done.set_exception(outcome)
        self.queue.close()

    async def _close(self) -> None:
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
        raise UnsupportedOperation(unsupported_advice("antigravity", "steer"))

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


class AntigravityRuntime:
    """Antigravity CLI launched natively as `agy acp`, driven over ACP."""

    name = "antigravity"
    capabilities: frozenset[Capability] = frozenset({"interrupt", "delete", "resume", "delegate"})
    connectors_enforced = False   # no flag, variable, or ACP field limits the user's MCP servers (module docstring)

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.runs: set[AntigravityRun] = set()
        self.models_source = "cli"   # "fallback" when `agy models` printed no model line (contract 0607 v7)

    async def probe(self) -> RuntimeStatus:
        missing = check_cli(self.config.cli)
        if missing:
            return RuntimeStatus(self.config.cli, None, False, None, missing)
        code, output = await run_status_command([self.config.cli, "--version"])
        version = output.strip().split()[-1] if code == 0 and output.strip() else None
        code, _output = await run_status_command(login_status_argv(self.config.cli))
        logged_in, detail = parse_login_status(code)
        return RuntimeStatus(self.config.cli, version, logged_in, None, detail)

    async def models(self) -> dict[str, ModelSpec]:
        code, output = await run_status_command(models_argv(self.config.cli), cwd=os.path.expanduser("~"),
                                                timeout=30)
        if code != 0:
            raise RuntimeUnavailable(output.strip() or f"agy models exited with status {code}")
        self.models_source = "cli" if model_lines(output) else "fallback"
        return parse_models(output)

    async def start(self, spec: JobSpec) -> AntigravityRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        run = AntigravityRun(self, spec)
        await run.open()
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        return run

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def delete(self, vendor_session_id: str) -> None:
        require(self, "delete")
        code, output = await run_status_command(delete_argv(self.config.cli, vendor_session_id), timeout=30)
        if code != 0:
            raise RuntimeFailed(output.strip() or f"agy conversations clean exited with status {code}")
        brain = brain_dir(vendor_session_id)
        if brain is not None and brain.is_dir() and not brain.is_symlink():
            shutil.rmtree(brain)

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        return update_plan(self.config.cli, method)

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        """`session/new` gets `mcp_entries(spec)`; what `agy acp` loads from its own MCP files is unverified."""
        names = tuple(entry.name for entry in mcp_entries(spec))
        return McpPlan(names, None, "unverified: what agy acp loads from the user's Antigravity MCP files; "
                                    "connectors not enforced")

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)
