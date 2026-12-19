"""`ClaudeRuntime`: contract 0607 adapter for Claude Code through the Claude Agent SDK for Python.

Native launch: the SDK starts the configured `claude` CLI as a subprocess of the gateway, in `spec.cwd`, with
the host user's own login. The SDK spawns the CLI without a new process group, so `cli_path` points at a
small launcher script that records its pid, calls `os.setsid()`, strips the gateway's own `GW_*` variables,
and `exec`s the real CLI. The pid it records is then the process group id the job core kills.

Only the team entry: the job's own gateway entry is named `mcp-agent-gateway-team` (`spec.mcp.name`), and
`strict_mcp_config=True` makes the CLI skip every MCP server of the user's configuration ("Skip the MCP servers
configured in places such as `.mcp.json`, `~/.claude.json`, or a plugin, and load the ones you pass with
`--mcp-config`", https://code.claude.com/docs/en/cli-reference), so a user entry named `mcp-agent-gateway` or
`gateway` that holds a client key never reaches the worker. Native subagents of the worker see the team tools
(live run 7, 2026-12-14); they act under the worker's own capability token (contract 0607, Native subagents).

Connectors (`[runtimes] connectors`, default off): strict mode skips what the CLI reads from its own files and
plugins, but the claude.ai connectors (Gmail, Drive, and the rest of the account) are fetched from the account,
not from a file. With connectors off the adapter sets `ENABLE_CLAUDEAI_MCP_SERVERS=false` in the CLI's
environment: "Set to `false` to stop Claude Code from fetching claude.ai MCP servers"
(https://code.claude.com/docs/en/env-vars; https://code.claude.com/docs/en/mcp, "Disable claude.ai connectors").
Skills, plugins' skills, and the built-in tools stay. With connectors on, the adapter sets nothing: the launch is
what it was before the key existed, strict MCP mode only.

Capability token off the command line: the SDK serialises a `mcp_servers` dict into the `--mcp-config`
argument, which any local user can read with `ps`. The adapter writes `{"mcpServers": {...}}` to a `0600`
file in the launcher's `0700` temporary folder instead and passes its path; the SDK forwards a `str` or
`Path` to `--mcp-config` as-is (https://code.claude.com/docs/en/agent-sdk/python, `ClaudeAgentOptions`
`mcp_servers: dict[str, McpServerConfig] | str | Path`, "MCP server configurations or path to config file").
The folder and the file are removed when the run ends.

Runtime-owned safety (stack decision 11, 2026-12-13): the adapter sets no `sandbox`, no `permission_mode`,
and no `setting_sources`, so Claude Code loads the user's own settings (user, project, and local) with
their sandbox, permission rules, and `permissions.defaultMode`
(https://code.claude.com/docs/en/agent-sdk/python, `setting_sources` default). `can_use_tool` runs only
when that flow falls through to a prompt (https://code.claude.com/docs/en/agent-sdk/permissions); the
adapter then denies with `interrupt=True`, records a `permission` event, and adds a lead question, so the
job ends `needs_input`.

Optional auto approval (stack decision 12, 2026-12-14): with `approvals = "auto"` in `[runtimes.claude]`, the
callback answers `PermissionResultAllow` instead, records a `permission` event with `decision: allow`, and the
tool runs. Still no `permission_mode`: hooks, deny rules, and the user's Claude Code sandbox are evaluated
before the callback, so a deny rule still blocks a call without reaching it
(https://code.claude.com/docs/en/agent-sdk/permissions, "How permissions are evaluated"). Everything that
reaches the callback is allowed, including calls that match the user's `ask` rules and the critical-path
removals that Claude Code routes to the callback (documented in ADR 0012). Stack decision 14 (ADR 0013) sets
no gateway limit on workers under `auto`; this adapter already allows every call that reaches it, so it still
passes no `bypassPermissions`, and the user's own deny rules and hooks stay the only stop.

Background work (stack decision 15, 2026-12-14, ADR 0014; ported from worker-hub `hub/runtimes/claude.py`): a
worker may run subagents and Bash commands in the background (`run_in_background`). Claude Code sends the
turn's `ResultMessage` while such a task still runs and wakes the model for a new turn when it ends
(<https://code.claude.com/docs/en/agent-sdk/python>, `ResultMessage.origin`: "A background-task notification:
`origin["kind"]` is `"task-notification"`"). The adapter tracks every background task from
`TaskStartedMessage`, `TaskNotificationMessage`, and `TaskUpdatedMessage` (terminal when the status is in
`TERMINAL_TASK_STATUSES`) and from the `background_tasks_changed` system message, holds a result that arrives
while a task runs, and ends the turn with the first result after every task has ended. When no new turn
starts within `BACKGROUND_SETTLE_S` after the last task ended, the held result is the answer. `interrupt()`
calls `ClaudeSDKClient.stop_task(task_id)` for every running task ("Stop a running background task. A
`TaskNotificationMessage` with status `"stopped"` follows in the message stream"; the 0.2.193 docstring adds
that a `TaskUpdatedMessage` with status `"killed"` reports it and the notification is sometimes suppressed),
then `client.interrupt()`, and waits up to `BACKGROUND_STOP_S` for the terminal messages before the
process-group kill, so no task outlives the job. Read from the installed 0.2.193 sources, not stated on the
docs page (unverified until live case T0607-29): the `is_backgrounded` and `ambient` keys of
`task_started`, and the `tasks` list of `background_tasks_changed`. A background shell that never ends, such
as a dev server, keeps the job running until its deadline; the worker instructions tell workers to stop
such processes before their final answer.

Not run against a real Claude login here (contract-tests 0607, T0607-19 and T0607-29 are live): option
building, the launcher, models parsing, event mapping, and the background tracking with a stand-in client are
unit-tested.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import stat
import sys
import tempfile
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from gw_tooling.runtime_api import (
    BACKGROUND_STOP_S,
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
    UpdatePlan,
    background_event,
    check_cli,
    child_env,
    kill_group,
    permission_allowed,
    permission_request,
    require,
    resolved_cli,
    run_status_command,
    with_questions,
)

FILE_TOOLS = {"Write": "add", "Edit": "modify", "MultiEdit": "modify", "NotebookEdit": "modify"}
ABORTED = {"aborted_streaming", "aborted_tools"}
AUTH_PATTERNS = ("invalid api key", "not logged in", "please run /login", "authentication_error", "oauth token",
                 "failed to authenticate", "oauth session expired")  # last two seen live on 2026-12-13
FALLBACK_MODELS: dict[str, ModelSpec] = {
    "default": {"efforts": ["low", "medium", "high", "xhigh", "max"], "default": True, "default_effort": None},
}
MCP_CONFIG_NAME = "mcp.json"
CONNECTORS_VAR = "ENABLE_CLAUDEAI_MCP_SERVERS"   # "false" stops the CLI from fetching claude.ai connectors
BACKGROUND_SETTLE_S = 30.0   # after the last background task ended, wait this long for the continuation turn
TERMINAL = frozenset({"completed", "failed", "stopped", "killed"})   # claude_agent_sdk TERMINAL_TASK_STATUSES
LAUNCHER_CODE = (
    "import os,sys\n"
    "os.setsid()\n"
    "keep={'GW_INSIDE','GW_CAP_TOKEN','GW_MCP_URL'}\n"
    "env={k:v for k,v in os.environ.items() if not k.startswith('GW_') or k in keep}\n"
    "os.execve(sys.argv[1],sys.argv[1:],env)\n"
)


# ---- launcher and options -----------------------------------------------------------------------------


def launcher_script(cli: str, pid_file: str, python: str = sys.executable) -> str:
    """Shell script the SDK runs as its CLI: record the pid, start a new session, exec the real CLI."""
    return ("#!/bin/sh\n"
            f"echo $$ > {shlex.quote(pid_file)}\n"
            f"exec {shlex.quote(python)} -I -c {shlex.quote(LAUNCHER_CODE)} {shlex.quote(cli)} \"$@\"\n")


def write_launcher(cli: str) -> tuple[Path, Path]:
    folder = Path(tempfile.mkdtemp(prefix="gw-claude-"))
    os.chmod(folder, stat.S_IRWXU)
    pid_file = folder / "pid"
    script = folder / "claude"
    script.write_text(launcher_script(cli, str(pid_file)), encoding="utf-8")
    os.chmod(script, stat.S_IRWXU)
    return script, pid_file


def mcp_servers(spec: JobSpec) -> dict[str, Any]:
    """The gateway entry of contract 0607: HTTP with `Authorization: Bearer <capability token>`."""
    if spec.mcp is None:
        return {}
    token = spec.env.get(spec.mcp.token_env)
    if not token:
        return {}
    return {spec.mcp.name: {"type": "http", "url": spec.mcp.url, "headers": {"Authorization": f"Bearer {token}"}}}


def write_mcp_config(spec: JobSpec, folder: Path) -> Path | None:
    """Write `{"mcpServers": ...}` to a new `0600` file in `folder` (the launcher's `0700` folder).

    The path, not the token, then goes on the CLI's command line. None when the job has no gateway entry.
    """
    servers = mcp_servers(spec)
    if not servers:
        return None
    path = folder / MCP_CONFIG_NAME
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"mcpServers": servers}, handle)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def connector_env(connectors: bool) -> dict[str, str]:
    """The environment entry that turns the claude.ai connectors off; empty when `connectors` is on."""
    return {} if connectors else {CONNECTORS_VAR: "false"}


def build_options(spec: JobSpec, cli_path: Path | str, can_use_tool: Any = None,
                  mcp_config: Path | None = None, connectors: bool = True) -> Any:
    """`ClaudeAgentOptions` of contract 0607 "Per-runtime mapping"; no sandbox or approval option (decision 11).

    `mcp_config` is the file from `write_mcp_config()`; without it the job gets no gateway MCP server, so the
    capability token never reaches `--mcp-config` as inline JSON.
    """
    from claude_agent_sdk import ClaudeAgentOptions

    resume = spec.vendor_session_id
    env = {k: v for k, v in child_env(spec, {}).items()}
    env.update(connector_env(connectors))
    return ClaudeAgentOptions(
        cli_path=cli_path,
        cwd=spec.cwd,
        model=None if spec.model in ("", "default") else spec.model,
        effort=spec.effort,  # type: ignore[arg-type]
        can_use_tool=can_use_tool,
        mcp_servers=mcp_config if mcp_config is not None else {},
        # the capability token already scopes the gateway's tools, as the codex override does (live run 3:
        # without this a default Claude config asks for each team tool and delegation stops); the entry is
        # mcp-agent-gateway-team, so the tools are mcp__mcp-agent-gateway-team__<tool>
        allowed_tools=[f"mcp__{spec.mcp.name}"] if spec.mcp is not None else [],
        # --strict-mcp-config: "Skip the MCP servers configured in places such as `.mcp.json`, `~/.claude.json`,
        # or a plugin" (https://code.claude.com/docs/en/cli-reference), so the user's own `mcp-agent-gateway` and
        # 0.5.0 `gateway` entries never reach the worker (contract 0607, Process launch)
        strict_mcp_config=True,
        system_prompt={"type": "preset", "preset": "claude_code", "append": spec.instructions},
        resume=resume,
        session_id=None if resume else str(uuid4()),
        env=env,
    )


# ---- event mapping ------------------------------------------------------------------------------------


def exit_code(tool_input: Mapping[str, Any], is_error: bool | None, content: Any, metadata: Any) -> int | None:
    if isinstance(metadata, dict):
        code = metadata.get("exitCode", metadata.get("exit_code"))
        if type(code) is int:
            return code
    if is_error:
        for value in (metadata, content):
            if isinstance(value, str) and (match := re.match(r"^(?:Error: )?Exit code (-?\d+)\b", value)):
                return int(match[1])
    if is_error is False and not tool_input.get("run_in_background"):
        return 0
    return None


def transcript(message: object, tools: dict[str, Any]) -> list[RuntimeEvent]:
    """Map one SDK message to contract events; `tools` keeps pending tool uses between messages."""
    from claude_agent_sdk.types import (
        AssistantMessage,
        ResultMessage,
        TextBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
    )

    events: list[RuntimeEvent] = []
    if isinstance(message, AssistantMessage):
        parts = []
        for block in message.content:
            if isinstance(block, TextBlock):
                parts.append(block.text)
            elif isinstance(block, ToolUseBlock):
                if block.name in FILE_TOOLS or block.name == "Bash":
                    tools[block.id] = block
                else:
                    events.append({"kind": "tool_call", "tool": block.name, "data": {"id": block.id}})
        if parts:
            events.append({"kind": "agent_message", "text": "\n".join(parts)})
    elif isinstance(message, UserMessage) and isinstance(message.content, list):
        for block in message.content:
            if not isinstance(block, ToolResultBlock) or not (tool := tools.pop(block.tool_use_id, None)):
                continue
            if tool.name == "Bash":
                code = exit_code(tool.input, block.is_error, block.content, message.tool_use_result)
                if code is not None:  # a declined or never-started command did not finish (contract 0607 Events)
                    events.append({"kind": "command", "command": str(tool.input.get("command", "")),
                                   "exit_code": code})
            elif not block.is_error and (path := tool.input.get("file_path") or tool.input.get("notebook_path")):
                events.append({"kind": "file_change", "path": str(path),
                               "change": FILE_TOOLS[tool.name]})  # type: ignore[typeddict-item]
    elif isinstance(message, ResultMessage) and message.usage:
        usage = {k: v for k, v in message.usage.items() if isinstance(v, (int, float))}
        if message.total_cost_usd is not None:
            usage["total_cost_usd"] = message.total_cost_usd
        events.append({"kind": "usage", "usage": usage})
    return events


class Background:
    """The worker's background tasks in one job, as worker-hub's `track_background` keeps them."""

    def __init__(self) -> None:
        self.active: set[str] = set()
        self.finished: set[str] = set()
        self.seen: set[str] = set()

    def track(self, message: object) -> list[RuntimeEvent]:
        """Update the running set from one SDK message; return `background` events for starts and ends."""
        from claude_agent_sdk.types import (
            SystemMessage,
            TaskNotificationMessage,
            TaskStartedMessage,
            TaskUpdatedMessage,
        )

        events: list[RuntimeEvent] = []
        if isinstance(message, TaskStartedMessage):
            data = message.data if isinstance(message.data, dict) else {}
            if data.get("is_backgrounded") is not False and not data.get("ambient"):
                self._start(message.task_id, message.description or "", events)
        elif isinstance(message, TaskNotificationMessage):
            self._end(message.task_id, str(message.status), events)
        elif isinstance(message, TaskUpdatedMessage):
            status = message.status or (message.patch or {}).get("status")
            if status in TERMINAL:
                self._end(message.task_id, str(status), events)
        elif isinstance(message, SystemMessage) and message.subtype == "background_tasks_changed":
            tasks = (message.data or {}).get("tasks")
            for task in tasks if isinstance(tasks, list) else []:
                if not isinstance(task, dict) or not isinstance(task_id := task.get("task_id"), str):
                    continue
                if task.get("status") in TERMINAL:
                    self._end(task_id, str(task.get("status")), events)
                elif not task.get("ambient"):
                    self._start(task_id, str(task.get("description") or ""), events)
        return events

    def _start(self, task_id: str, description: str, events: list[RuntimeEvent]) -> None:
        if task_id in self.finished or task_id in self.active:
            return
        self.active.add(task_id)
        self.seen.add(task_id)
        events.append(background_event(task_id, "running", description))

    def _end(self, task_id: str, status: str, events: list[RuntimeEvent]) -> None:
        if task_id in self.finished:
            return
        self.finished.add(task_id)
        self.active.discard(task_id)
        if task_id in self.seen:
            events.append(background_event(task_id, status if status in TERMINAL else "completed"))


def classify(text: str) -> AdapterError:
    lowered = text.lower()
    if any(p in lowered for p in AUTH_PATTERNS):
        return RuntimeAuthError(text)
    return RuntimeFailed(text)


# Contract 0607 version 7, Update plan. Official commands (https://code.claude.com/docs/en/setup, 2026-12-15):
# native installs run `claude update`; Homebrew installs "do not auto-update. Run `brew upgrade claude-code`";
# "To upgrade an npm installation, run `npm install -g @anthropic-ai/claude-code@latest`". The native launcher
# `~/.local/bin/claude` is "a symlink into `~/.local/share/claude/versions/`".
CLAUDE_UPDATE = {
    "native": "claude update",
    "npm": "npm install -g @anthropic-ai/claude-code@latest",
    "homebrew": "brew upgrade claude-code",
}


def install_method(path: str) -> tuple[str, str | None]:
    """(method, Homebrew cask name) read from the resolved CLI path; `unknown` when no pattern matches."""
    if "/node_modules/@anthropic-ai/claude-code/" in path:
        return "npm", None
    marker = "/Caskroom/"
    if marker in path:
        cask = path.split(marker, 1)[1].split("/", 1)[0]
        if cask.startswith("claude-code"):
            return "homebrew", cask
    if "/share/claude/versions/" in path:
        return "native", None
    return "unknown", None


def update_plan(cli: str, method: str | None = None) -> UpdatePlan:
    if method is not None and method not in CLAUDE_UPDATE:
        raise InvalidOption(f"claude has no install method {method}; use one of {', '.join(CLAUDE_UPDATE)}")
    detected, cask = install_method(resolved_cli(cli))
    chosen = method or detected
    advice = "; ".join(f"{name}: {command}" for name, command in CLAUDE_UPDATE.items())
    if chosen == "native":
        return UpdatePlan("native", (cli, "update"), CLAUDE_UPDATE["native"])
    if chosen == "npm":
        return UpdatePlan("npm", ("npm", "install", "-g", "@anthropic-ai/claude-code@latest"), CLAUDE_UPDATE["npm"])
    if chosen == "homebrew":
        name = cask or "claude-code"
        return UpdatePlan("homebrew", ("brew", "upgrade", name), f"brew upgrade {name}")
    return UpdatePlan("unknown", None, f"cannot tell how {cli} was installed; run the command for its install "
                                      f"method ({advice}), or pass --method")


def parse_models(info: Mapping[str, Any] | None) -> dict[str, ModelSpec]:
    """Models from the SDK initialization response (`get_server_info()`)."""
    models: dict[str, ModelSpec] = {}
    for row in (info or {}).get("models", []) or []:
        if not isinstance(row, dict) or not row.get("value") or row.get("disabled"):
            continue
        efforts = [str(e) for e in row.get("supportedEffortLevels", []) or []]
        models[str(row["value"])] = {"efforts": efforts, "default": row["value"] == "default",
                                     "default_effort": None}
    if not models:
        return {k: {"efforts": list(v["efforts"]), "default": v["default"], "default_effort": v["default_effort"]}
                for k, v in FALLBACK_MODELS.items()}
    if not any(m["default"] for m in models.values()):
        models[next(iter(models))]["default"] = True
    return models


def permission_args(tool_name: str, tool_input: Mapping[str, Any]) -> dict[str, str]:
    if tool_name == "Bash":
        return {"command": str(tool_input.get("command", ""))}
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
    if path and tool_name in FILE_TOOLS:
        return {"path": str(path), "tool": tool_name}
    return {"tool": tool_name}


def parse_auth_status(code: int, output: str) -> tuple[bool | None, str | None]:
    """`claude auth status`: exit 0 when logged in, 1 when not; JSON `authMethod` (contract 0607 Probe)."""
    import json

    method = None
    try:
        data = json.loads(output)
        if isinstance(data, dict):
            method = data.get("authMethod")
    except ValueError:
        pass
    if code == 0:
        return True, method
    if code == 1:
        return False, method
    return None, method


# ---- run ----------------------------------------------------------------------------------------------


class ClaudeRun:
    def __init__(self, runtime: ClaudeRuntime, spec: JobSpec) -> None:
        self.runtime = runtime
        self.spec = spec
        self.vendor_session_id = spec.vendor_session_id or ""
        self.pgid = 0
        self.queue = EventQueue()
        self.client: Any = None
        self.questions: list[str] = []
        self.interrupted = False
        self.launcher: Path | None = None
        self.done: asyncio.Future[RunResult] = asyncio.get_running_loop().create_future()
        self.done.add_done_callback(lambda f: f.cancelled() or f.exception())
        self.reader: asyncio.Task[None] | None = None
        self.background = Background()
        self.foreground = True                   # a main-thread turn is under way (no result since it began)
        self.held: RunResult | None = None       # a result that arrived while background tasks ran
        self.changed = asyncio.Event()           # set after every message, for interrupt()

    def events(self) -> AsyncIterator[RuntimeEvent]:
        return self.queue

    async def can_use_tool(self, tool_name: str, tool_input: dict[str, Any], context: Any) -> Any:
        """Claude Code asks only when the user's own settings resolve to a prompt.

        `approvals = "cli"`: deny with `interrupt=True` and ask the lead (decision 11). `approvals = "auto"`:
        allow, so the worker goes on (decisions 12 and 14).
        """
        from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny

        args = permission_args(tool_name, tool_input)
        if self.runtime.config.approvals == "auto":
            self.queue.put(permission_allowed(command=args.get("command"), path=args.get("path"), tool=tool_name))
            return PermissionResultAllow()
        event, question = permission_request("claude", command=args.get("command"), path=args.get("path"),
                                             tool=tool_name)
        self.queue.put(event)
        self.questions.append(question)
        return PermissionResultDeny(message="Not approved: the gateway grants no approval. Stop; the lead will "
                                            "answer.", interrupt=True)

    async def _prompt(self, text: str) -> AsyncIterator[dict[str, Any]]:
        yield {"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None}

    async def open(self) -> None:
        from claude_agent_sdk import ClaudeSDKClient

        self.launcher, pid_file = write_launcher(self.runtime.config.cli)
        mcp_config = write_mcp_config(self.spec, self.launcher.parent)
        options = build_options(self.spec, self.launcher, self.can_use_tool, mcp_config,
                                self.runtime.config.connectors)
        if not self.spec.vendor_session_id:
            self.vendor_session_id = str(options.session_id)
        self.client = ClaudeSDKClient(options)
        try:
            await self.client.connect()
        except Exception as exc:  # noqa: BLE001 - the CLI failed to start
            self._cleanup_launcher()
            error = classify(str(exc))
            if isinstance(error, RuntimeFailed):
                raise RuntimeUnavailable(str(exc)) from exc
            raise error from exc
        try:
            self.pgid = int(pid_file.read_text().strip())
        except (OSError, ValueError):
            self.pgid = 0
        await self.client.query(self._prompt(self.spec.text))
        self.reader = asyncio.get_running_loop().create_task(self._read())

    async def _read(self) -> None:
        from claude_agent_sdk.types import AssistantMessage, ResultMessage

        tools: dict[str, Any] = {}
        last = ""
        messages = self.client.receive_messages().__aiter__()
        try:
            while True:
                # decision 15: after the last background task ended, wait a while for the continuation turn
                settle = (self.held is not None and not self.background.active and not self.foreground
                          and not self.interrupted)
                try:
                    if settle:
                        message = await asyncio.wait_for(anext(messages), BACKGROUND_SETTLE_S)
                    else:
                        message = await anext(messages)
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    break
                events = transcript(message, tools) + self.background.track(message)
                if not events:
                    self.queue.put({"kind": "activity"})
                for event in events:
                    self.queue.put(event)
                    if event["kind"] == "agent_message":
                        last = event.get("text", "")
                if isinstance(message, AssistantMessage) and message.parent_tool_use_id is None:
                    self.foreground = True
                if isinstance(message, ResultMessage):
                    self.foreground = False
                    self.vendor_session_id = message.session_id or self.vendor_session_id
                    if self.interrupted or (message.terminal_reason in ABORTED and not self.questions):
                        self.held = RunResult("interrupted", message.result or last, self.vendor_session_id)
                    elif message.is_error and not self.questions:
                        self._fail(classify(message.result or "\n".join(message.errors or []) or message.subtype))
                        return
                    elif self.held is not None and message.num_turns == 0 and not message.result:
                        # several task notifications answered in one turn: every result but the last is empty
                        # with num_turns 0 (docs, ResultMessage.origin); keep waiting for the one with the answer
                        self.changed.set()
                        continue
                    else:
                        answer = with_questions(message.result or last, self.questions)
                        usage = {k: v for k, v in (message.usage or {}).items() if isinstance(v, (int, float))}
                        self.held = RunResult("completed", answer, self.vendor_session_id, usage=usage)
                self.changed.set()
                if self.held is not None and not self.background.active and not self.foreground:
                    if self.held.status == "interrupted" or self.interrupted:
                        self._finish(RunResult("interrupted", self.held.answer, self.vendor_session_id))
                        return
                    if isinstance(message, ResultMessage):
                        self._finish(self.held)
                        return
            if self.held is not None and not self.background.active:
                status = "interrupted" if self.interrupted else self.held.status
                self._finish(RunResult(status, self.held.answer, self.vendor_session_id, self.held.usage))
                return
            self._fail(RuntimeFailed("Claude stopped before returning a result"))
        except AdapterError as exc:
            self._fail(exc)
        except Exception as exc:  # noqa: BLE001
            self._fail(classify(str(exc)))
        finally:
            self.changed.set()
            await self._close()

    def _finish(self, result: RunResult) -> None:
        if not self.done.done():
            self.done.set_result(result)
        self.queue.close()

    def _fail(self, error: AdapterError) -> None:
        if not self.done.done():
            self.done.set_exception(error)
        self.queue.close()

    def _cleanup_launcher(self) -> None:
        """Remove the launcher folder: the launcher, its pid file, and the `0600` MCP config with the token."""
        if self.launcher is not None:
            (self.launcher.parent / MCP_CONFIG_NAME).unlink(missing_ok=True)
            for path in self.launcher.parent.iterdir():
                path.unlink(missing_ok=True)
            self.launcher.parent.rmdir()
            self.launcher = None

    async def _close(self) -> None:
        if self.client is not None:
            try:
                await asyncio.wait_for(self.client.disconnect(), 10)
            except Exception:  # noqa: BLE001
                pass
        self._cleanup_launcher()

    async def steer(self, text: str) -> None:
        require(self.runtime, "steer")
        if self.client is None or self.done.done():
            raise RuntimeFailed("no running turn")
        await self.client.query(self._prompt(text))

    async def _stop_background(self) -> None:
        """`stop_task` for every running background task, then wait for their terminal messages (decision 15)."""
        for task_id in sorted(self.background.active):
            try:
                await self.client.stop_task(task_id)
            except Exception:  # noqa: BLE001 - the process-group kill below still ends it
                pass
        deadline = asyncio.get_running_loop().time() + BACKGROUND_STOP_S
        while self.background.active and not self.done.done():
            self.changed.clear()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                return

    async def interrupt(self) -> None:
        async def run() -> None:
            self.interrupted = True
            if self.client is not None and not self.done.done():
                try:
                    await self._stop_background()
                    if not self.done.done():
                        await self.client.interrupt()
                    await asyncio.wait_for(asyncio.shield(self.done), CONFIRM_TIMEOUT_S)
                except Exception:  # noqa: BLE001
                    pass
            if self.pgid:
                await kill_group(self.pgid)
            self._finish(RunResult("interrupted", "", self.vendor_session_id))
            if self.reader is not None and not self.reader.done():
                self.reader.cancel()

        try:
            await asyncio.wait_for(run(), INTERRUPT_LIMIT_S)
        except TimeoutError:
            self._finish(RunResult("interrupted", "", self.vendor_session_id))

    async def result(self) -> RunResult:
        return await asyncio.shield(self.done)


class ClaudeRuntime:
    """Claude Code launched natively by `claude-agent-sdk`."""

    name = "claude"
    capabilities: frozenset[Capability] = frozenset({"steer", "interrupt", "delete", "resume", "delegate",
                                                     "background"})
    connectors_enforced = True   # strict MCP mode plus ENABLE_CLAUDEAI_MCP_SERVERS=false

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.runs: set[ClaudeRun] = set()
        # "cli" when the last model list came from the CLI, "fallback" when the CLI sent none and the adapter
        # used FALLBACK_MODELS; the contract check fails on "fallback" (contract 0607 version 7).
        self.models_source = "cli"

    async def probe(self) -> RuntimeStatus:
        missing = check_cli(self.config.cli)
        if missing:
            return RuntimeStatus(self.config.cli, None, False, None, missing)
        code, output = await run_status_command([self.config.cli, "--version"])
        version = output.strip().split()[0] if code == 0 and output.strip() else None
        code, output = await run_status_command([self.config.cli, "auth", "status"])
        logged_in, method = parse_auth_status(code, output)
        detail = "ok" if logged_in else ("not logged in" if logged_in is False else "login status unknown")
        return RuntimeStatus(self.config.cli, version, logged_in, method, detail)

    async def usage(self) -> None:
        return None

    async def models(self) -> dict[str, ModelSpec]:
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

        launcher, _pid = write_launcher(self.config.cli)
        try:
            options = ClaudeAgentOptions(cli_path=launcher, setting_sources=[], strict_mcp_config=True,
                                         env={**child_env(None, {}), **connector_env(self.config.connectors)})
            async with ClaudeSDKClient(options) as client:
                info = await client.get_server_info()
            rows = (info or {}).get("models") or []
            self.models_source = "cli" if any(isinstance(r, dict) and r.get("value") for r in rows) else "fallback"
            return parse_models(info)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeUnavailable(f"cannot read the Claude model list: {exc}") from exc
        finally:
            for path in launcher.parent.iterdir():
                path.unlink(missing_ok=True)
            launcher.parent.rmdir()

    async def start(self, spec: JobSpec) -> ClaudeRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        run = ClaudeRun(self, spec)
        await run.open()
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        return run

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def delete(self, vendor_session_id: str) -> None:
        """Remove the session transcript under `~/.claude/projects/` (kept from 0.1.0, unverified)."""
        require(self, "delete")
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", vendor_session_id):
            raise RuntimeFailed("invalid Claude session id")
        root = Path.home() / ".claude" / "projects"
        for path in root.glob(f"*/{vendor_session_id}.jsonl"):
            path.unlink(missing_ok=True)

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        return update_plan(self.config.cli, method)

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        """The options `start()` builds: `mcp_servers(spec)` only, with `strict_mcp_config` skipping the user's own."""
        options = build_options(spec, self.config.cli, connectors=self.config.connectors)
        strict = bool(options.strict_mcp_config)
        text = "strict MCP configuration" if strict else "strict_mcp_config is off"
        text += ("; claude.ai connectors on" if options.env.get(CONNECTORS_VAR) != "false"
                 else "; claude.ai connectors off")
        return McpPlan(tuple(mcp_servers(spec)), strict, text)

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)


__all__: Sequence[str] = ("Background", "ClaudeRun", "ClaudeRuntime", "build_options", "connector_env",
                          "install_method", "launcher_script", "mcp_servers", "parse_auth_status", "parse_models",
                          "permission_args", "transcript", "update_plan", "write_mcp_config")
