"""Unit tests of gw_testkit (contract 0701): case-id parsing and the fake-agent program."""

from __future__ import annotations

import json
import os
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
    assert compare(cases, {"test_t0602_04_retired"})[1] == ["test_t0602_04_retired"]
    assert compare(cases, {"test_t0602_01_a", "test_t0602_01_b", "test_t0602_02_c"})[2] == ["T0602-01"]


def agent_env(home: Path) -> dict[str, str]:
    """A bare environment; PYTHONPATH is kept so a dev loop that mounts the sources runs them."""
    env = {"HOME": str(home), "PATH": "/bin"}
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    return env


def run_agent(cwd: Path, text: str, home: Path) -> list[dict]:
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": text, "resume": None,
            "capabilities": ["steer", "interrupt", "resume"]}
    proc = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent"], input=json.dumps(turn) + "\n",
                          cwd=cwd, capture_output=True, text=True, timeout=30, env=agent_env(home))
    return [json.loads(line) for line in proc.stdout.splitlines()]


def test_fake_agent_echo_and_version(tmp_path: Path) -> None:
    messages = run_agent(tmp_path, "echo hi", tmp_path)
    assert messages[0]["type"] == "started" and messages[-1] == {
        "type": "result", "status": "completed", "answer": "echo: hi", "usage": {"input_tokens": 1, "output_tokens": 1}}
    assert (tmp_path / ".fake-sessions" / f"{messages[0]['vendor_session_id']}.json").exists()
    version = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent", "--version"], capture_output=True,
                             text=True, timeout=30)
    assert version.stdout.strip() == "fake-agent 0.6.0"


def test_fake_agent_background_task_ends_in_a_second_result(tmp_path: Path) -> None:
    # decision 15: the first result arrives while the task runs; a continuation result follows its end
    proc = subprocess.Popen([sys.executable, "-m", "gw_testkit.fake_agent"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, cwd=tmp_path, text=True, env=agent_env(tmp_path))
    assert proc.stdin and proc.stdout
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": "background 1 build\necho started",
            "resume": None, "capabilities": []}
    proc.stdin.write(json.dumps(turn) + "\n")
    proc.stdin.flush()   # stdin stays open: an adapter that closes it is gone, and the agent stops waiting
    messages = []
    for line in proc.stdout:
        messages.append(json.loads(line))
        if messages[-1]["type"] == "result" and messages[-1]["answer"].startswith("background: build exit"):
            break
    proc.stdin.close()
    assert proc.wait(timeout=30) == 0
    kinds = [m["type"] for m in messages if m["type"] in ("task_started", "task_notification", "result")]
    assert kinds == ["task_started", "result", "task_notification", "result"]
    assert [m for m in messages if m["type"] == "task_notification"][0]["status"] == "completed"
    assert messages[-1]["answer"] == "background: build exit 0"
    assert (tmp_path / "build.pid").read_text().strip().isdigit()


def test_fake_agent_stop_task_kills_the_background_task(tmp_path: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-m", "gw_testkit.fake_agent"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, cwd=tmp_path, text=True, env=agent_env(tmp_path))
    assert proc.stdin and proc.stdout
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": "background 60 long", "resume": None,
            "capabilities": []}
    proc.stdin.write(json.dumps(turn) + "\n")
    proc.stdin.flush()
    seen = []
    for line in proc.stdout:
        message = json.loads(line)
        seen.append(message)
        if message["type"] == "task_started":
            proc.stdin.write(json.dumps({"type": "interrupt"}) + "\n")
            proc.stdin.write(json.dumps({"type": "stop_task", "task_id": message["task_id"]}) + "\n")
            proc.stdin.flush()
        if message["type"] == "task_notification":
            break
    proc.stdin.close()
    assert proc.wait(timeout=30) == 0
    assert seen[-1]["status"] == "stopped"
    pid = int((tmp_path / "long.pid").read_text())
    assert not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/stat").read_text().split()[2]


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
                          capture_output=True, text=True, timeout=30, env=agent_env(tmp_path))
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


def test_fake_agent_peer_without_token_and_first_steps(tmp_path: Path) -> None:
    # contract 0607 version 5: `peer` needs the capability token; `ask_first` and `sleep_first` come in the turn
    messages = run_agent(tmp_path, "peer fake echo x\npeer-detach fake echo y", tmp_path)
    assert messages[-1]["answer"] == "unset token\nunset token"
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": "echo after", "resume": None,
            "capabilities": [], "ask_first": "touch x"}
    stdin = json.dumps(turn) + "\n" + json.dumps({"type": "permission_response", "id": 1, "decision": "cancel"}) + "\n"
    proc = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent"], input=stdin, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30, env=agent_env(tmp_path))
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert {"type": "permission_request", "id": 1, "command": "touch x"} in out
    assert out[-1]["answer"] == "request-run: touch x not approved" and not (tmp_path / "x").exists()


def test_fake_agent_reads_sse_bodies() -> None:
    from gw_testkit.fake_agent import parse_body

    body = b': ping\n\nevent: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {"a": 1}}\n\n'
    assert parse_body(body, "text/event-stream")["result"] == {"a": 1}
    assert parse_body(b'{"result": {}}', "application/json") == {"result": {}}


def test_fake_agent_version_file_update_and_broken(tmp_path: Path) -> None:
    """Runtime management stand-in (contract 0607 version 7): version file, `update`, and `-broken`."""
    version_file = tmp_path / "version"
    env = {**agent_env(tmp_path), "FAKE_AGENT_VERSION_FILE": str(version_file)}

    def agent(*args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent", *args], capture_output=True,
                              text=True, timeout=30, env={**env, **extra})

    assert agent("--version").stdout.strip() == "fake-agent 0.6.0"            # no file yet
    assert agent("update").stdout.strip() == "updated 0.6.0 -> 0.6.1"
    assert agent("--version").stdout.strip() == "fake-agent 0.6.1"
    assert agent("update", FAKE_AGENT_NEXT_VERSION="1.0.0").stdout.strip() == "updated 0.6.1 -> 1.0.0"
    failed = agent("update", FAKE_AGENT_UPDATE_FAIL="1")
    assert failed.returncode == 1 and "update failed" in failed.stderr
    assert version_file.read_text().strip() == "1.0.0"
    version_file.write_text("1.0.0-broken\n")
    turn = {"type": "turn", "job": "job_1", "session": "ses_1", "text": "echo hi", "resume": None,
            "capabilities": []}
    proc = subprocess.run([sys.executable, "-m", "gw_testkit.fake_agent"], input=json.dumps(turn) + "\n",
                          cwd=tmp_path, capture_output=True, text=True, timeout=30, env=env)
    messages = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [m["type"] for m in messages] == ["started", "error"] and "broken" in messages[-1]["message"]
