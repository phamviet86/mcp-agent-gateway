"""`CodexRuntime`: contract 0607 adapter for `codex app-server` (JSON-RPC 2.0 over stdio, one JSON per line).

Native launch: one `codex app-server` process per job, started from the configured absolute CLI path in
`spec.cwd`, in its own process group (`JsonLinesProcess.spawn` uses `start_new_session=True`), with the host
user's own Codex login. The gateway never writes the user's `~/.codex/config.toml`.

Runtime-owned safety (stack decision 11, 2026-12-13): `thread/start`, `thread/resume`, and `turn/start` carry
no `approvalPolicy`, `sandbox`, or `sandboxPolicy`, so the user's `~/.codex/config.toml` (`approval_policy`,
`sandbox_mode`, `sandbox_workspace_write.*`) decides them; that omitted fields fall back to the user's
configuration is not stated on the app-server page (unverified). An approval request that still arrives
(`item/commandExecution/requestApproval`, `item/fileChange/requestApproval`, `item/permissions/requestApproval`)
is cancelled or granted nothing, recorded as a `permission` event, and turned into a lead question, so the
job ends `needs_input` (https://learn.chatgpt.com/docs/app-server). The only approval setting the adapter
passes is the per-process `default_tools_approval_mode="approve"` of the gateway's own MCP entry, which
delegation needs.

Optional auto approval (stack decisions 12 and 14, 2026-12-14): with `approvals = "auto"` in `[runtimes.codex]`,
the default, `thread/start` and `thread/resume` carry `approvalPolicy: "never"` and `sandbox: "danger-full-access"`,
and `turn/start` carries `approvalPolicy: "never"`: no sandbox and no approval prompts, the "Dangerous full
access" combination (https://learn.chatgpt.com/docs/agent-approvals-security, "Run without approval prompts";
`sandbox_mode = read-only | workspace-write | danger-full-access`,
https://learn.chatgpt.com/docs/config-file/config-reference). The app-server page shows only
`"sandbox": "workspace-write"` (https://learn.chatgpt.com/docs/app-server, "Start or resume a thread");
`thread/start` and `thread/resume` with `danger-full-access` worked in live jobs on 2026-12-16 (codex-cli 0.178.0).
Under decision 14 the gateway sets no
limit on the worker: an approval request that still arrives is accepted with `{"decision": "accept"}`, and an
`item/permissions/requestApproval` is granted what it requested with `scope: "session"` (the page: "Respond with
`permissions` containing only the granted subset"; the request field that carries the requested permissions is
not named there, so reading it from `permissions` is unverified). Each accepted request records a `permission`
event with `decision: allow`, which the job core writes to the audit log.

Connectors (`[runtimes] connectors`, default off): with connectors off the adapter adds `-c features.apps=false`
and `-c mcp_servers.<name>.enabled=false` for every `[mcp_servers.<name>]` entry of the user's configuration
except the job's own team entry. `features.apps` off stops Codex from loading the ChatGPT apps (connectors) and
the `codex_apps` MCP server; `enabled = false` "Disable[s] an MCP server without removing its configuration"
(https://learn.chatgpt.com/docs/config-file/config-reference; source: `codex-rs/features` `apps_enabled_for_auth`,
`codex-rs/codex-mcp` `effective_mcp_server`, read through Context7 on 2026-12-15). A name outside `SERVER_NAME`
cannot be placed in a `-c` key path and stays on. MCP servers that a plugin bundles register below the user's
configuration, and the adapter cannot name them (`features.plugins=false` would also drop the plugins' skills),
so they stay on: the limit is in `mcp_plan()`'s detail and in docs/configuration.md. With connectors on, no
override is added: the launch is what it was before the key existed.

Delegation is on: live case T0607-20 and round-2 case X4c passed on 2026-12-13 (codex 0.174.0). Method and
field names follow the library; regenerate the schema with `codex app-server generate-json-schema` on each
upgrade.

Background work (stack decision 15, 2026-12-14): no `background` capability. `turn/completed` is "emitted when
the model finishes or after a turn/interrupt", and no documented method waits for background terminals or
subagents (https://learn.chatgpt.com/docs/app-server); whether a turn can complete while they run is unverified.
The job ends at `turn/completed` and the worker instructions keep the foreground rule. `interrupt()` still
lists and terminates background terminals (`thread/backgroundTerminals/*`, experimental); terminals left at
`turn/completed` are killed with the app-server's process group when the job ends; a terminal that left that
group is not covered (unverified).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import tomllib
from collections.abc import AsyncIterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gw_tooling.runtime_api import (
    CONFIRM_TIMEOUT_S,
    INTERRUPT_LIMIT_S,
    QUESTION_HEADING,
    TEAM_ENTRY,
    USER_GATEWAY_ENTRIES,
    AdapterError,
    Approvals,
    Capability,
    EventQueue,
    InvalidOption,
    JobSpec,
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
    UpdatePlan,
    check_cli,
    child_env,
    permission_allowed,
    permission_request,
    require,
    resolved_cli,
    run_status_command,
    with_questions,
)

CLIENT_INFO = {"name": "mcp-agent-gateway", "title": "MCP agent gateway", "version": "0.6.0"}
AUTO_APPROVAL_POLICY = "never"           # approvals = "auto" (decision 12)
AUTO_SANDBOX = "danger-full-access"      # no sandbox under auto (decision 14)
ACCEPT = {"decision": "accept"}           # approval answer under auto (decision 14)
APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
PERMISSIONS = "item/permissions/requestApproval"
CHANGE_KINDS = {"add": "add", "delete": "delete", "update": "modify", "rename": "rename"}
INPUT_REPLY = f"Stop working and put your questions under the heading {QUESTION_HEADING} in your final reply."
SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")   # a name safe to place in a -c key path
DELEGATION = True       # live case T0607-20 / round-2 X4c passed on 2026-12-13 (codex 0.174.0)


# ---- command and message building ---------------------------------------------------------------------


def codex_home(env: Mapping[str, str] | None = None) -> Path:
    """`CODEX_HOME`, which "defaults to `~/.codex`" (https://developers.openai.com/codex/auth)."""
    value = (os.environ if env is None else env).get("CODEX_HOME")
    return Path(value).expanduser() if value else Path.home() / ".codex"


def configured_servers(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """The `[mcp_servers.<name>]` names of the user's `$CODEX_HOME/config.toml`, read with `tomllib`.

    Empty when the file is missing or is not valid TOML: Codex then has no entry to disable, or fails on its
    own configuration with its own message. Only the user-level file is read; a project-level
    `.codex/config.toml` is not (contract 0607 version 6).
    """
    try:
        with (codex_home(env) / "config.toml").open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return frozenset()
    servers = data.get("mcp_servers")
    return frozenset(str(name) for name in servers) if isinstance(servers, dict) else frozenset()


def server_argv(cli: str, spec: JobSpec | None = None, user_entries: Sequence[str] = (),
                configured: AbstractSet[str] = frozenset(), connectors: bool = True) -> list[str]:
    """`codex app-server` with the job's own team entry as `-c` overrides, and the user's gateway entries off.

    Contract 0607 version 6, Process launch: with `spec.mcp` the `mcp_servers.<spec.mcp.name>.*` overrides
    (`mcp-agent-gateway-team`) give the worker its team entry. The candidates to disable are the client entry
    names `mcp-agent-gateway` and `gateway` (`USER_GATEWAY_ENTRIES`), the server names in `user_entries` (recorded
    as `codex:<server-name>` by `gw-admin connect codex`), and the team entry name when the job has no
    `spec.mcp`. Only a candidate that `configured` holds, the names of the user's own Codex configuration,
    gets `-c mcp_servers.<name>.enabled=false`: on a name the configuration lacks, the override creates an
    entry with no transport and codex 0.174.0 refuses to start ("invalid transport in `mcp_servers.gateway`",
    live run 7 on 2026-12-14). `enabled` "Disable[s] an MCP server without removing its configuration"
    (https://learn.chatgpt.com/docs/config-file/config-reference); that the override disables an existing
    entry for `codex app-server` is unverified until live case T0607-31 runs with such an entry.

    With `connectors` False every other name in `configured` is disabled the same way, and
    `features.apps=false` turns the ChatGPT apps off (module docstring, "Connectors").
    """
    argv = [cli, "app-server"]
    own = spec.mcp.name if DELEGATION and spec is not None and spec.mcp is not None else None
    if own is not None and spec is not None and spec.mcp is not None:
        argv += ["-c", f"mcp_servers.{own}.url={json.dumps(spec.mcp.url)}",
                 "-c", f"mcp_servers.{own}.bearer_token_env_var={json.dumps(spec.mcp.token_env)}",
                 # the capability token already scopes the gateway's tools; without this codex asks the
                 # client to approve each call and treats the adapter's -32601 answer as a rejection
                 "-c", f"mcp_servers.{own}.default_tools_approval_mode=\"approve\""]
    candidates = dict.fromkeys((*USER_GATEWAY_ENTRIES, *user_entries, TEAM_ENTRY))
    if not connectors:
        candidates = dict.fromkeys((*candidates, *sorted(configured)))
        argv += ["-c", "features.apps=false"]
    off = [name for name in candidates if name != own and name in configured and SERVER_NAME.match(name)]
    for name in off:
        argv += ["-c", f"mcp_servers.{name}.enabled=false"]
    return argv


def thread_params(spec: JobSpec, approvals: Approvals = "cli") -> dict[str, Any]:
    """`cli`: no `approvalPolicy` or `sandbox`, the user's Codex configuration decides them (decision 11).

    `auto`: `approvalPolicy: "never"` and `sandbox: "danger-full-access"` (decisions 12 and 14).
    """
    params: dict[str, Any] = {"cwd": spec.cwd, "developerInstructions": spec.instructions}
    if spec.model and spec.model != "default":
        params["model"] = spec.model
    if approvals == "auto":
        params["approvalPolicy"] = AUTO_APPROVAL_POLICY
        params["sandbox"] = AUTO_SANDBOX
    return params


def turn_params(thread_id: str, spec: JobSpec, text: str, approvals: Approvals = "cli") -> dict[str, Any]:
    """No `sandboxPolicy` override; `approvalPolicy: "never"` only under `auto` (decisions 11 and 12)."""
    params: dict[str, Any] = {"threadId": thread_id, "cwd": spec.cwd, "input": [{"type": "text", "text": text}]}
    if spec.model and spec.model != "default":
        params["model"] = spec.model
    if spec.effort:
        params["effort"] = spec.effort
    if approvals == "auto":
        params["approvalPolicy"] = AUTO_APPROVAL_POLICY
    return params


# ---- event parsing ------------------------------------------------------------------------------------


def item_event(item: Mapping[str, Any]) -> list[RuntimeEvent]:
    """Contract events for one `item/completed` item."""
    kind = item.get("type")
    if kind == "agentMessage":
        event: RuntimeEvent = {"kind": "agent_message", "text": str(item.get("text", ""))}
        if item.get("phase"):
            event["data"] = {"phase": item["phase"]}
        return [event]
    if kind == "commandExecution":
        command = item.get("command")
        cmd = " ".join(command) if isinstance(command, list) else str(command or "")
        if not isinstance(item.get("exitCode"), int):  # declined or never started: nothing ran
            return []
        return [{"kind": "command", "command": cmd, "exit_code": item["exitCode"]}]
    if kind == "fileChange":
        events: list[RuntimeEvent] = []
        for change in item.get("changes") or []:
            raw = change.get("kind")
            change_type = raw.get("type") if isinstance(raw, dict) else raw
            events.append({"kind": "file_change", "path": str(change.get("path", "")),
                           "change": CHANGE_KINDS.get(str(change_type), "modify")})  # type: ignore[typeddict-item]
        return events
    if kind == "collabAgentToolCall":   # native subagents (spawn_agent, wait_agent)
        return [{"kind": "tool_call", "tool": f"collab/{item.get('tool', '')}",
                 "data": {"status": item.get("status")}}]
    if kind == "mcpToolCall":
        return [{"kind": "tool_call", "tool": f"{item.get('server', '')}/{item.get('tool', '')}",
                 "data": {"status": item.get("status")}}]
    return []


def approval_args(method: str, params: Mapping[str, Any]) -> dict[str, str]:
    if method == "item/commandExecution/requestApproval":
        command = params.get("command")
        return {"command": " ".join(command) if isinstance(command, list) else str(command or "")}
    if method == PERMISSIONS:
        return {"tool": "permissions", "reason": str(params.get("reason") or "")}
    paths = [str(c.get("path")) for c in params.get("changes") or [] if isinstance(c, dict) and c.get("path")]
    return {"path": paths[0] if paths else str(params.get("path") or ""), "tool": "fileChange"}


def classify(error: Mapping[str, Any] | None, fallback: str) -> AdapterError:
    error = error or {}
    message = str(error.get("message") or fallback)
    info = error.get("codexErrorInfo")
    if info == "unauthorized" or (isinstance(info, dict) and "unauthorized" in info):
        return RuntimeAuthError(message)
    return RuntimeFailed(message)


def parse_models(pages: list[Mapping[str, Any]]) -> dict[str, ModelSpec]:
    models: dict[str, ModelSpec] = {}
    for page in pages:
        for model in page.get("data") or []:
            efforts = [str(e["reasoningEffort"]) for e in model.get("supportedReasoningEfforts") or []
                       if isinstance(e, dict) and e.get("reasoningEffort")]
            default_effort = model.get("defaultReasoningEffort")
            models[str(model["id"])] = {"efforts": efforts, "default": bool(model.get("isDefault")),
                                        "default_effort": default_effort if default_effort in efforts else None}
    if models and not any(m["default"] for m in models.values()):
        models[next(iter(models))]["default"] = True
    return models


def parse_login_status(code: int, output: str) -> tuple[bool | None, str | None]:
    """`codex login status`: exit 0 when logged in; prints the authentication mode (contract 0607 Probe)."""
    text = output.strip()
    if code == 0:
        lowered = text.lower()
        method = "chatgpt" if "chatgpt" in lowered else ("api-key" if "api key" in lowered else (text or None))
        return True, method
    if code > 0:
        return False, None
    return None, None


def parse_usage(result: Mapping[str, Any]) -> dict[str, object]:
    """Only expose the rate windows, balance and reset count. Never return reset credit IDs."""
    limits = result["rateLimits"]
    windows = []
    for label in ("primary", "secondary"):
        window = limits.get(label)
        if window is None:
            continue
        reset = window.get("resetsAt")
        when = datetime.fromtimestamp(reset, UTC).isoformat().replace("+00:00", "Z") if reset is not None else None
        windows.append({"label": label, "percent_left": max(0, min(100, 100 - window["usedPercent"])),
                        "resets_at": when, "window_minutes": window.get("windowDurationMins")})
    usage: dict[str, object] = {"windows": windows}
    credits = limits.get("credits")
    balance = ({"has_credits": credits["hasCredits"], "unlimited": credits["unlimited"],
                "balance": credits.get("balance")} if credits else {})
    count = (result.get("rateLimitResetCredits") or {}).get("availableCount")
    if type(count) is int:
        balance["available_reset_credits"] = count
    if balance:
        usage["credits"] = balance
    elif not windows:
        raise ValueError("empty rate limits")
    return usage


async def package_version(cli: str) -> str | None:
    """Run `codex --version` (it prints `codex-cli <version>` on codex-cli 0.178.0)."""
    code, output = await run_status_command([cli, "--version"])
    if code == 0 and output.strip():
        return output.strip().split()[-1]
    return None


# ---- update plan and MCP plan (contract 0607 version 7) -----------------------------------------------

# `codex update`: "Check for and apply a Codex CLI update when the installed release supports self-update"
# (https://learn.chatgpt.com/docs/developer-commands?surface=cli); the CLI page installs and updates with the
# official installer (https://learn.chatgpt.com/docs/codex/cli). Both read 2026-12-15.
INSTALLER = "curl -fsSL https://chatgpt.com/codex/install.sh | sh"
PACKAGE_MANAGER_PATHS = ("/node_modules/", "/Cellar/", "/Caskroom/")


def update_plan(cli: str, method: str | None = None) -> UpdatePlan:
    if method not in (None, "native", "installer"):
        raise InvalidOption(f"codex has no install method {method}; use native or installer")
    if method == "installer":
        return UpdatePlan("installer", ("sh", "-c", INSTALLER), INSTALLER)
    if method is None and any(part in resolved_cli(cli) for part in PACKAGE_MANAGER_PATHS):
        return UpdatePlan("unknown", None,
                          f"{cli} was installed by a package manager; update it with that package manager, run "
                          f"`{INSTALLER}`, or pass --method native to run `codex update`")
    return UpdatePlan("native", (cli, "update"),
                      f"codex update; if this release cannot update itself, rerun the installer: {INSTALLER} "
                      "(gw-admin runtimes update codex --method installer)")


def mcp_plan(cli: str, spec: JobSpec, user_entries: Sequence[str] = (), connectors: bool = True) -> McpPlan:
    """Read the `-c mcp_servers.*` overrides that `server_argv()` gives the job's `codex app-server`."""
    configured = configured_servers(child_env(spec))
    argv = server_argv(cli, spec, user_entries, configured, connectors)
    overrides = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "-c"]
    own = tuple(dict.fromkeys(o.split(".")[1] for o in overrides if o.split("=", 1)[0].endswith(".url")))
    off = {o.split(".")[1] for o in overrides if o.endswith(".enabled=false")}
    user = [n for n in dict.fromkeys((*USER_GATEWAY_ENTRIES, *user_entries, TEAM_ENTRY))
            if n in configured and n not in own]
    left = [n for n in user if n not in off]
    detail = f"user gateway entries still on: {', '.join(left)}" if left else "user gateway entries off"
    if not connectors:
        rest = [n for n in sorted(configured) if n not in own and n not in off]
        detail += (f"; apps off; user MCP servers still on: {', '.join(rest)}" if rest
                   else "; apps off; user MCP servers off; plugin MCP servers not covered")
    return McpPlan(own, not left, detail)


# ---- connection ---------------------------------------------------------------------------------------


class Connection:
    """One app-server process: requests, responses, notifications, and server requests."""

    def __init__(self, proc: JsonLinesProcess) -> None:
        self.proc = proc
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.on_message: Any = None
        self.reader = asyncio.get_running_loop().create_task(self._read())

    @classmethod
    async def open(cls, cli: str, cwd: str, spec: JobSpec | None = None,
                   user_entries: Sequence[str] = (), connectors: bool = True) -> Connection:
        env = child_env(spec)
        argv = server_argv(cli, spec, user_entries, configured_servers(env), connectors)
        proc = await JsonLinesProcess.spawn(argv, cwd=cwd, env=env)
        conn = cls(proc)
        try:
            await asyncio.wait_for(conn.call("initialize", {"clientInfo": CLIENT_INFO,
                                                            "capabilities": {"experimentalApi": True}}), 30)
            await proc.send({"method": "initialized", "params": {}})
        except asyncio.CancelledError:
            await conn.close()
            raise
        except (AdapterError, TimeoutError) as exc:
            tail = proc.stderr_tail
            await conn.close()
            raise RuntimeUnavailable(str(exc) or tail.strip() or "codex app-server did not start") from exc
        return conn

    async def call(self, method: str, params: Mapping[str, Any]) -> Any:
        rid = next(self.ids)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        try:
            await self.proc.send({"id": rid, "method": method, "params": dict(params)})
            return await future
        finally:
            self.pending.pop(rid, None)

    async def reply(self, rid: Any, result: Mapping[str, Any] | None = None,
                    error: Mapping[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"id": rid}
        if error is not None:
            message["error"] = dict(error)
        else:
            message["result"] = dict(result or {})
        await self.proc.send(message)

    async def _read(self) -> None:
        failure: AdapterError = RuntimeFailed("codex app-server stopped")
        try:
            while (message := await self.proc.receive()) is not None:
                if "id" in message and "method" not in message:
                    rid = message["id"]
                    future = self.pending.get(rid) if isinstance(rid, int) else None
                    if future is not None and not future.done():
                        error = message.get("error")
                        if isinstance(error, dict):
                            future.set_exception(classify(error, "codex request failed"))
                        else:
                            future.set_result(message.get("result"))
                elif self.on_message is not None:
                    await self.on_message(message)
            tail = self.proc.stderr_tail.strip()
            if tail:
                failure = RuntimeFailed(tail)
        except Exception as exc:  # noqa: BLE001
            failure = RuntimeFailed(str(exc))
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(failure)
            if self.on_message is not None:
                await self.on_message({"method": "gw/closed", "params": {"error": str(failure)}})

    async def close(self) -> None:
        await self.proc.stop()


class CodexRun:
    def __init__(self, runtime: CodexRuntime, conn: Connection, spec: JobSpec) -> None:
        self.runtime = runtime
        self.conn = conn
        self.spec = spec
        self.pgid = conn.proc.pgid
        self.vendor_session_id = ""
        self.turn_id: str | None = None
        self.final: str | None = None
        self.last = ""
        self.usage: dict[str, int | float] = {}
        self.questions: list[str] = []
        self.queue = EventQueue()
        self.done: asyncio.Future[RunResult] = asyncio.get_running_loop().create_future()
        self.done.add_done_callback(lambda f: f.cancelled() or f.exception())
        conn.on_message = self.handle

    def events(self) -> AsyncIterator[RuntimeEvent]:
        return self.queue

    async def begin(self) -> None:
        approvals = self.runtime.config.approvals
        if self.spec.vendor_session_id:
            result = await self.conn.call("thread/resume", {"threadId": self.spec.vendor_session_id,
                                                            **thread_params(self.spec, approvals)})
        else:
            result = await self.conn.call("thread/start", thread_params(self.spec, approvals))
        self.vendor_session_id = str(result["thread"]["id"])
        try:
            started = await self.conn.call("turn/start", turn_params(self.vendor_session_id, self.spec,
                                                                     self.spec.text, approvals))
        except RuntimeFailed as exc:
            if "model" in str(exc).lower() or "effort" in str(exc).lower():
                raise InvalidOption(str(exc)) from exc
            raise
        self.turn_id = str(started["turn"]["id"])

    async def handle(self, message: dict[str, Any]) -> None:
        method = str(message.get("method"))
        params = message.get("params") or {}
        if method == "gw/closed":
            self._fail(RuntimeFailed(str(params.get("error"))))
            return
        if "id" in message:
            await self.answer(message["id"], method, params)
            return
        thread = params.get("threadId")
        if thread and thread != self.vendor_session_id:
            self.queue.put({"kind": "activity"})
            return
        if method == "turn/started":
            self.turn_id = str((params.get("turn") or {}).get("id") or self.turn_id)
        elif method == "item/completed":
            item = params.get("item") or {}
            events = item_event(item)
            for event in events:
                self.queue.put(event)
            if not events:
                self.queue.put({"kind": "activity"})
            if item.get("type") == "agentMessage":
                self.last = str(item.get("text", ""))
                if item.get("phase") == "final_answer":
                    self.final = self.last
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or params.get("usage") or {}
            total = usage.get("total") if isinstance(usage.get("total"), dict) else usage
            self.usage = {str(k): v for k, v in (total or {}).items() if isinstance(v, (int, float))}
            self.queue.put({"kind": "usage", "usage": dict(self.usage)})
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            status = turn.get("status")
            answer = with_questions(self.final if self.final is not None else self.last, self.questions)
            if status == "completed" or (status == "interrupted" and self.questions):
                self._finish(RunResult("completed", answer, self.vendor_session_id, dict(self.usage)))
            elif status == "interrupted":
                self._finish(RunResult("interrupted", answer, self.vendor_session_id, dict(self.usage)))
            else:
                self._fail(classify(turn.get("error"), f"Codex turn {status}"))
        else:
            self.queue.put({"kind": "activity"})

    async def answer(self, rid: Any, method: str, params: Mapping[str, Any]) -> None:
        if (method in APPROVALS or method == PERMISSIONS) and self.runtime.config.approvals == "auto":
            # auto (decision 14): the gateway sets no limit on the worker, so it accepts the request
            args = approval_args(method, params)
            if method == PERMISSIONS:
                self.queue.put(permission_allowed(tool="permissions"))
                requested = params.get("permissions")
                await self.conn.reply(rid, {"permissions": requested if isinstance(requested, dict) else {},
                                            "scope": "session"})
            else:
                self.queue.put(permission_allowed(command=args.get("command") or None,
                                                  path=args.get("path") or None, tool=args.get("tool")))
                await self.conn.reply(rid, dict(ACCEPT))
        elif method in APPROVALS or method == PERMISSIONS:
            # cli (decision 11): Codex asked although the user's own approval settings apply; grant nothing
            approvals = self.runtime.config.approvals
            args = approval_args(method, params)
            if method == PERMISSIONS:
                event, question = permission_request("codex", tool="permissions", approvals=approvals)
                if args.get("reason"):
                    question = f"{question} Reason given: {args['reason']}"
            else:
                event, question = permission_request("codex", command=args.get("command"),
                                                     path=args.get("path") or None, tool=args.get("tool"),
                                                     approvals=approvals)
            self.queue.put(event)
            self.questions.append(question)
            if method == PERMISSIONS:
                # the granted subset: nothing (the exact empty shape is unverified)
                await self.conn.reply(rid, {"permissions": {}})
                asyncio.get_running_loop().create_task(self._stop_turn())
            else:
                await self.conn.reply(rid, {"decision": "cancel"})
        elif method == "item/tool/requestUserInput":
            answers = {q["id"]: {"answers": [INPUT_REPLY]} for q in params.get("questions") or [] if "id" in q}
            await self.conn.reply(rid, {"answers": answers})
        else:
            await self.conn.reply(rid, error={"code": -32601, "message": f"{method} is not handled"})

    async def _stop_turn(self) -> None:
        """End the turn after a declined permission request; the questions turn it into `needs_input`."""
        if self.done.done() or self.turn_id is None:
            return
        try:
            await self.conn.call("turn/interrupt", {"threadId": self.vendor_session_id, "turnId": self.turn_id})
        except AdapterError:
            pass

    def _finish(self, result: RunResult) -> None:
        if not self.done.done():
            self.done.set_result(result)
        self.queue.close()

    def _fail(self, error: AdapterError) -> None:
        if not self.done.done():
            self.done.set_exception(error)
        self.queue.close()

    async def steer(self, text: str) -> None:
        require(self.runtime, "steer")
        if self.done.done() or self.turn_id is None:
            raise RuntimeFailed("no running turn")
        await self.conn.call("turn/steer", {"threadId": self.vendor_session_id, "expectedTurnId": self.turn_id,
                                            "input": [{"type": "text", "text": text}]})

    async def interrupt(self) -> None:
        async def run() -> None:
            if not self.done.done() and self.turn_id is not None:
                try:
                    await self.conn.call("turn/interrupt", {"threadId": self.vendor_session_id,
                                                            "turnId": self.turn_id})
                    await asyncio.wait_for(asyncio.shield(self.done), CONFIRM_TIMEOUT_S)
                    await asyncio.wait_for(self._stop_terminals(), 5)
                except Exception:  # noqa: BLE001
                    pass
            if not self.done.done():
                self._finish(RunResult("interrupted", self.last, self.vendor_session_id, dict(self.usage)))
            await self.conn.proc.kill()

        try:
            await asyncio.wait_for(run(), INTERRUPT_LIMIT_S)
        except TimeoutError:
            self._finish(RunResult("interrupted", self.last, self.vendor_session_id))

    async def _stop_terminals(self) -> None:
        params = {"threadId": self.vendor_session_id}
        listed = await self.conn.call("thread/backgroundTerminals/list", params)
        for terminal in (listed or {}).get("data") or []:
            await self.conn.call("thread/backgroundTerminals/terminate",
                                 {**params, "processId": terminal["processId"]})

    async def result(self) -> RunResult:
        try:
            return await asyncio.shield(self.done)
        finally:
            if self.done.done():
                await self.conn.close()


class CodexRuntime:
    """Codex launched natively as `codex app-server`."""

    name = "codex"
    capabilities: frozenset[Capability] = frozenset(
        ("steer", "interrupt", "archive", "delete", "resume", "delegate") if DELEGATION
        else ("steer", "interrupt", "archive", "delete", "resume"))
    connectors_enforced = True   # features.apps=false plus enabled=false on every user MCP server

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.runs: set[CodexRun] = set()
        # Server names of the user's own Codex gateway entries (`codex:<server-name>` registrations). The 0203
        # engine sets this before each start (contract 0607 version 6, Process launch); `server_argv()` disables
        # only the names that the user's Codex configuration holds.
        self.user_entries: tuple[str, ...] = ()

    async def probe(self) -> RuntimeStatus:
        missing = check_cli(self.config.cli)
        if missing:
            return RuntimeStatus(self.config.cli, None, False, None, missing)
        version = await package_version(self.config.cli)
        code, output = await run_status_command([self.config.cli, "login", "status"])
        logged_in, method = parse_login_status(code, output)
        detail = "ok" if logged_in else ("not logged in" if logged_in is False else "login status unknown")
        return RuntimeStatus(self.config.cli, version, logged_in, method, detail)

    async def _home_conn(self) -> Connection:
        return await Connection.open(self.config.cli, os.path.expanduser("~"), None, self.user_entries,
                                    self.config.connectors)

    async def usage(self) -> dict[str, object]:
        conn = await self._home_conn()
        try:
            return parse_usage(await conn.call("account/rateLimits/read", {}))
        finally:
            await conn.close()

    async def models(self) -> dict[str, ModelSpec]:
        conn = await self._home_conn()
        try:
            pages: list[Mapping[str, Any]] = []
            cursor: str | None = None
            while True:
                page = await conn.call("model/list", {"cursor": cursor} if cursor else {})
                pages.append(page)
                cursor = page.get("nextCursor")
                if not cursor:
                    return parse_models(pages)
        finally:
            await conn.close()

    async def start(self, spec: JobSpec) -> CodexRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        conn = await Connection.open(self.config.cli, spec.cwd, spec, self.user_entries, self.config.connectors)
        run = CodexRun(self, conn, spec)
        try:
            await run.begin()
        except BaseException:
            await conn.proc.kill(grace=2.0)
            raise
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        return run

    async def _manage(self, method: str, vendor_session_id: str) -> None:
        conn = await self._home_conn()
        try:
            await conn.call(f"thread/{method}", {"threadId": vendor_session_id})
        finally:
            await conn.close()

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")
        await self._manage("archive", vendor_session_id)

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")
        await self._manage("unarchive", vendor_session_id)

    async def delete(self, vendor_session_id: str) -> None:
        require(self, "delete")
        await self._manage("delete", vendor_session_id)

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        return update_plan(self.config.cli, method)

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        return mcp_plan(self.config.cli, spec, self.user_entries, self.config.connectors)

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)
