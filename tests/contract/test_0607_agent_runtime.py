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
def test_t0607_14_delegate_through_gateway(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key()) as client:
        job = assign(client, workdir, "delegate fake echo c")
        record = client.wait_job(job["job"])
    assert "echo: c" in record["answer"]
    rows = gateway.query("SELECT actor, action, job, root_job FROM audit WHERE actor = 'worker' AND "
                         "action = 'tool:assign'")
    assert rows and rows[0]["job"] == job["job"]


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
def test_t0607_22_claude_to_codex_live() -> None:
    """A Claude root job delegates to a Codex worker on the user's computer."""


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
    from mcp_gateway.core import worker_instructions

    for background in (True, False):
        text = worker_instructions(background).lower()
        assert "starts in its working folder" in text and "anywhere the task needs" in text
        assert "only inside" not in text and "work only" not in text
        assert QUESTION_HEADING in worker_instructions(background)
    with_bg, without = worker_instructions(True).lower(), worker_instructions(False).lower()
    assert "in the background" in with_bg and "never run" not in with_bg and "is lost" not in with_bg
    assert "until every background task has ended" in with_bg
    assert "never run a shell command in the background" in without and "foreground" in without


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
