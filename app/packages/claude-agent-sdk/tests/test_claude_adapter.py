"""Unit tests of the Claude adapter: launcher, options, event mapping, probes (no Claude login needed).

Vendor behaviour (the SDK reusing the native login and the user's own settings, the delete path) is
checked only by live case T0607-19 on the user's computer.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from claude_agent_sdk.types import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TaskNotificationMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
import gw_runtime_claude
from gw_runtime_claude import (
    Background,
    ClaudeRun,
    ClaudeRuntime,
    build_options,
    classify,
    launcher_script,
    mcp_servers,
    parse_auth_status,
    parse_models,
    permission_args,
    transcript,
    write_launcher,
    write_mcp_config,
)
from gw_tooling.runtime_api import (
    JobSpec,
    McpServerEntry,
    RuntimeAuthError,
    RuntimeConfig,
    RuntimeFailed,
    parse_questions,
)

pytestmark = pytest.mark.unit
MCP = McpServerEntry("mcp-agent-gateway-team", "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN")


def spec(**kw) -> JobSpec:  # type: ignore[no-untyped-def]
    base = {"job_id": "job_0000000000000001", "session_id": "ses_1", "vendor_session_id": None, "cwd": "/work/a",
            "text": "hi", "instructions": "Be brief.", "model": "default", "effort": "high", "mcp": None,
            "env": {}}
    base.update(kw)
    return JobSpec(**base)


def test_launcher_records_pid_and_new_session(tmp_path: Path) -> None:
    probe = tmp_path / "probe.sh"
    probe.write_text("#!/bin/sh\nps -o pid=,sid=,pgid= -p $$ 2>/dev/null || cat /proc/$$/stat\n"
                     "echo GW_CONFIG=${GW_CONFIG:-unset} GW_INSIDE=${GW_INSIDE:-unset}\n")
    probe.chmod(0o755)
    pid_file = tmp_path / "pid"
    script = tmp_path / "claude"
    script.write_text(launcher_script(str(probe), str(pid_file)))
    script.chmod(0o755)
    out = subprocess.run([str(script)], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "GW_CONFIG": "/c", "GW_INSIDE": "1"}).stdout
    pid = pid_file.read_text().strip()
    assert "GW_CONFIG=unset GW_INSIDE=1" in out
    fields = out.split("\n")[0].split()
    if fields[0] == pid and len(fields) == 3:   # ps output: pid sid pgid
        assert fields[1] == pid and fields[2] == pid
    else:                                        # /proc stat: field 5 pgid, 6 sid
        stat = out.split(")")[1].split()
        assert stat[2] == pid and stat[3] == pid


def test_options_mapping() -> None:
    options = build_options(spec(mcp=MCP, env={"GW_CAP_TOKEN": "gwc_00000000_x"}), "/tmp/claude")
    assert options.cwd == "/work/a" and options.model is None and options.effort == "high"
    # decision 11: the user's own settings decide sandbox and approvals; the gateway forces none of them
    assert options.permission_mode is None and options.setting_sources is None and options.sandbox is None
    assert options.strict_mcp_config is True and options.session_id and options.resume is None
    # live run 7 F2: the worker's own entry is mcp-agent-gateway-team, never a user entry name such as gateway
    assert options.allowed_tools == ["mcp__mcp-agent-gateway-team"]
    assert options.system_prompt == {"type": "preset", "preset": "claude_code", "append": "Be brief."}
    assert options.mcp_servers == {}   # no config file given: no inline token either
    assert mcp_servers(spec(mcp=MCP, env={"GW_CAP_TOKEN": "gwc_00000000_x"})) == {
        "mcp-agent-gateway-team": {"type": "http", "url": MCP.url, "headers": {"Authorization": "Bearer gwc_00000000_x"}}}
    resumed = build_options(spec(vendor_session_id="abc", model="opus"), "/tmp/claude")
    assert resumed.resume == "abc" and resumed.session_id is None and resumed.model == "opus"
    assert mcp_servers(spec(mcp=MCP)) == {}


def test_capability_token_in_a_0600_file_not_on_the_command_line() -> None:
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    token = "gwc_00000000_secretpart"
    job = spec(mcp=MCP, env={"GW_CAP_TOKEN": token})
    launcher, _pid = write_launcher("/usr/bin/true")
    try:
        folder = launcher.parent
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        config = write_mcp_config(job, folder)
        assert config is not None and config.parent == folder
        assert stat.S_IMODE(config.stat().st_mode) == 0o600
        assert json.loads(config.read_text()) == {"mcpServers": mcp_servers(job)}
        options = build_options(job, launcher, mcp_config=config)
        assert isinstance(options.mcp_servers, Path) and options.mcp_servers == config
        cmd = SubprocessCLITransport("hi", options)._build_command()  # noqa: SLF001 - the argv the SDK runs
        assert str(config) in cmd and not any(token in arg for arg in cmd)
        assert not any(token in str(v) for v in (options.extra_args or {}).values())
        assert write_mcp_config(spec(mcp=MCP), folder) is None   # no token: no file, no gateway entry
    finally:
        for path in launcher.parent.iterdir():
            path.unlink()
        launcher.parent.rmdir()


def test_transcript_mapping() -> None:
    tools: dict = {}
    bash = ToolUseBlock(id="t1", name="Bash", input={"command": "ls"})
    write = ToolUseBlock(id="t2", name="Write", input={"file_path": "/w/a.txt"})
    other = ToolUseBlock(id="t3", name="WebSearch", input={"q": "x"})
    events = transcript(AssistantMessage(content=[TextBlock("working"), bash, write, other], model="m"), tools)
    assert events == [{"kind": "tool_call", "tool": "WebSearch", "data": {"id": "t3"}},
                      {"kind": "agent_message", "text": "working"}]
    result = UserMessage(content=[ToolResultBlock("t1", "ok", False), ToolResultBlock("t2", "ok", False)],
                         tool_use_result={"exitCode": 0})
    assert transcript(result, tools) == [{"kind": "command", "command": "ls", "exit_code": 0},
                                         {"kind": "file_change", "path": "/w/a.txt", "change": "add"}]
    failed = ToolUseBlock(id="t4", name="Bash", input={"command": "false"})
    transcript(AssistantMessage(content=[failed], model="m"), tools)
    assert transcript(UserMessage(content=[ToolResultBlock("t4", "Exit code 1", True)]), tools) == \
        [{"kind": "command", "command": "false", "exit_code": 1}]
    usage = ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                          session_id="s", total_cost_usd=0.5, usage={"input_tokens": 3, "model": "x"})
    assert transcript(usage, {}) == [{"kind": "usage", "usage": {"input_tokens": 3, "total_cost_usd": 0.5}}]


def test_classify_models_permissions_auth() -> None:
    assert isinstance(classify("Invalid API key"), RuntimeAuthError)
    assert isinstance(classify("sandbox unavailable: bubblewrap missing"), RuntimeFailed)
    assert isinstance(classify("boom"), RuntimeFailed)
    models = parse_models({"models": [{"value": "default", "supportedEffortLevels": ["low", "high"]},
                                      {"value": "opus"}, {"value": "old", "disabled": True}]})
    assert set(models) == {"default", "opus"} and models["default"]["default"] is True
    assert parse_models(None)["default"]["default"] is True
    assert permission_args("Bash", {"command": "ls"}) == {"command": "ls"}
    assert permission_args("Edit", {"file_path": "/w/a"}) == {"path": "/w/a", "tool": "Edit"}
    assert permission_args("WebFetch", {"url": "x"}) == {"tool": "WebFetch"}
    assert parse_auth_status(0, '{"loggedIn": true, "authMethod": "claude.ai"}') == (True, "claude.ai")
    assert parse_auth_status(1, "") == (False, None) and parse_auth_status(2, "x") == (None, None)


async def test_runtime_capabilities_and_missing_cli() -> None:
    runtime = ClaudeRuntime(RuntimeConfig(cli="/nope/claude"))
    assert runtime.name == "claude" and "steer" in runtime.capabilities and "archive" not in runtime.capabilities
    status = await runtime.probe()
    assert status.version is None and status.logged_in is False and "/nope/claude" in status.detail


def test_expired_oauth_maps_to_runtime_auth() -> None:
    from gw_runtime_claude import classify
    from gw_tooling.runtime_api import RuntimeAuthError

    assert isinstance(classify("OAuth session expired and could not be refreshed"), RuntimeAuthError)
    assert isinstance(classify("Failed to authenticate. API Error: 401"), RuntimeAuthError)


class FakeClient:
    """Stands in for `ClaudeSDKClient` after a denied permission request ended the turn."""

    def __init__(self, messages: list[object]) -> None:
        self.messages = messages

    async def receive_messages(self):  # type: ignore[no-untyped-def]
        for message in self.messages:
            yield message

    async def disconnect(self) -> None:
        return None


async def test_permission_request_declined_and_job_needs_input() -> None:
    run = ClaudeRun(ClaudeRuntime(RuntimeConfig(cli="/nope/claude", approvals="cli")), spec())
    denied = await run.can_use_tool("Bash", {"command": "make deploy"}, None)
    assert denied.behavior == "deny" and denied.interrupt is True
    assert run.queue.queue.get_nowait() == {"kind": "permission", "decision": "deny", "command": "make deploy"}
    aborted = ResultMessage(subtype="error_during_execution", duration_ms=1, duration_api_ms=1, is_error=True,
                            num_turns=1, session_id="s1", result="Stopped.")
    aborted.terminal_reason = "aborted_tools"  # type: ignore[attr-defined]
    run.client = FakeClient([aborted])
    await run._read()
    result = await run.result()
    assert result.status == "completed" and result.vendor_session_id == "s1"
    questions = parse_questions(result.answer)
    assert questions and questions[0].startswith("May I run `make deploy`?")


async def test_auto_approvals_allow_and_job_completes() -> None:
    # decision 12: approvals = "auto" answers the callback with allow; no permission_mode is forced
    runtime = ClaudeRuntime(RuntimeConfig(cli="/nope/claude", approvals="auto"))
    run = ClaudeRun(runtime, spec())
    allowed = await run.can_use_tool("Bash", {"command": "make test"}, None)
    assert allowed.behavior == "allow" and allowed.updated_input is None
    written = await run.can_use_tool("Write", {"file_path": "/work/a/x.txt", "content": "x"}, None)
    assert written.behavior == "allow"
    assert run.queue.queue.get_nowait() == {"kind": "permission", "decision": "allow", "command": "make test"}
    assert run.queue.queue.get_nowait() == {"kind": "permission", "decision": "allow", "tool": "Write",
                                            "path": "/work/a/x.txt"}
    assert run.questions == []
    options = build_options(spec(), "/tmp/claude", run.can_use_tool)
    assert options.permission_mode is None and options.setting_sources is None and options.sandbox is None
    done = ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                         session_id="s2", result="Tests pass.")
    run.client = FakeClient([done])
    await run._read()
    result = await run.result()
    assert result.status == "completed" and result.answer == "Tests pass." and parse_questions(result.answer) is None


# ---- background work (stack decision 15) ---------------------------------------------------------------


def started(task_id: str, **data: object) -> TaskStartedMessage:
    return TaskStartedMessage(subtype="task_started", data=dict(data), task_id=task_id, description=f"run {task_id}",
                              uuid="u", session_id="s")


def notified(task_id: str, status: str = "completed") -> TaskNotificationMessage:
    return TaskNotificationMessage(subtype="task_notification", data={}, task_id=task_id, status=status,  # type: ignore[arg-type]
                                   output_file="", summary="", uuid="u", session_id="s")


def result(text: str, **kw: object) -> ResultMessage:
    base: dict[str, object] = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False,
                               "num_turns": 1, "session_id": "s3", "result": text}
    base.update(kw)
    return ResultMessage(**base)  # type: ignore[arg-type]


def test_background_tracking_follows_worker_hub() -> None:
    tracker = Background()
    assert tracker.track(started("t1")) == [{"kind": "background", "text": "run t1",
                                             "data": {"task": "t1", "status": "running"}}]
    assert tracker.track(started("fg", is_backgrounded=False)) == [] and tracker.active == {"t1"}
    assert tracker.track(started("amb", ambient=True)) == []
    changed = SystemMessage(subtype="background_tasks_changed",
                            data={"tasks": [{"task_id": "t2", "status": "running"},
                                            {"task_id": "t3", "status": "running", "ambient": True}]})
    tracker.track(changed)
    assert tracker.active == {"t1", "t2"}
    killed = TaskUpdatedMessage(subtype="task_updated", data={}, task_id="t1", patch={"status": "killed"})
    assert tracker.track(killed) == [{"kind": "background", "data": {"task": "t1", "status": "killed"}}]
    tracker.track(notified("t2"))
    assert tracker.active == set()
    assert tracker.track(started("t1")) == [] and tracker.active == set()   # a finished id never comes back


class StreamClient:
    """A stand-in `ClaudeSDKClient` fed from a queue; `None` ends the stream."""

    def __init__(self, messages: list[object]) -> None:
        self.queue: asyncio.Queue[object] = asyncio.Queue()
        for message in messages:
            self.queue.put_nowait(message)
        self.stopped: list[str] = []
        self.interrupts = 0

    async def receive_messages(self):  # type: ignore[no-untyped-def]
        while (message := await self.queue.get()) is not None:
            yield message

    async def stop_task(self, task_id: str) -> None:
        self.stopped.append(task_id)
        self.queue.put_nowait(TaskUpdatedMessage(subtype="task_updated", data={}, task_id=task_id,
                                                 patch={"status": "killed"}))

    async def interrupt(self) -> None:
        self.interrupts += 1

    async def disconnect(self) -> None:
        return None


async def drain(run: ClaudeRun) -> list[dict]:  # type: ignore[type-arg]
    events = []
    while not run.queue.queue.empty():
        event = run.queue.queue.get_nowait()
        if event is not None and event.get("kind") != "activity":
            events.append(event)
    return events


async def test_turn_stays_open_until_background_work_ends() -> None:
    run = ClaudeRun(ClaudeRuntime(RuntimeConfig(cli="/nope/claude")), spec())
    run.client = StreamClient([
        started("t1"), result("Started the build in the background."), notified("t1"),
        AssistantMessage(content=[TextBlock("Build finished: 3 tests pass.")], model="m"),
        result("Build finished: 3 tests pass.", origin={"kind": "task-notification"}), None])
    await asyncio.wait_for(run._read(), 5)
    done = await run.result()
    assert done.status == "completed" and done.answer == "Build finished: 3 tests pass."
    kinds = [(e["kind"], e.get("data", {}).get("status")) for e in await drain(run) if e["kind"] == "background"]
    assert kinds == [("background", "running"), ("background", "completed")]


async def test_held_result_answers_when_no_new_turn_follows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gw_runtime_claude, "BACKGROUND_SETTLE_S", 0.2)
    run = ClaudeRun(ClaudeRuntime(RuntimeConfig(cli="/nope/claude")), spec())
    client = StreamClient([started("t1"), result("first answer"), notified("t1"),
                           result("", num_turns=0, origin={"kind": "task-notification"})])
    run.client = client   # the stream stays open: only the settle timeout ends the turn
    await asyncio.wait_for(run._read(), 5)
    assert (await run.result()).answer == "first answer"


async def test_interrupt_stops_background_tasks_first() -> None:
    run = ClaudeRun(ClaudeRuntime(RuntimeConfig(cli="/nope/claude")), spec())
    client = StreamClient([started("t1"), started("t2"), result("waiting for the tasks")])
    run.client = client
    run.reader = asyncio.get_running_loop().create_task(run._read())
    for _ in range(50):
        if run.held is not None:
            break
        await asyncio.sleep(0.02)
    assert run.background.active == {"t1", "t2"} and not run.done.done()
    await asyncio.wait_for(run.interrupt(), 5)
    done = await run.result()
    assert done.status == "interrupted" and sorted(client.stopped) == ["t1", "t2"]
    assert run.background.active == set()


def test_install_method_and_update_plan(tmp_path: Path) -> None:
    """Contract 0607 version 7, Update plan: the method comes from the resolved CLI path."""
    from gw_runtime_claude import install_method, update_plan
    from gw_tooling.runtime_api import InvalidOption

    assert install_method("/u/lib/node_modules/@anthropic-ai/claude-code/cli.js") == ("npm", None)
    assert install_method("/opt/homebrew/Caskroom/claude-code/2.1.0/claude") == ("homebrew", "claude-code")
    assert install_method("/Users/me/.local/share/claude/versions/2.1.0") == ("native", None)
    assert install_method("/usr/local/bin/claude") == ("unknown", None)
    target = tmp_path / ".local" / "share" / "claude" / "versions" / "2.1.0"
    target.parent.mkdir(parents=True)
    target.write_text("")
    link = tmp_path / "claude"
    link.symlink_to(target)
    assert update_plan(str(link)).argv == (str(link), "update")
    assert update_plan(str(tmp_path / "missing")).argv is None
    with pytest.raises(InvalidOption):
        update_plan(str(link), "apt")


def test_mcp_plan_is_strict() -> None:
    from gw_runtime_claude import ClaudeRuntime
    from gw_tooling.runtime_api import RuntimeConfig

    runtime = ClaudeRuntime(RuntimeConfig(cli="/usr/local/bin/claude"))
    plan = runtime.mcp_plan(spec(mcp=MCP, env={"GW_CAP_TOKEN": "t"}))
    assert plan.gateway_entries == ("mcp-agent-gateway-team",) and plan.user_entries_off is True
    assert runtime.mcp_plan(spec()).gateway_entries == ()


@pytest.mark.parametrize("with_mcp", [True, False])
def test_connectors_off_sets_the_claude_ai_variable(with_mcp: bool) -> None:
    """Connectors off: `ENABLE_CLAUDEAI_MCP_SERVERS=false` and strict MCP mode, with and without a team entry."""
    from gw_runtime_claude import CONNECTORS_VAR, connector_env

    job = spec(mcp=MCP, env={"GW_CAP_TOKEN": "t"}) if with_mcp else spec()
    off = build_options(job, "/tmp/claude", connectors=False)
    assert off.env[CONNECTORS_VAR] == "false" and off.strict_mcp_config is True
    assert off.allowed_tools == (["mcp__mcp-agent-gateway-team"] if with_mcp else [])
    on = build_options(job, "/tmp/claude", connectors=True)
    assert CONNECTORS_VAR not in on.env and on.strict_mcp_config is True
    assert connector_env(False) == {CONNECTORS_VAR: "false"} and connector_env(True) == {}


def test_connectors_follow_the_runtime_config() -> None:
    """The runtime's `mcp_plan` reads the same options `start()` builds; the default config is off."""
    from gw_runtime_claude import CONNECTORS_VAR

    job = spec(mcp=MCP, env={"GW_CAP_TOKEN": "t"})
    assert RuntimeConfig(cli="/x").connectors is False
    assert ClaudeRuntime.connectors_enforced is True
    off = ClaudeRuntime(RuntimeConfig(cli="/usr/local/bin/claude")).mcp_plan(job)
    on = ClaudeRuntime(RuntimeConfig(cli="/usr/local/bin/claude", connectors=True)).mcp_plan(job)
    assert off.gateway_entries == on.gateway_entries == ("mcp-agent-gateway-team",)
    assert off.user_entries_off is True and on.user_entries_off is True
    assert "connectors off" in off.detail and "connectors on" in on.detail
    assert CONNECTORS_VAR == "ENABLE_CLAUDEAI_MCP_SERVERS"
