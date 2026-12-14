"""Unit tests of the Codex adapter: command and message building, event parsing, probes (no Codex login).

The app-server method names and fields follow the Codex app-server documentation as read for 0.2.0 and are
checked against a real Codex only by live case T0607-20.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from gw_runtime_codex import (
    DELEGATION,
    CodexRun,
    CodexRuntime,
    approval_args,
    classify,
    item_event,
    parse_login_status,
    parse_models,
    server_argv,
    thread_params,
    turn_params,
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
            "text": "hi", "instructions": "Be brief.", "model": "gpt-x", "effort": "high",
            "mcp": McpServerEntry("gateway", "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN"), "env": {}}
    base.update(kw)
    return JobSpec(**base)


def test_server_argv_and_delegation_flag() -> None:
    argv = server_argv("/usr/bin/codex", spec())
    assert argv[:2] == ["/usr/bin/codex", "app-server"]
    assert ("-c" in argv) is DELEGATION
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert "delegate" not in CodexRuntime(RuntimeConfig(cli="/x")).capabilities or DELEGATION


def test_thread_and_turn_params() -> None:
    # decision 11: no approvalPolicy, sandbox, or sandboxPolicy; the user's config.toml decides them
    thread = thread_params(spec())
    assert thread == {"cwd": "/work/a", "developerInstructions": "Be brief.", "model": "gpt-x"}
    turn = turn_params("th_1", spec(), "do it")
    assert not {"approvalPolicy", "sandboxPolicy", "sandbox"} & set(turn)
    assert turn["input"] == [{"type": "text", "text": "do it"}] and turn["effort"] == "high"
    assert "model" not in turn_params("th_1", spec(model="default", effort=None), "x")


def test_item_events() -> None:
    assert item_event({"type": "agentMessage", "text": "hi"}) == [{"kind": "agent_message", "text": "hi"}]
    assert item_event({"type": "commandExecution", "command": ["ls", "-la"], "exitCode": 0}) == \
        [{"kind": "command", "command": "ls -la", "exit_code": 0}]
    assert item_event({"type": "fileChange", "changes": [{"path": "a.py", "kind": {"type": "update"}},
                                                         {"path": "b.py", "kind": "add"}]}) == \
        [{"kind": "file_change", "path": "a.py", "change": "modify"},
         {"kind": "file_change", "path": "b.py", "change": "add"}]
    assert item_event({"type": "reasoning"}) == []


def test_approvals_errors_probes() -> None:
    assert approval_args("item/commandExecution/requestApproval", {"command": ["rm", "x"]}) == {"command": "rm x"}
    assert approval_args("item/fileChange/requestApproval", {"changes": [{"path": "/w/a"}]}) == \
        {"path": "/w/a", "tool": "fileChange"}
    assert isinstance(classify({"message": "no", "codexErrorInfo": "unauthorized"}, "x"), RuntimeAuthError)
    assert isinstance(classify(None, "boom"), RuntimeFailed)
    assert approval_args("item/permissions/requestApproval", {"reason": "network"}) == \
        {"tool": "permissions", "reason": "network"}
    assert parse_login_status(0, "Logged in using ChatGPT") == (True, "chatgpt")
    assert parse_login_status(1, "Not logged in") == (False, None)
    models = parse_models([{"data": [{"id": "m1", "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                                      "defaultReasoningEffort": "low"}, {"id": "m2", "isDefault": True}]}])
    assert models["m2"]["default"] and not models["m1"]["default"] and models["m1"]["default_effort"] == "low"


async def test_missing_cli() -> None:
    status = await CodexRuntime(RuntimeConfig(cli="/nope/codex")).probe()
    assert status.version is None and status.logged_in is False and "/nope/codex" in status.detail


def test_delegation_argv_auto_approves_gateway_tools() -> None:
    argv = server_argv("/usr/bin/codex", spec())
    assert DELEGATION
    assert 'mcp_servers.gateway.default_tools_approval_mode="approve"' in argv
    assert "delegate" in CodexRuntime(RuntimeConfig(cli="/x")).capabilities


def test_collab_agent_items_are_tool_calls() -> None:
    from gw_runtime_codex import item_event

    events = item_event({"type": "collabAgentToolCall", "tool": "spawn_agent", "status": "completed"})
    assert events == [{"kind": "tool_call", "tool": "collab/spawn_agent", "data": {"status": "completed"}}]


class FakeConnection:
    """Records the adapter's replies and calls instead of talking to `codex app-server`."""

    def __init__(self) -> None:
        self.proc = SimpleNamespace(pgid=4242)
        self.on_message: Any = None
        self.replies: list[tuple[Any, Any]] = []
        self.calls: list[tuple[str, Any]] = []

    async def reply(self, rid: Any, result: Any = None, error: Any = None) -> None:
        self.replies.append((rid, result if error is None else error))

    async def call(self, method: str, params: Any) -> Any:
        self.calls.append((method, params))
        return {}

    async def close(self) -> None:
        return None


def drain(run: CodexRun) -> list[dict]:
    events = []
    while not run.queue.queue.empty():
        item = run.queue.queue.get_nowait()
        if item is not None:
            events.append(dict(item))
    return events


async def test_approval_request_cancelled_and_job_needs_input() -> None:
    conn = FakeConnection()
    run = CodexRun(CodexRuntime(RuntimeConfig(cli="/x", approvals="cli")), conn, spec())  # type: ignore[arg-type]
    run.vendor_session_id, run.turn_id = "th_1", "tu_1"
    await run.handle({"id": 7, "method": "item/commandExecution/requestApproval",
                      "params": {"threadId": "th_1", "command": ["make", "deploy"]}})
    assert conn.replies == [(7, {"decision": "cancel"})]
    assert drain(run) == [{"kind": "permission", "decision": "deny", "command": "make deploy"}]
    await run.handle({"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"status": "interrupted"}}})
    result = await run.result()
    assert result.status == "completed"
    questions = parse_questions(result.answer)
    assert questions and questions[0].startswith("May I run `make deploy`?")


async def test_permissions_request_grants_nothing_and_stops_the_turn() -> None:
    conn = FakeConnection()
    run = CodexRun(CodexRuntime(RuntimeConfig(cli="/x", approvals="cli")), conn, spec())  # type: ignore[arg-type]
    run.vendor_session_id, run.turn_id = "th_1", "tu_1"
    await run.handle({"id": 8, "method": "item/permissions/requestApproval",
                      "params": {"threadId": "th_1", "reason": "needs network"}})
    await asyncio.sleep(0)
    assert conn.replies == [(8, {"permissions": {}})]
    assert conn.calls == [("turn/interrupt", {"threadId": "th_1", "turnId": "tu_1"})]
    assert drain(run) == [{"kind": "permission", "decision": "deny", "tool": "permissions"}]
    assert "needs network" in run.questions[0]


def test_declined_command_emits_no_command_event() -> None:
    from gw_runtime_codex import item_event

    assert item_event({"type": "commandExecution", "command": "rm x", "status": "declined"}) == []
    assert item_event({"type": "commandExecution", "command": "ls", "exitCode": 0}) == [
        {"kind": "command", "command": "ls", "exit_code": 0}]


def test_auto_approvals_thread_and_turn_params() -> None:
    # decisions 12 and 14: approvals = "auto" -> approvalPolicy "never" and sandbox "danger-full-access"
    thread = thread_params(spec(), "auto")
    assert thread == {"cwd": "/work/a", "developerInstructions": "Be brief.", "model": "gpt-x",
                      "approvalPolicy": "never", "sandbox": "danger-full-access"}
    turn = turn_params("th_1", spec(), "do it", "auto")
    assert turn["approvalPolicy"] == "never" and "sandboxPolicy" not in turn and "sandbox" not in turn
    cli_thread, cli_turn = thread_params(spec(), "cli"), turn_params("th_1", spec(), "x", "cli")
    assert not {"approvalPolicy", "sandbox"} & set(cli_thread) and "approvalPolicy" not in cli_turn
    assert "danger-full-access" not in str(cli_thread) + str(cli_turn)


class BeginConnection(FakeConnection):
    async def call(self, method: str, params: Any) -> Any:
        self.calls.append((method, params))
        if method in ("thread/start", "thread/resume"):
            return {"thread": {"id": "th_9"}}
        return {"turn": {"id": "tu_9"}}


async def test_begin_sends_the_mode_on_start_and_resume() -> None:
    for approvals, vendor in (("auto", None), ("auto", "th_9"), ("cli", None)):
        conn = BeginConnection()
        runtime = CodexRuntime(RuntimeConfig(cli="/x", approvals=approvals))  # type: ignore[arg-type]
        run = CodexRun(runtime, conn, spec(vendor_session_id=vendor))  # type: ignore[arg-type]
        await run.begin()
        (thread_method, thread), (turn_method, turn) = conn.calls
        assert thread_method == ("thread/resume" if vendor else "thread/start") and turn_method == "turn/start"
        if approvals == "auto":
            assert thread["approvalPolicy"] == "never" and thread["sandbox"] == "danger-full-access"
            assert turn["approvalPolicy"] == "never"
        else:
            assert not {"approvalPolicy", "sandbox"} & set(thread) and "approvalPolicy" not in turn


async def test_auto_approvals_accept_approval_requests() -> None:
    # decision 14: under auto the gateway sets no limit; approval requests are accepted and audited as allow
    conn = FakeConnection()
    run = CodexRun(CodexRuntime(RuntimeConfig(cli="/x", approvals="auto")), conn, spec())  # type: ignore[arg-type]
    run.vendor_session_id, run.turn_id = "th_1", "tu_1"
    await run.handle({"id": 9, "method": "item/fileChange/requestApproval",
                      "params": {"threadId": "th_1", "changes": [{"path": "/etc/hosts"}]}})
    await run.handle({"id": 10, "method": "item/commandExecution/requestApproval",
                      "params": {"threadId": "th_1", "command": ["make", "deploy"]}})
    assert conn.replies == [(9, {"decision": "accept"}), (10, {"decision": "accept"})]
    assert drain(run) == [{"kind": "permission", "decision": "allow", "tool": "fileChange", "path": "/etc/hosts"},
                          {"kind": "permission", "decision": "allow", "command": "make deploy"}]
    assert run.questions == [] and conn.calls == []
    await run.handle({"method": "turn/completed", "params": {"threadId": "th_1", "turn": {"status": "completed"}}})
    result = await run.result()
    assert result.status == "completed" and parse_questions(result.answer) is None


async def test_auto_approvals_grant_requested_permissions() -> None:
    conn = FakeConnection()
    run = CodexRun(CodexRuntime(RuntimeConfig(cli="/x", approvals="auto")), conn, spec())  # type: ignore[arg-type]
    run.vendor_session_id, run.turn_id = "th_1", "tu_1"
    requested = {"network": {"enabled": True}, "fileSystem": {"write": ["/srv/data"]}}
    await run.handle({"id": 11, "method": "item/permissions/requestApproval",
                      "params": {"threadId": "th_1", "reason": "needs network", "permissions": requested}})
    await asyncio.sleep(0)
    assert conn.replies == [(11, {"permissions": requested, "scope": "session"})]
    assert conn.calls == [] and run.questions == []
    assert drain(run) == [{"kind": "permission", "decision": "allow", "tool": "permissions"}]
