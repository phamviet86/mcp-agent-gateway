"""Unit tests of the Antigravity adapter: argv, prompts, model parsing, ACP updates, permission requests.

The `agy` subcommands (`acp`, `models`, `conversations clean`) are unverified vendor facts and are checked
only by live case T0607-21.
"""

from __future__ import annotations

import asyncio

import pytest
from acp.schema import AgentMessageChunk, PermissionOption, TextContentBlock, ToolCallProgress, ToolCallStart
from gw_runtime_antigravity import (
    AntigravityRun,
    AntigravityRuntime,
    ToolTracker,
    acp_argv,
    cancelled_outcome,
    classify,
    delete_argv,
    first_prompt,
    mcp_entries,
    parse_models,
    permission_args,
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


def spec(**kw) -> JobSpec:  # type: ignore[no-untyped-def]
    base = {"job_id": "job_0000000000000001", "session_id": "ses_1", "vendor_session_id": None, "cwd": "/work/a",
            "text": "do it", "instructions": "Be brief.", "model": "default", "effort": None, "mcp": None,
            "env": {}}
    base.update(kw)
    return JobSpec(**base)


def test_argv_and_prompt() -> None:
    assert acp_argv("/bin/agy") == ["/bin/agy", "acp"]   # decision 11: no --sandbox or mode flag
    assert delete_argv("/bin/agy", "c1") == ["/bin/agy", "conversations", "clean", "-y", "c1"]
    with pytest.raises(RuntimeFailed):
        delete_argv("/bin/agy", "--all")
    assert first_prompt(spec()) == "Be brief.\n\n---\n\ndo it"
    assert first_prompt(spec(vendor_session_id="c1")) == "do it"


def test_mcp_entries() -> None:
    mcp = McpServerEntry("mcp-agent-gateway-team", "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN")
    (entry,) = mcp_entries(spec(mcp=mcp, env={"GW_CAP_TOKEN": "gwc_00000000_x"}))
    assert entry.url == mcp.url and entry.headers[0].value == "Bearer gwc_00000000_x"
    assert mcp_entries(spec(mcp=mcp)) == [] and mcp_entries(spec()) == []


def test_parse_models() -> None:
    models = parse_models("gemini-pro-low\tPro low\ngemini-pro-high\tPro high\nflash\tFlash\nbad line\n")
    assert models["default"]["default"] is True
    assert models["gemini-pro"]["efforts"] == ["low", "high"] and models["flash"]["efforts"] == []


def test_tool_tracker() -> None:
    tracker = ToolTracker()
    text = AgentMessageChunk(session_update="agent_message_chunk", content=TextContentBlock(type="text", text="hi"))
    assert tracker.event(text) == [{"kind": "agent_message", "text": "hi"}]
    start = ToolCallStart(session_update="tool_call", tool_call_id="c1", title="ls", kind="execute",
                          status="pending", raw_input={"command": "ls"})
    assert tracker.event(start) == []
    done = ToolCallProgress(session_update="tool_call_update", tool_call_id="c1", status="completed",
                            raw_output={"exitCode": 0})
    assert tracker.event(done) == [{"kind": "command", "command": "ls", "exit_code": 0}]
    edit = ToolCallStart(session_update="tool_call", tool_call_id="c2", title="edit", kind="edit",
                         status="completed", locations=[{"path": "/w/a.txt"}])
    assert tracker.event(edit) == [{"kind": "file_change", "path": "/w/a.txt", "change": "modify"}]


def test_permissions_and_errors() -> None:
    assert cancelled_outcome().outcome.outcome == "cancelled"
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="rm", kind="execute",
                         raw_input={"command": "rm x"})
    assert permission_args(call) == {"command": "rm x"}
    assert isinstance(classify(Exception("Authentication required")), RuntimeAuthError)
    assert isinstance(classify(Exception("boom")), RuntimeFailed)


async def test_missing_cli() -> None:
    runtime = AntigravityRuntime(RuntimeConfig(cli="/nope/agy"))
    assert "steer" not in runtime.capabilities and "archive" not in runtime.capabilities
    status = await runtime.probe()
    assert status.version is None and "/nope/agy" in status.detail


def test_brain_dir_only_for_uuid_ids(tmp_path) -> None:
    from gw_runtime_antigravity import brain_dir

    good = "e79bb2c0-0000-4000-8000-000000000000"
    assert brain_dir(good, tmp_path) == tmp_path / ".gemini" / "antigravity-cli" / "brain" / good
    assert brain_dir("../etc", tmp_path) is None
    assert brain_dir("", tmp_path) is None


class FakeConn:
    def __init__(self) -> None:
        self.cancelled: list[str] = []

    async def cancel(self, session_id: str) -> None:
        self.cancelled.append(session_id)


class Response:
    stop_reason = "cancelled"


async def test_permission_request_cancels_the_turn_and_job_needs_input() -> None:
    run = AntigravityRun(AntigravityRuntime(RuntimeConfig(cli="/nope/agy", approvals="cli")), spec())
    run.vendor_session_id = "c1"
    run.conn = FakeConn()
    options = [PermissionOption(option_id="a", name="Allow", kind="allow_once"),
               PermissionOption(option_id="r", name="Reject", kind="reject_once")]
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="rm", kind="execute",
                         raw_input={"command": "rm -rf build"})
    response = await run.request_permission("c1", call, options)
    assert response.outcome.outcome == "cancelled"
    await asyncio.sleep(0)
    assert run.conn.cancelled == ["c1"]
    assert run.queue.queue.get_nowait() == {"kind": "permission", "decision": "deny", "command": "rm -rf build"}

    async def prompt() -> Response:
        return Response()

    run.prompt_task = asyncio.create_task(prompt())
    await run.prompt_task
    await run._finish_prompt()
    result = await run.result()
    assert result.status == "completed"
    questions = parse_questions(result.answer)
    assert questions and questions[0].startswith("May I run `rm -rf build`?")


async def test_auto_approvals_select_allow_once_and_job_completes() -> None:
    # decision 12: approvals = "auto" selects the allow_once option; the turn goes on and asks nothing
    from gw_runtime_antigravity import allow_option

    run = AntigravityRun(AntigravityRuntime(RuntimeConfig(cli="/nope/agy", approvals="auto")), spec())
    run.vendor_session_id = "c2"
    run.conn = FakeConn()
    options = [PermissionOption(option_id="r", name="Reject", kind="reject_once"),
               PermissionOption(option_id="ok", name="Allow", kind="allow_once"),
               PermissionOption(option_id="always", name="Always", kind="allow_always")]
    assert allow_option(options) == "ok"
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="make", kind="execute",
                         raw_input={"command": "make test"})
    response = await run.request_permission("c2", call, options)
    assert response.outcome.outcome == "selected" and response.outcome.option_id == "ok"
    assert response.model_dump(by_alias=True, exclude_none=True)["outcome"] == {"outcome": "selected",
                                                                                 "optionId": "ok"}
    await asyncio.sleep(0)
    assert run.conn.cancelled == [] and run.questions == []
    assert run.queue.queue.get_nowait() == {"kind": "permission", "decision": "allow", "command": "make test"}

    class Done:
        stop_reason = "end_turn"

    async def prompt() -> Done:
        return Done()

    run.prompt_task = asyncio.create_task(prompt())
    await run.prompt_task
    await run._finish_prompt()
    result = await run.result()
    assert result.status == "completed" and parse_questions(result.answer) is None


async def test_auto_approvals_select_allow_always_without_allow_once() -> None:
    # decision 14: no allow_once offered -> allow_always is selected instead of declining
    from gw_runtime_antigravity import allow_option

    run = AntigravityRun(AntigravityRuntime(RuntimeConfig(cli="/nope/agy", approvals="auto")), spec())
    run.vendor_session_id = "c4"
    run.conn = FakeConn()
    options = [PermissionOption(option_id="r", name="Reject", kind="reject_once"),
               PermissionOption(option_id="always", name="Always", kind="allow_always")]
    assert allow_option(options) == "always"
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="write", kind="edit",
                         raw_input={"command": "touch /tmp/outside"})
    response = await run.request_permission("c4", call, options)
    assert response.outcome.outcome == "selected" and response.outcome.option_id == "always"
    await asyncio.sleep(0)
    assert run.conn.cancelled == [] and run.questions == [] and not run.declined
    assert run.queue.queue.get_nowait()["decision"] == "allow"


async def test_cli_approvals_never_select_allow_always() -> None:
    run = AntigravityRun(AntigravityRuntime(RuntimeConfig(cli="/nope/agy", approvals="cli")), spec())
    run.vendor_session_id = "c5"
    run.conn = FakeConn()
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="make", kind="execute",
                         raw_input={"command": "make"})
    response = await run.request_permission("c5", call, [PermissionOption(option_id="always", name="Always",
                                                                          kind="allow_always")])
    assert response.outcome.outcome == "cancelled"


async def test_auto_approvals_without_any_allow_option_decline() -> None:
    from gw_runtime_antigravity import allow_option

    assert allow_option([]) is None
    run = AntigravityRun(AntigravityRuntime(RuntimeConfig(cli="/nope/agy", approvals="auto")), spec())
    run.vendor_session_id = "c3"
    run.conn = FakeConn()
    call = ToolCallStart(session_update="tool_call", tool_call_id="c", title="rm", kind="execute",
                         raw_input={"command": "rm -rf /"})
    response = await run.request_permission("c3", call, [PermissionOption(option_id="r", name="Reject",
                                                                          kind="reject_once"),
                                                         PermissionOption(option_id="ra", name="Never",
                                                                          kind="reject_always")])
    assert response.outcome.outcome == "cancelled"
    assert "beyond its unattended mode" in run.questions[0]


def test_login_status_and_update_plan() -> None:
    """Contract 0607 version 7: `agy login --status` and `agy update`."""
    from gw_runtime_antigravity import INSTALLER, login_status_argv, model_lines, parse_login_status, update_plan

    assert login_status_argv("/u/agy") == ["/u/agy", "login", "--status"]
    assert [parse_login_status(c)[0] for c in (0, 1, 2, -1)] == [True, False, None, None]
    assert update_plan("/u/agy").argv == ("/u/agy", "update")
    assert update_plan("/u/agy", "installer").argv == ("bash", "-c", INSTALLER)
    assert model_lines("gemini-3-pro\tGemini 3 Pro\nnoise\n") == 1 and model_lines("") == 0


def test_connectors_are_not_enforced() -> None:
    """Antigravity has no flag, variable, or ACP field that limits its MCP servers; the adapter says so."""
    assert AntigravityRuntime.connectors_enforced is False
    off = AntigravityRuntime(RuntimeConfig(cli="/u/agy"))
    on = AntigravityRuntime(RuntimeConfig(cli="/u/agy", connectors=True))
    assert off.config.connectors is False and on.config.connectors is True
    assert "connectors not enforced" in off.mcp_plan(spec()).detail
    # the launch is the same either way: `agy acp`, and `session/new` carries only the job's own entry
    assert acp_argv("/u/agy") == ["/u/agy", "acp"]
    assert mcp_entries(spec()) == []


def test_usage_timezones_and_malformed_lines():
    from gw_runtime_antigravity import parse_usage

    report = parse_usage("Gemini Models\tFive Hour Limit Remaining\t12.5%\t2026-12-19T09:30:00+07:00")
    assert report["windows"] == [{"label": "Gemini Models / Five Hour Limit Remaining", "percent_left": 12.5,
                                   "resets_at": "2026-12-19T02:30:00Z", "window_minutes": 300}]
    for bad in ("", "error", "Gemini Models\tWeekly Limit Remaining\t101%\t"):
        with pytest.raises(ValueError):
            parse_usage(bad)


AGY_USAGE_2026_12_20 = (
    "Gemini Models\tWeekly Limit Remaining\t99%\t2026-12-27T05:36:03Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t96%\t2026-12-20T15:06:57Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-26T04:39:32Z\n"
    "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\n"
)


def test_usage_disabled_window_without_reset():
    """The `agy usage` output of 2026-12-20: `disabled` and no reset time no longer drop the report."""
    from gw_runtime_antigravity import parse_usage

    assert parse_usage(AGY_USAGE_2026_12_20)["windows"] == [
        {"label": "Gemini Models / Weekly Limit Remaining", "percent_left": 99.0,
         "resets_at": "2026-12-27T05:36:03Z", "window_minutes": 10080},
        {"label": "Gemini Models / Five Hour Limit Remaining", "percent_left": 96.0,
         "resets_at": "2026-12-20T15:06:57Z", "window_minutes": 300},
        {"label": "Claude and GPT models / Weekly Limit Remaining", "percent_left": 0.0,
         "resets_at": "2026-12-26T04:39:32Z", "window_minutes": 10080},
        {"label": "Claude and GPT models / Five Hour Limit Remaining", "percent_left": 0.0,
         "resets_at": None, "window_minutes": 300, "state": "disabled"},
    ]


def test_usage_bad_line_keeps_other_windows():
    from gw_runtime_antigravity import parse_usage

    output = ("garbage\n"
              "Gemini Models\tWeekly Limit Remaining\t150%\t2026-12-27T05:36:03Z\n"
              "Gemini Models\tWeekly Limit Remaining\t50%\tnot-a-date\n"
              + AGY_USAGE_2026_12_20 +
              "New Group\tMonthly Limit Remaining\t40%\t\n")
    windows = parse_usage(output)["windows"]
    assert [w["label"] for w in windows] == [
        "Gemini Models / Weekly Limit Remaining", "Gemini Models / Five Hour Limit Remaining",
        "Claude and GPT models / Weekly Limit Remaining", "Claude and GPT models / Five Hour Limit Remaining",
        "New Group / Monthly Limit Remaining"]
    assert windows[-1] == {"label": "New Group / Monthly Limit Remaining", "percent_left": 40.0,
                           "resets_at": None, "window_minutes": None}


def test_runtime_usage_reads_disabled_window(monkeypatch):
    import gw_runtime_antigravity as module

    async def fake_status(argv, **_kwargs):
        assert argv == ["/u/agy", "usage"]
        return 0, AGY_USAGE_2026_12_20

    monkeypatch.setattr(module, "run_status_command", fake_status)
    report = asyncio.run(module.AntigravityRuntime(RuntimeConfig(cli="/u/agy")).usage())
    assert len(report["windows"]) == 4
    assert report["windows"][3]["state"] == "disabled"
