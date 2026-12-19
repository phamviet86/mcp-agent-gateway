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
    configured_servers,
    item_event,
    parse_login_status,
    parse_models,
    server_argv,
    thread_params,
    turn_params,
)
from gw_tooling.runtime_api import (
    TEAM_ENTRY,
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
            "mcp": McpServerEntry(TEAM_ENTRY, "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN"), "env": {}}
    base.update(kw)
    return JobSpec(**base)


def test_server_argv_and_delegation_flag() -> None:
    argv = server_argv("/usr/bin/codex", spec())
    assert argv[:2] == ["/usr/bin/codex", "app-server"]
    assert ("-c" in argv) is DELEGATION
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert "delegate" not in CodexRuntime(RuntimeConfig(cli="/x")).capabilities or DELEGATION


def test_user_gateway_entries_are_turned_off_only_when_configured() -> None:
    # contract 0607 version 6 (T0607-30, live run 7 F1 and F2): the worker's own entry is mcp-agent-gateway-team;
    # the user's gateway entries are disabled only when the user's Codex configuration holds them
    configured = frozenset({"mcp-agent-gateway", "gateway", "gw2", "docs"})
    argv = server_argv("/usr/bin/codex", spec(), ("mcp-agent-gateway", "gw2"), configured)
    assert 'mcp_servers.mcp-agent-gateway-team.url="http://127.0.0.1:8765/mcp"' in argv
    assert 'mcp_servers.mcp-agent-gateway-team.bearer_token_env_var="GW_CAP_TOKEN"' in argv
    for name in ("mcp-agent-gateway", "gateway", "gw2"):
        assert f"mcp_servers.{name}.enabled=false" in argv, name
    assert "mcp_servers.docs.enabled=false" not in argv        # not a gateway entry
    assert "mcp_servers.mcp-agent-gateway-team.enabled=false" not in argv
    bare = server_argv("/usr/bin/codex", spec(mcp=None), ("gw2",), configured)
    assert {"mcp_servers.mcp-agent-gateway.enabled=false", "mcp_servers.gateway.enabled=false",
            "mcp_servers.gw2.enabled=false"} <= set(bare)
    assert not any("url=" in part for part in bare)
    # F1: nothing configured, nothing disabled; a recorded name the configuration lacks is never named
    assert server_argv("/usr/bin/codex", None) == ["/usr/bin/codex", "app-server"]
    assert server_argv("/usr/bin/codex", spec(mcp=None), ("gw2",)) == ["/usr/bin/codex", "app-server"]
    only_new = server_argv("/usr/bin/codex", spec(), ("mcp-agent-gateway",), frozenset({"mcp-agent-gateway"}))
    assert "mcp_servers.gateway.enabled=false" not in only_new
    assert "mcp_servers.mcp-agent-gateway.enabled=false" in only_new
    team = server_argv("/usr/bin/codex", spec(mcp=None), (), frozenset({TEAM_ENTRY}))
    assert f"mcp_servers.{TEAM_ENTRY}.enabled=false" in team
    weird = frozenset({"bad name"})
    assert not any("bad name" in part for part in server_argv("/usr/bin/codex", spec(), ("bad name",), weird))


def test_configured_servers_reads_codex_home(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert configured_servers({"CODEX_HOME": str(tmp_path)}) == frozenset()          # no file
    (tmp_path / "config.toml").write_text('model = "x"\n[mcp_servers.mcp-agent-gateway]\nurl = "http://h/mcp"\n'
                                          '[mcp_servers.docs]\ncommand = "docs-mcp"\n')
    assert configured_servers({"CODEX_HOME": str(tmp_path)}) == {"mcp-agent-gateway", "docs"}
    (tmp_path / "config.toml").write_text("not = [valid")
    assert configured_servers({"CODEX_HOME": str(tmp_path)}) == frozenset()          # codex reports it itself
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text('[mcp_servers.gateway]\nurl = "http://h/mcp"\n')
    monkeypatch.setenv("HOME", str(home))
    assert configured_servers({}) == {"gateway"}                                      # default ~/.codex


async def test_stand_in_codex_fails_on_a_missing_entry_and_the_adapter_avoids_it(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # live run 7 F1: `codex -c 'mcp_servers.gateway.enabled=false' ...` exits 1 without a `gateway` entry
    import json
    import subprocess

    from gw_testkit.stand_in_codex import install

    cli = install(tmp_path / "bin")
    home = tmp_path / "codex-home"
    home.mkdir()
    log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("STAND_IN_CODEX_LOG", str(log))
    old = subprocess.run([str(cli), "-c", "mcp_servers.gateway.enabled=false", "mcp", "list"],
                         capture_output=True, text=True, timeout=30)
    assert old.returncode == 1 and "invalid transport in `mcp_servers.gateway`" in old.stderr
    runtime = CodexRuntime(RuntimeConfig(cli=str(cli)))
    runtime.user_entries = ("mcp-agent-gateway", "gw2")
    assert list(await runtime.models()) == ["stand-in-model"]          # no config file: nothing disabled
    (home / "config.toml").write_text('[mcp_servers.mcp-agent-gateway]\nurl = "http://127.0.0.1:8766/mcp"\n'
                                      'bearer_token_env_var = "MCP_AGENT_GATEWAY_API_KEY"\n')
    assert list(await runtime.models()) == ["stand-in-model"]
    run = await runtime.start(spec(cwd=str(tmp_path), env={"GW_CAP_TOKEN": "gwc_00000000_x"}))
    result = await run.result()
    assert result.status == "completed" and result.answer == f"ok {TEAM_ENTRY}"   # user entry off, team entry on
    argvs = [json.loads(line) for line in log.read_text().splitlines()]
    assert all("mcp_servers.gateway.enabled=false" not in argv for argv in argvs[1:])
    assert "mcp_servers.gw2.enabled=false" not in argvs[-1]
    assert "mcp_servers.mcp-agent-gateway.enabled=false" in argvs[-1]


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
    assert f'mcp_servers.{TEAM_ENTRY}.default_tools_approval_mode="approve"' in argv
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


def test_update_plan_and_mcp_plan(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """Contract 0607 version 7: `codex update`, the installer fallback, and the gateway entries of a job."""
    from gw_runtime_codex import INSTALLER, mcp_plan, update_plan
    from gw_tooling.runtime_api import InvalidOption, JobSpec, McpServerEntry

    assert update_plan("/usr/local/bin/codex").argv == ("/usr/local/bin/codex", "update")
    assert update_plan("/x/lib/node_modules/@openai/codex/bin/codex.js").argv is None
    assert update_plan("/usr/local/bin/codex", "installer").argv == ("sh", "-c", INSTALLER)
    with pytest.raises(InvalidOption):
        update_plan("/usr/local/bin/codex", "npm")
    (tmp_path / "config.toml").write_text('[mcp_servers.mcp-agent-gateway]\nurl = "http://127.0.0.1:8766/mcp"\n'
                                          '[mcp_servers.gw2]\nurl = "http://127.0.0.1:8767/mcp"\n')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    entry = McpServerEntry("mcp-agent-gateway-team", "http://127.0.0.1:8766/mcp", "GW_CAP_TOKEN")
    job = JobSpec("job_1", "ses_1", None, str(tmp_path), "x", "", "gpt", None, entry, {"GW_CAP_TOKEN": "t"})
    plan = mcp_plan("/usr/local/bin/codex", job, ["gw2"])
    assert plan.gateway_entries == ("mcp-agent-gateway-team",) and plan.user_entries_off is True
    assert "gw2" in plan.detail or plan.detail == "user gateway entries off"


CONFIGURED = frozenset({"mcp-agent-gateway", "gmail", "docs", "bad name"})


@pytest.mark.parametrize("with_mcp", [True, False])
def test_connectors_off_disables_apps_and_every_user_server(with_mcp: bool) -> None:
    """Connectors off: `features.apps=false` and `enabled=false` on each configured server but the team entry."""
    job = spec() if with_mcp else spec(mcp=None)
    argv = server_argv("/usr/bin/codex", job, (), CONFIGURED, connectors=False)
    overrides = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "-c"]
    assert "features.apps=false" in overrides
    off = {o for o in overrides if o.endswith(".enabled=false")}
    assert off == {f"mcp_servers.{n}.enabled=false" for n in ("mcp-agent-gateway", "gmail", "docs")}
    assert any(o.startswith(f"mcp_servers.{TEAM_ENTRY}.url=") for o in overrides) is with_mcp
    assert not any("bad name" in part for part in argv)


def test_connectors_on_adds_no_override() -> None:
    """Connectors on is the launch of before the key: only the gateway entries are off, no `features.apps`."""
    on = server_argv("/usr/bin/codex", spec(), (), CONFIGURED, connectors=True)
    assert "features.apps=false" not in on and "mcp_servers.gmail.enabled=false" not in on
    assert on == server_argv("/usr/bin/codex", spec(), (), CONFIGURED)
    assert "mcp_servers.mcp-agent-gateway.enabled=false" in on


def test_connectors_follow_the_runtime_config(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from gw_runtime_codex import mcp_plan

    (tmp_path / "config.toml").write_text('[mcp_servers.gmail]\nurl = "https://x/mcp"\n')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert RuntimeConfig(cli="/x").connectors is False and CodexRuntime.connectors_enforced is True
    off = CodexRuntime(RuntimeConfig(cli="/usr/bin/codex")).mcp_plan(spec(env={"GW_CAP_TOKEN": "t"}))
    on = CodexRuntime(RuntimeConfig(cli="/usr/bin/codex", connectors=True)).mcp_plan(spec(env={"GW_CAP_TOKEN": "t"}))
    assert "apps off" in off.detail and "user MCP servers off" in off.detail and "apps off" not in on.detail
    assert mcp_plan("/usr/bin/codex", spec(), (), connectors=False).gateway_entries == (TEAM_ENTRY,)


def test_usage_optional_fields_and_reset_count():
    from gw_runtime_codex import parse_usage

    report = parse_usage({"rateLimits": {"primary": {"usedPercent": 1, "windowDurationMins": 10080},
                                         "secondary": None, "credits": None},
                          "rateLimitResetCredits": {"availableCount": 0, "credits": [{"id": "private"}]}})
    assert report == {"windows": [{"label": "primary", "percent_left": 99, "resets_at": None,
                                   "window_minutes": 10080}], "credits": {"available_reset_credits": 0}}
    with pytest.raises(ValueError):
        parse_usage({"rateLimits": {}})
