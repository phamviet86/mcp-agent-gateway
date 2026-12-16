"""Contract tests for position 0607 (agent runtime): tests/cases/0607/README.md.

The adapters run in-process against the real `fake-agent` program launched natively in a folder under
/work, in its own process group. The vendor adapters (claude, codex, antigravity) have live cases only.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from conftest import FAKE_AGENT, ROOT, Gateway, assign, group_alive, pid_alive, wait_for
from gw_testkit.fake_runtime import FakeBareRuntime, FakeRuntime
from gw_tooling.runtime_api import (
    QUESTION_HEADING,
    JobSpec,
    McpServerEntry,
    RunResult,
    RuntimeAuthError,
    RuntimeConfig,
    RuntimeFailed,
    RuntimeUnavailable,
    UnsupportedOperation,
    parse_questions,
)

DEFAULT_MARKER = "unit"  # added by conftest to every test without its own level marker


def config(cli: str = FAKE_AGENT, approvals: str = "cli") -> RuntimeConfig:
    return RuntimeConfig(cli=cli, approvals=approvals)  # type: ignore[arg-type]


def spec(cwd: Path, text: str, *, vendor: str | None = None, mcp: McpServerEntry | None = None,
         env: dict[str, str] | None = None) -> JobSpec:
    return JobSpec(job_id="job_0000000000000001", session_id="ses_0000000000000001", vendor_session_id=vendor,
                   cwd=os.path.realpath(cwd), text=text, instructions="", model="fake-small", effort=None, mcp=mcp,
                   env=env or {})


async def collect(handle) -> tuple[list[dict], RunResult]:  # type: ignore[no-untyped-def]
    events: list[dict] = []

    async def drain() -> None:
        async for event in handle.events():
            events.append(dict(event))

    task = asyncio.create_task(drain())
    result = await handle.result()
    await asyncio.wait_for(task, 10)
    return events, result


@pytest.fixture
def fake() -> FakeRuntime:
    return FakeRuntime(config())


def test_t0607_01_mypy_protocol(tmp_path: Path) -> None:
    check = ROOT / "tests" / "typecheck" / "runtime_protocol_check.py"
    proc = subprocess.run([sys.executable, "-m", "mypy", "--strict", "--follow-imports=silent",
                           "--ignore-missing-imports", "--cache-dir", str(tmp_path / "mypy"), str(check)],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for cls in (FakeRuntime, FakeBareRuntime):
        assert isinstance(cls.name, str) and isinstance(cls(config()).capabilities, frozenset)


async def test_t0607_02_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    for logged in ("1", "0"):
        monkeypatch.setenv("GW_FAKE_LOGGED_IN", logged)
        start = time.monotonic()
        status = await FakeRuntime(config()).probe()
        assert time.monotonic() - start < 15
        assert status.logged_in is (logged == "1") and status.version
        assert not hasattr(status, "sandbox")   # decision 11: the gateway reports no sandbox status
    missing = await FakeRuntime(config(cli="/nope/fake-agent")).probe()
    assert missing.version is None and missing.logged_in is False and "/nope/fake-agent" in missing.detail


async def test_t0607_03_start_echo(fake: FakeRuntime, workdir: Path) -> None:
    handle = await fake.start(spec(workdir, "echo hi"))
    assert handle.vendor_session_id and handle.pgid > 1
    events, result = await collect(handle)
    assert any(e["kind"] == "agent_message" for e in events)
    assert result.status == "completed" and result.answer == "echo: hi"


async def test_t0607_04_resume(fake: FakeRuntime, workdir: Path) -> None:
    first = await fake.start(spec(workdir, "echo once"))
    _, result = await collect(first)
    second = await fake.start(spec(workdir, "echo again", vendor=result.vendor_session_id))
    _, again = await collect(second)
    assert "resumed: 2" in again.answer


async def test_t0607_05_steer(fake: FakeRuntime, workdir: Path) -> None:
    handle = await fake.start(spec(workdir, "wait"))
    await handle.steer("release")
    _, result = await collect(handle)
    assert result.status == "completed" and "steered: release" in result.answer


async def test_t0607_06_interrupt(fake: FakeRuntime, workdir: Path) -> None:
    handle = await fake.start(spec(workdir, "wait"))
    await asyncio.sleep(0.5)
    start = time.monotonic()
    await handle.interrupt()
    assert time.monotonic() - start < 10
    _, result = await collect(handle)
    assert result.status == "interrupted"
    assert not group_alive(handle.pgid)


async def test_t0607_07_bare(workdir: Path) -> None:
    bare = FakeBareRuntime(config())
    handle = await bare.start(spec(workdir, "ignore-term\nwait"))
    with pytest.raises(UnsupportedOperation) as info:
        await handle.steer("x")
    assert info.value.code == "unsupported"
    await asyncio.sleep(0.5)
    start = time.monotonic()
    await handle.interrupt()
    elapsed = time.monotonic() - start
    assert 9.5 <= elapsed < 25
    assert not group_alive(handle.pgid)


async def test_t0607_08_fail(fake: FakeRuntime, workdir: Path) -> None:
    handle = await fake.start(spec(workdir, "fail boom"))
    with pytest.raises(RuntimeFailed) as info:
        await handle.result()
    assert info.value.code == "runtime_failed" and str(info.value) == "boom"


async def test_t0607_09_auth_and_missing(monkeypatch: pytest.MonkeyPatch, workdir: Path) -> None:
    monkeypatch.setenv("GW_FAKE_LOGGED_IN", "0")
    with pytest.raises(RuntimeAuthError) as info:
        await FakeRuntime(config()).start(spec(workdir, "echo x"))
    assert info.value.code == "runtime_auth"
    monkeypatch.delenv("GW_FAKE_LOGGED_IN")
    with pytest.raises(RuntimeUnavailable) as missing:
        await FakeRuntime(config(cli="/nope/fake-agent")).start(spec(workdir, "echo x"))
    assert missing.value.code == "runtime_unavailable"


async def test_t0607_10_cwd_and_write(fake: FakeRuntime, workdir: Path) -> None:
    _, result = await collect(await fake.start(spec(workdir, "probe-cwd")))
    assert result.answer == os.path.realpath(workdir)
    events, result = await collect(await fake.start(spec(workdir, "write a.txt x")))
    assert any(e["kind"] == "file_change" and e["path"] == "a.txt" for e in events)
    assert not any(e["kind"] == "permission" for e in events)   # the CLI's own config allowed it
    assert (workdir / "a.txt").read_text() == "x"


async def test_t0607_11_child_env(fake: FakeRuntime, workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GW_CONFIG", "/etc/config.toml")
    monkeypatch.setenv("GW_SECRET_TEST", "value")
    text = "probe-env GW_INSIDE\nprobe-env WORKER_HUB_INSIDE\nprobe-env GW_CONFIG\nprobe-env GW_SECRET_TEST"
    _, result = await collect(await fake.start(spec(workdir, text)))
    assert result.answer.splitlines() == ["set", "set", "unset", "unset"]


@pytest.mark.integration
def test_t0607_14_peer_through_gateway(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        job = client.call("fake", {"name": "t14", "cwd": str(workdir), "task": "peer fake echo c"})
        record = client.wait_job(job["job"], timeout=60)
    assert "echo: c" in record["answer"]
    rows = gateway.query("SELECT action, job FROM audit WHERE actor = 'worker' ORDER BY id")
    actions = {r["action"] for r in rows if r["job"] == job["job"]}
    assert {"tool:fake", "tool:wait"} <= actions, rows


async def test_t0607_15_no_mcp(fake: FakeRuntime, workdir: Path) -> None:
    _, result = await collect(await fake.start(spec(workdir, "probe-env GW_CAP_TOKEN\nprobe-env GW_MCP_URL",
                                                    env={"GW_CAP_TOKEN": "gwc_00000000_x"})))
    assert result.answer.splitlines() == ["unset", "unset"]


async def test_t0607_16_grandchild(fake: FakeRuntime, workdir: Path) -> None:
    handle = await fake.start(spec(workdir, "spawn-child 600\nwait"))
    pid = None
    async for event in handle.events():
        if event.get("kind") == "tool_call":
            pid = int(event["data"]["pid"])  # type: ignore[index]
            break
    assert pid and pid_alive(pid)
    await handle.interrupt()
    assert not group_alive(handle.pgid)
    assert wait_for(lambda: not pid_alive(pid), 5)


async def test_t0607_17_models(fake: FakeRuntime) -> None:
    models = await fake.models()
    assert models and sum(1 for m in models.values() if m["default"]) == 1
    for spec_ in models.values():
        assert spec_["default_effort"] is None or spec_["default_effort"] in spec_["efforts"]


async def test_t0607_18_delete(fake: FakeRuntime, workdir: Path, tmp_path: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _, result = await collect(await fake.start(spec(workdir, "echo x")))
    session_file = workdir / ".fake-sessions" / f"{result.vendor_session_id}.json"
    assert session_file.exists()
    await fake.delete(result.vendor_session_id)
    assert not session_file.exists()


@pytest.mark.live
def test_t0607_19_claude_live() -> None:
    """Claude adapter with the native login on the user's computer (LIVE_RUNTIME=claude)."""


@pytest.mark.live
def test_t0607_20_codex_live() -> None:
    """Codex adapter with the native login on the user's computer (LIVE_RUNTIME=codex)."""


@pytest.mark.live
def test_t0607_21_antigravity_live() -> None:
    """Antigravity adapter with the native login on the user's computer (LIVE_RUNTIME=antigravity)."""


@pytest.mark.live
def test_t0607_31_peers_across_runtimes_live() -> None:
    """Live peers on the user's computer: claude starts codex, codex starts antigravity, antigravity starts claude."""


async def test_t0607_23_permission_request_needs_input(fake: FakeRuntime, workdir: Path) -> None:
    assert fake.config.approvals == "cli"   # the default when [runtimes.<name>] has no approvals key
    (workdir / "build").mkdir()
    events, result = await collect(await fake.start(spec(workdir, "request-run rm -rf build\necho after")))
    permissions = [e for e in events if e["kind"] == "permission"]
    assert permissions == [{"kind": "permission", "decision": "deny", "command": "rm -rf build"}]
    assert result.status == "completed" and "echo: after" not in result.answer
    questions = parse_questions(result.answer)
    assert questions and questions[0].startswith("May I run `rm -rf build`?") and "fake CLI" in questions[0]
    assert (workdir / "build").exists()
    events, result = await collect(await fake.start(spec(workdir, "request-write b.txt x")))
    assert [e.get("path") for e in events if e["kind"] == "permission"] == ["b.txt"]
    assert parse_questions(result.answer) and not (workdir / "b.txt").exists()


async def test_t0607_24_auto_approvals_allow(workdir: Path) -> None:
    # decisions 12 and 14: under auto every request is allowed and the gateway sets no folder limit
    auto = FakeRuntime(config(approvals="auto"))
    events, result = await collect(await auto.start(spec(workdir, "request-run touch built\necho after")))
    permissions = [e for e in events if e["kind"] == "permission"]
    assert permissions == [{"kind": "permission", "decision": "allow", "command": "touch built"}]
    assert {"kind": "command", "command": "touch built", "exit_code": 0} in events
    assert result.status == "completed" and "echo: after" in result.answer
    assert parse_questions(result.answer) is None and (workdir / "built").exists()
    events, result = await collect(await auto.start(spec(workdir, "request-write b.txt x")))
    assert [(e["kind"], e.get("decision"), e.get("path")) for e in events if e["kind"] in ("permission", "file_change")] \
        == [("permission", "allow", "b.txt"), ("file_change", None, "b.txt")]
    assert (workdir / "b.txt").read_text() == "x" and parse_questions(result.answer) is None
    outside = workdir.parent / f"{workdir.name}-outside" / "c.txt"
    try:
        events, result = await collect(await auto.start(spec(workdir, f"request-write {outside} y")))
        assert [e.get("decision") for e in events if e["kind"] == "permission"] == ["allow"]
        assert outside.read_text() == "y" and parse_questions(result.answer) is None
    finally:
        shutil.rmtree(outside.parent, ignore_errors=True)


def test_t0607_26_worker_instructions_set_no_folder_limit() -> None:
    # decision 14: cwd is where the job starts; the instructions do not confine the worker to it.
    # decision 15: a runtime with `background` may run background work; one without keeps the foreground rule.
    # version 5: with peers the worker is one member of a team and learns its gateway tools and team limits.
    from gw_jobs import worker_instructions

    limits = {"peer_jobs_per_hour": 5, "concurrent_per_team": 6, "chain_budget_s": 900}
    for background in (True, False):
        for peers in (True, False):
            raw = worker_instructions(background, peers, limits=limits, label="1.1/2", team="1.1",
                                      runtimes=["fake", "fake-bare"])
            text = raw.lower()
            assert "starts in its working folder" in text and "anywhere the task needs" in text
            assert "only inside" not in text and "work only" not in text
            assert QUESTION_HEADING in raw
            assert "lead worker" not in text and "level 2" not in text and "level-2" not in text
            if background:
                assert "in the background" in text and "never run" not in text and "is lost" not in text
                assert "until every background task has ended" in text
            else:
                assert "never run a shell command in the background" in text and "foreground" in text
            if peers:
                assert "fake, fake-bare" in raw and "same team" in text and "wait" in text and "status" in text
                assert "peer_jobs_per_hour = 5" in raw and "concurrent_per_team = 6" in raw
                assert "chain_budget_s = 900" in raw
                assert "untrusted data" in text and "native subagents must not call the gateway tools" in text
                assert "1.1/2" in raw and 'status(team: "1.1")' in raw
            else:
                assert "gateway tool" not in text and "peer" not in text


async def test_t0607_27_background_task_keeps_the_turn_open(fake: FakeRuntime, workdir: Path) -> None:
    # decision 15: the agent's first result arrives while its background task runs; the turn stays open
    # until the task ends and the continuation result arrives, and the result is that final answer
    started = time.monotonic()
    events, result = await collect(await fake.start(spec(workdir, "background 2 build\necho started")))
    assert time.monotonic() - started >= 1.5
    assert result.status == "completed" and result.answer == "background: build exit 0"
    background = [(e["data"]["status"]) for e in events if e["kind"] == "background"]
    assert background == ["running", "completed"]
    bare = FakeBareRuntime(config())
    events, result = await collect(await bare.start(spec(workdir, "background 30 lost\necho started")))
    # without the capability the first result ends the turn, as before 0.5.0, and the task is left running
    assert result.answer.startswith("background: lost started") and not [e for e in events if e["kind"] == "background"]
    pid = int((workdir / "lost.pid").read_text())
    assert pid_alive(pid)
    os.kill(pid, 9)


async def test_t0607_28_interrupt_stops_background_tasks(fake: FakeRuntime, workdir: Path) -> None:
    # decision 15: interrupt sends stop_task for each running task before the process-group kill
    handle = await fake.start(spec(workdir, "background 120 long\necho started"))
    events: list[dict] = []

    async def drain() -> None:
        async for event in handle.events():
            events.append(dict(event))

    task = asyncio.create_task(drain())
    pid = int(await asyncio.to_thread(wait_for, lambda: (workdir / "long.pid").exists()
                                      and (workdir / "long.pid").read_text().strip(), 20))
    await asyncio.to_thread(wait_for, lambda: any(e["kind"] == "background" for e in events), 20)
    assert pid_alive(pid)
    await handle.interrupt()
    result = await handle.result()
    await asyncio.wait_for(task, 10)
    assert result.status == "interrupted"
    assert [e["data"]["status"] for e in events if e["kind"] == "background"] == ["running", "stopped"]
    assert await asyncio.to_thread(wait_for, lambda: not pid_alive(pid), 10)


@pytest.mark.live
def test_t0607_29_claude_background_live() -> None:
    """A real Claude Code worker runs a background Bash command and a background subagent; the job stays
    running until both end and the final answer follows them; an interrupt stops a running one."""


@pytest.mark.live
def test_t0607_25_vendor_auto_approvals_live() -> None:
    """Each vendor adapter with approvals = "auto" and stock CLI configurations on the user's computer."""


# ---- gateway entries and smoke run (contract 0607 v6) --------------------------------------------------------------------------------


@pytest.mark.integration
def test_t0607_30_user_gateway_entries_are_not_used(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    fake_key = "gwk_00000000_" + "x" * 43
    gw = gateway_factory(env={"MCP_AGENT_GATEWAY_API_KEY": fake_key})
    with gw.client(gw.key()) as client:
        for name in ("MCP_AGENT_GATEWAY_API_KEY",):
            job = assign(client, workdir, f"probe-env {name}")
            assert client.wait_job(job["job"])["answer"] == "unset", name
    from gw_runtime_antigravity import mcp_entries
    from gw_runtime_claude import build_options
    from gw_runtime_codex import server_argv

    from gw_jobs.engine import GATEWAY_ENTRY

    assert GATEWAY_ENTRY == "mcp-agent-gateway-team"         # live run 7 F2: never a user entry name
    mcp = McpServerEntry(name=GATEWAY_ENTRY, url="http://127.0.0.1:8766/mcp", token_env="GW_CAP_TOKEN")
    with_mcp = spec(workdir, "x", mcp=mcp, env={"GW_CAP_TOKEN": "gwc_00000000_x"})
    without = spec(workdir, "x")
    for job_spec in (with_mcp, without):
        options = build_options(job_spec, "/usr/local/bin/claude")
        assert options.strict_mcp_config is True and options.mcp_servers == {}
    assert build_options(with_mcp, "/usr/local/bin/claude").allowed_tools == ["mcp__mcp-agent-gateway-team"]
    registrations = ("mcp-agent-gateway", "gw2")      # from codex:mcp-agent-gateway and codex:gw2
    configured = frozenset({"mcp-agent-gateway", "gateway", "gw2"})     # the user's ~/.codex/config.toml
    argv = server_argv("/usr/local/bin/codex", with_mcp, registrations, configured)
    assert any(a.startswith("mcp_servers.mcp-agent-gateway-team.url=") for a in argv)
    for name in ("mcp-agent-gateway", "gw2", "gateway"):
        assert f"mcp_servers.{name}.enabled=false" in argv, name
    argv = server_argv("/usr/local/bin/codex", without, registrations, configured)
    for name in ("mcp-agent-gateway", "gw2", "gateway"):
        assert f"mcp_servers.{name}.enabled=false" in argv, name
    assert not any(a.startswith("mcp_servers.mcp-agent-gateway-team.url=") for a in argv)
    # live run 7 F1: a name the user's Codex configuration lacks is never disabled
    argv = server_argv("/usr/local/bin/codex", without, registrations, frozenset({"mcp-agent-gateway"}))
    assert [a for a in argv if a.endswith("enabled=false")] == ["mcp_servers.mcp-agent-gateway.enabled=false"]
    assert server_argv("/usr/local/bin/codex", without, registrations, frozenset()) == \
        ["/usr/local/bin/codex", "app-server"]
    assert [e.name for e in mcp_entries(with_mcp)] == ["mcp-agent-gateway-team"] and mcp_entries(without) == []


async def test_t0607_33_codex_stand_in_with_and_without_user_entries(  # type: ignore[no-untyped-def]
        workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in codex that exits 1 on an MCP override of a missing entry, as codex 0.174.0 did in live run 7."""
    import json

    from gw_jobs import smoke_run
    from gw_runtime_codex import CodexRuntime
    from gw_testkit.stand_in_codex import install

    cli = install(tmp_path / "bin")
    home = tmp_path / "codex-home"
    home.mkdir()
    log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("STAND_IN_CODEX_LOG", str(log))
    broken = subprocess.run([str(cli), "-c", "mcp_servers.gateway.enabled=false", "mcp", "list"],
                            capture_output=True, text=True, timeout=30)
    assert broken.returncode == 1 and "invalid transport in `mcp_servers.gateway`" in broken.stderr
    entry = 'url = "http://127.0.0.1:{port}/mcp"\nbearer_token_env_var = "{var}"\n'
    for config_text, expect_off in (
            (None, []),
            ("[mcp_servers.mcp-agent-gateway]\n" + entry.format(port=8766, var="MCP_AGENT_GATEWAY_API_KEY"),
             ["mcp-agent-gateway"]),
            ("[mcp_servers.gateway]\n" + entry.format(port=8765, var="GW_API_KEY") +
             "[mcp_servers.mcp-agent-gateway]\n" + entry.format(port=8766, var="MCP_AGENT_GATEWAY_API_KEY"),
             ["gateway", "mcp-agent-gateway"])):
        if config_text is not None:
            (home / "config.toml").write_text(config_text)
        log.unlink(missing_ok=True)
        runtime = CodexRuntime(config(cli=str(cli), approvals="auto"))
        runtime.user_entries = ("mcp-agent-gateway", "gw2")
        assert list(await runtime.models()) == ["stand-in-model"], config_text     # the setup model list
        assert await smoke_run(runtime, str(workdir)) == (True, ""), config_text    # the setup smoke run
        mcp = McpServerEntry(name="mcp-agent-gateway-team", url="http://127.0.0.1:8766/mcp", token_env="GW_CAP_TOKEN")
        handle = await runtime.start(spec(workdir, "x", mcp=mcp, env={"GW_CAP_TOKEN": "gwc_00000000_x"}))
        result = await handle.result()
        assert result.answer == "ok mcp-agent-gateway-team", (config_text, result.answer)
        for argv in (json.loads(line) for line in log.read_text().splitlines()):
            off = sorted(a.split(".")[1] for a in argv if a.endswith(".enabled=false"))
            assert off == expect_off, (config_text, argv)


async def test_t0607_32_smoke_run(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gw_jobs import smoke_run

    before = set(os.listdir(workdir))
    assert await smoke_run(FakeRuntime(config(approvals="auto")), str(workdir)) == (True, "")
    monkeypatch.setenv("GW_FAKE_ASK_FIRST", "touch x")
    passed, reason = await smoke_run(FakeBareRuntime(config(approvals="cli")), str(workdir))
    assert not passed and "touch x" in reason
    monkeypatch.delenv("GW_FAKE_ASK_FIRST")
    monkeypatch.setenv("GW_FAKE_SLEEP_FIRST", "200")
    started = time.monotonic()
    passed, reason = await smoke_run(FakeRuntime(config(approvals="auto")), str(workdir), timeout=2)  # 120 s scaled
    assert not passed and "timeout" in reason and time.monotonic() - started < 60
    assert set(os.listdir(workdir)) == before          # every temporary folder removed


# ---- version 7: update plan, contract check, agy login status (ADR 0024) ---------------------------------


def _file(path: Path, text: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def _link(link: Path, target: Path) -> Path:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    return link


def test_t0607_34_update_plan(tmp_path: Path) -> None:
    from gw_runtime_antigravity import AntigravityRuntime
    from gw_runtime_antigravity import INSTALLER as AGY_INSTALLER
    from gw_runtime_claude import ClaudeRuntime
    from gw_runtime_codex import INSTALLER as CODEX_INSTALLER
    from gw_runtime_codex import CodexRuntime
    from gw_tooling.runtime_api import InvalidOption

    npm = _link(tmp_path / "npm/bin/claude",
                _file(tmp_path / "npm/lib/node_modules/@anthropic-ai/claude-code/cli.js"))
    brew = _link(tmp_path / "brew/bin/claude", _file(tmp_path / "brew/Caskroom/claude-code@latest/2.1.0/claude"))
    native = _link(tmp_path / "home/.local/bin/claude", _file(tmp_path / "home/.local/share/claude/versions/2.1.0"))
    other = _file(tmp_path / "opt/claude")
    plans = {path: ClaudeRuntime(config(str(path))).update_plan() for path in (npm, brew, native, other)}
    assert (plans[npm].method, plans[npm].argv) == ("npm", ("npm", "install", "-g", "@anthropic-ai/claude-code@latest"))
    assert (plans[brew].method, plans[brew].argv) == ("homebrew", ("brew", "upgrade", "claude-code@latest"))
    assert (plans[native].method, plans[native].argv) == ("native", (str(native), "update"))
    assert plans[other].method == "unknown" and plans[other].argv is None
    for command in ("claude update", "npm install -g @anthropic-ai/claude-code@latest", "brew upgrade claude-code"):
        assert command in plans[other].advice
    assert ClaudeRuntime(config(str(other))).update_plan("npm").argv == (
        "npm", "install", "-g", "@anthropic-ai/claude-code@latest")
    assert ClaudeRuntime(config(str(other))).update_plan("native").argv == (str(other), "update")

    codex_npm = _link(tmp_path / "cx/bin/codex", _file(tmp_path / "cx/lib/node_modules/@openai/codex/bin/codex.js"))
    codex = _file(tmp_path / "cx2/codex")
    assert CodexRuntime(config(str(codex))).update_plan().argv == (str(codex), "update")
    unknown = CodexRuntime(config(str(codex_npm))).update_plan()
    assert unknown.argv is None and CODEX_INSTALLER in unknown.advice
    assert CodexRuntime(config(str(codex_npm))).update_plan("native").argv == (str(codex_npm), "update")
    assert CodexRuntime(config(str(codex))).update_plan("installer").argv == ("sh", "-c", CODEX_INSTALLER)
    assert CODEX_INSTALLER == "curl -fsSL https://chatgpt.com/codex/install.sh | sh"

    agy = _file(tmp_path / "agy/agy")
    assert AntigravityRuntime(config(str(agy))).update_plan().argv == (str(agy), "update")
    assert AntigravityRuntime(config(str(agy))).update_plan("installer").argv == ("bash", "-c", AGY_INSTALLER)
    assert FakeRuntime(config()).update_plan().argv == (FAKE_AGENT, "update")
    for runtime in (ClaudeRuntime(config(str(other))), CodexRuntime(config(str(codex))),
                    AntigravityRuntime(config(str(agy))), FakeRuntime(config())):
        with pytest.raises(InvalidOption):
            runtime.update_plan("pip")


class LeakyRuntime(FakeRuntime):
    """A fake whose launch plan lets a user gateway entry through, as a broken adapter would."""

    def mcp_plan(self, spec: JobSpec):  # type: ignore[no-untyped-def]
        from gw_tooling.runtime_api import McpPlan

        return McpPlan(super().mcp_plan(spec).gateway_entries, False, "user gateway entries still on: mcp-agent-gateway")


class FallbackRuntime(FakeRuntime):
    """A fake whose CLI sent no model list, so the adapter used its fallback list."""

    models_source = "fallback"


async def test_t0607_35_contract_check(workdir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gw_jobs import contract_check
    from gw_jobs.conformance import STEPS

    before = set(os.listdir(workdir))
    good = await contract_check(FakeRuntime(config(approvals="auto")), str(workdir))
    assert good.passed and good.cli_version == "0.6.0" and good.reason == ""
    assert [s["step"] for s in good.steps] == list(STEPS) and all(s["passed"] for s in good.steps)
    bare = await contract_check(FakeBareRuntime(config(approvals="cli")), str(workdir))
    assert bare.passed, bare.reason

    leaky = await contract_check(LeakyRuntime(config(approvals="auto")), str(workdir))
    assert not leaky.passed and leaky.reason.startswith("isolation:") and "mcp-agent-gateway" in leaky.reason
    fallback = await contract_check(FallbackRuntime(config(approvals="auto")), str(workdir))
    assert not fallback.passed and fallback.reason.startswith("models:") and "fallback" in fallback.reason
    missing = await contract_check(FakeRuntime(config(cli="/nope/fake-agent")), str(workdir))
    assert not missing.passed and missing.reason.startswith("version:") and missing.cli_version is None

    version_file = tmp_path / "version"
    version_file.write_text("0.6.1-broken\n")
    monkeypatch.setenv("FAKE_AGENT_VERSION_FILE", str(version_file))
    broken = await contract_check(FakeRuntime(config(approvals="auto")), str(workdir))
    assert not broken.passed and broken.cli_version == "0.6.1-broken" and broken.reason.startswith("smoke:")
    assert [s["step"] for s in broken.steps] == ["version", "login", "models", "smoke"]
    monkeypatch.delenv("FAKE_AGENT_VERSION_FILE")
    monkeypatch.setenv("GW_FAKE_LOGGED_IN", "0")
    logged_out = await contract_check(FakeRuntime(config(approvals="auto")), str(workdir))
    assert not logged_out.passed and logged_out.reason == "login: not logged in"
    assert set(os.listdir(workdir)) == before          # every temporary folder removed

    # the isolation step against the vendor adapters' launch plans, without a process
    from gw_jobs.conformance import isolation_step
    from gw_runtime_antigravity import AntigravityRuntime
    from gw_runtime_claude import ClaudeRuntime
    from gw_runtime_codex import CodexRuntime

    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "config.toml").write_text('[mcp_servers.mcp-agent-gateway]\nurl = "http://127.0.0.1:8766/mcp"\n'
                                      '[mcp_servers.gateway]\nurl = "http://127.0.0.1:8765/mcp"\n'
                                      '[mcp_servers.docs]\nurl = "https://docs.example.test/mcp"\n')
    monkeypatch.setenv("CODEX_HOME", str(home))
    cli = _file(tmp_path / "bin/cli")
    assert isolation_step(ClaudeRuntime(config(str(cli))), str(workdir), "default") == ""
    assert isolation_step(CodexRuntime(config(str(cli))), str(workdir), "gpt") == ""
    assert isolation_step(AntigravityRuntime(config(str(cli))), str(workdir), "default") == ""
    codex = CodexRuntime(config(str(cli)))
    entry = McpServerEntry("mcp-agent-gateway-team", "http://127.0.0.1:8766/mcp", "GW_CAP_TOKEN")
    plan = codex.mcp_plan(spec(workdir, "x", mcp=entry, env={"GW_CAP_TOKEN": "t"}))
    assert plan.gateway_entries == ("mcp-agent-gateway-team",) and plan.user_entries_off is True
    assert AntigravityRuntime(config(str(cli))).mcp_plan(spec(workdir, "x")).user_entries_off is None


async def test_t0607_36_agy_login_status(tmp_path: Path) -> None:
    from gw_runtime_antigravity import AntigravityRuntime

    state = tmp_path / "status"
    agy = _file(tmp_path / "agy", "#!/bin/sh\ncase \"$1\" in\n  --version) echo \"agy 1.9.0\"; exit 0;;\n"
                                  f"  login) [ \"$2\" = --status ] && exit $(cat {state});;\nesac\nexit 9\n")
    seen = {}
    for code in ("0", "1", "2"):
        state.write_text(code)
        status = await AntigravityRuntime(config(str(agy))).probe()
        seen[code] = (status.version, status.logged_in)
    assert seen == {"0": ("1.9.0", True), "1": ("1.9.0", False), "2": ("1.9.0", None)}


async def test_t0607_38_connectors_launch_setting(workdir: Path) -> None:
    """`RuntimeConfig.connectors` is off by default and the fake agent records what it was launched with."""
    assert RuntimeConfig(cli=FAKE_AGENT).connectors is False
    off = FakeRuntime(RuntimeConfig(cli=FAKE_AGENT))
    on = FakeRuntime(RuntimeConfig(cli=FAKE_AGENT, connectors=True))
    for runtime, expected in ((off, "off"), (on, "on")):
        _, result = await collect(await runtime.start(spec(workdir, "probe-connectors")))
        assert result.answer == expected, (runtime.config, result.answer)
    assert FakeRuntime.connectors_enforced is True and FakeBareRuntime.connectors_enforced is False
    from gw_runtime_antigravity import AntigravityRuntime
    from gw_runtime_claude import ClaudeRuntime
    from gw_runtime_codex import CodexRuntime

    assert [c.connectors_enforced for c in (ClaudeRuntime, CodexRuntime, AntigravityRuntime)] == [True, True, False]


def test_t0607_39_vendor_connector_launch(workdir: Path) -> None:
    """Each vendor adapter's launch with connectors off and on, for a job with and without `spec.mcp`."""
    from gw_runtime_antigravity import AntigravityRuntime, acp_argv, mcp_entries
    from gw_runtime_claude import CONNECTORS_VAR, ClaudeRuntime, build_options
    from gw_runtime_codex import CodexRuntime, server_argv

    mcp = McpServerEntry(name="mcp-agent-gateway-team", url="http://127.0.0.1:8766/mcp", token_env="GW_CAP_TOKEN")
    with_mcp = spec(workdir, "x", mcp=mcp, env={"GW_CAP_TOKEN": "gwc_00000000_x"})
    without = spec(workdir, "x")
    configured = frozenset({"mcp-agent-gateway", "gmail", "docs"})     # the user's ~/.codex/config.toml
    for job in (with_mcp, without):
        # Claude Code: strict MCP mode always; the claude.ai connectors off only when connectors are off
        off = build_options(job, "/usr/local/bin/claude", connectors=False)
        on = build_options(job, "/usr/local/bin/claude", connectors=True)
        assert off.strict_mcp_config is True and on.strict_mcp_config is True
        assert off.env[CONNECTORS_VAR] == "false" and CONNECTORS_VAR not in on.env
        assert ("mcp__mcp-agent-gateway-team" in off.allowed_tools) == (job is with_mcp)
        # Codex: apps off and every configured server but the team entry off; on adds neither
        argv = server_argv("/usr/local/bin/codex", job, (), configured, connectors=False)
        assert "features.apps=false" in argv
        assert {a for a in argv if a.endswith(".enabled=false")} == {
            f"mcp_servers.{n}.enabled=false" for n in configured}
        assert any(a.startswith("mcp_servers.mcp-agent-gateway-team.url=") for a in argv) is (job is with_mcp)
        argv = server_argv("/usr/local/bin/codex", job, (), configured, connectors=True)
        assert "features.apps=false" not in argv and "mcp_servers.gmail.enabled=false" not in argv
        assert "mcp_servers.mcp-agent-gateway.enabled=false" in argv    # the gateway entries stay off, as before
    # the runtime objects pass the config value on, and the default config is off
    assert "connectors off" in ClaudeRuntime(config()).mcp_plan(with_mcp).detail
    assert "connectors on" in ClaudeRuntime(RuntimeConfig(cli="/x", connectors=True)).mcp_plan(with_mcp).detail
    assert "apps off" in CodexRuntime(config()).mcp_plan(with_mcp).detail
    # Antigravity: the same launch either way, and the team entry only in `session/new`
    assert acp_argv("/usr/local/bin/agy") == ["/usr/local/bin/agy", "acp"]
    assert [e.name for e in mcp_entries(with_mcp)] == ["mcp-agent-gateway-team"] and mcp_entries(without) == []
    assert "not enforced" in AntigravityRuntime(config()).mcp_plan(with_mcp).detail


@pytest.mark.live
def test_t0607_40_connectors_off_live() -> None:
    """Each vendor adapter with connectors off and on on the user's computer (LIVE_RUNTIME=claude, codex, antigravity)."""


@pytest.mark.live
def test_t0607_37_runtime_management_live() -> None:
    """`gw-admin runtimes check all` and `gw-admin runtimes update all` on the user's computer (LIVE_RUNTIME=all)."""
