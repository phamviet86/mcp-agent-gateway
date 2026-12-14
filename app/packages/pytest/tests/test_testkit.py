"""Unit tests of gw_testkit (contract 0701): case-id parsing and the fake-agent program."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from gw_testkit.case_ids import case_of, compare, load_cases

pytestmark = pytest.mark.unit


def test_case_ids(tmp_path: Path) -> None:
    (tmp_path / "0602").mkdir()
    (tmp_path / "0602" / "README.md").write_text(
        "| Id | Checks | Pass condition | Level |\n| --- | --- | --- | --- |\n"
        "| T0602-01 | a | b | real-local |\n| T0602-02 | a | b | simulated |\n| T0602-03 | a | b | not-tested-for-real |\n"
        "| T0602-04 | a | b | retired |\n")
    cases = load_cases(tmp_path)
    assert cases == {"T0602-01": "real-local", "T0602-02": "simulated", "T0602-03": "not-tested-for-real",
                     "T0602-04": "retired"}
    assert case_of("test_t0602_01_assign[2026-07-28]") == "T0602-01" and case_of("test_helper") is None
    missing, unknown, duplicated = compare(cases, {"test_t0602_01_a[x]", "test_t0602_01_a[y]", "test_t0602_09_b",
                                                   "test_other"})
    assert missing == ["T0602-02"] and unknown == ["test_other", "test_t0602_09_b"] and duplicated == []
    assert compare(cases, {"test_t0602_01_a", "test_t0602_01_b", "test_t0602_02_c"})[2] == ["T0602-01"]


def run_agent(cwd: Path, text: str, home: Path) -> list[dict]:
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": text, "resume": None,
            "capabilities": ["steer", "interrupt", "resume"]}
    proc = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent"], input=json.dumps(turn) + "\n",
                          cwd=cwd, capture_output=True, text=True, timeout=30, env={"HOME": str(home), "PATH": "/bin"})
    return [json.loads(line) for line in proc.stdout.splitlines()]


def test_fake_agent_echo_and_version(tmp_path: Path) -> None:
    messages = run_agent(tmp_path, "echo hi", tmp_path)
    assert messages[0]["type"] == "started" and messages[-1] == {
        "type": "result", "status": "completed", "answer": "echo: hi", "usage": {"input_tokens": 1, "output_tokens": 1}}
    assert (tmp_path / ".fake-sessions" / f"{messages[0]['vendor_session_id']}.json").exists()
    version = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent", "--version"], capture_output=True,
                             text=True, timeout=30)
    assert version.stdout.strip() == "fake-agent 0.4.0"


def test_fake_agent_fail(tmp_path: Path) -> None:
    assert run_agent(tmp_path, "fail boom", tmp_path)[-1] == {"type": "error", "code": "runtime_failed",
                                                              "message": "boom"}


def test_fake_agent_runs_without_asking_and_requests_when_told(tmp_path: Path) -> None:
    messages = run_agent(tmp_path, "write a.txt x", tmp_path)
    assert not [m for m in messages if m["type"] == "permission_request"]
    assert (tmp_path / "a.txt").read_text() == "x" and messages[-1]["status"] == "completed"
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": "request-run make\necho after",
            "resume": None, "capabilities": []}
    stdin = json.dumps(turn) + "\n" + json.dumps({"type": "permission_response", "id": 1, "decision": "cancel"}) + "\n"
    proc = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent"], input=stdin, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30, env={"HOME": str(tmp_path), "PATH": "/bin"})
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert {"type": "permission_request", "id": 1, "command": "make"} in out
    assert out[-1]["answer"] == "request-run: make not approved"


async def test_fake_runtime_honours_the_approvals_mode(tmp_path: Path) -> None:
    # decisions 11 and 12: cli -> declined into a question; auto -> allowed and the action proceeds
    import os

    from gw_testkit.fake_runtime import FakeRuntime
    from gw_tooling.runtime_api import JobSpec, RuntimeConfig, parse_questions

    agent = Path(sys.executable).parent / "fake-agent"
    if not agent.exists():
        pytest.skip("fake-agent script not installed")
    results = {}
    for mode in ("cli", "auto"):
        cwd = tmp_path / mode
        cwd.mkdir()
        runtime = FakeRuntime(RuntimeConfig(cli=str(agent), approvals=mode))  # type: ignore[arg-type]
        spec = JobSpec(job_id="job_1", session_id="ses_1", vendor_session_id=None, cwd=os.path.realpath(cwd),
                       text="request-write b.txt x\necho after", instructions="", model="fake-small", effort=None,
                       mcp=None)
        handle = await runtime.start(spec)
        events = [dict(e) async for e in handle.events()]
        results[mode] = (events, await handle.result(), (cwd / "b.txt").exists())
    events, result, written = results["cli"]
    assert [e["decision"] for e in events if e["kind"] == "permission"] == ["deny"]
    assert not written and parse_questions(result.answer) and "echo: after" not in result.answer
    events, result, written = results["auto"]
    assert [e["decision"] for e in events if e["kind"] == "permission"] == ["allow"]
    assert written and "echo: after" in result.answer and parse_questions(result.answer) is None
