"""Contract tests for position 0203 (background jobs): tests/cases/0203/README.md.

Cases T0203-01 to T0203-38 moved from the 0602 suite (ADR 0022) and still drive the engine through a real
`mcp-gateway serve` on 127.0.0.1 with the fake runtimes, so they also cover the 0602 tool face over the engine.
T0203-39 to T0203-42 build the engine in-process, as the README defaults say. T0203-48 to T0203-50 check the
team folders of `[workspaces]`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from conftest import (AUTO_RUNTIMES, FAKE_AGENT, LONG, ROOT, WORK, Gateway, assign, err, group_alive, job_row,
                      pid_alive, run, stop_all, token_of, wait_for, wait_running)
from gw_jobs import Caller, EngineError, SubmitRequest, TeamJobEngine
from gw_store import Store
from gw_testkit.mcp import REV_NEW, McpClient
from mcp_gateway.registry import build_runtimes
from mcp_gateway.settings import load_settings

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker


def test_t0203_01_followup_queues(mcp_client: McpClient, workdir: Path) -> None:
    first = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, first["job"])
    second = mcp_client.call("assign", {"session": first["session"], "text": "echo two"})
    assert second["state"] == "queued"
    assert mcp_client.call("result", {"job": second["job"]})["state"] == "queued"
    mcp_client.call("steer", {"session": first["session"], "text": "release"})
    a = mcp_client.wait_job(first["job"])
    b = mcp_client.wait_job(second["job"])
    assert a["state"] == "done" and b["state"] == "done"
    assert a["finished_at"] <= b["started_at"]



def test_t0203_02_followup_mismatch(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    first = assign(mcp_client, workdir, "echo a")
    mcp_client.wait_job(first["job"])
    other = WORK / f"o-{secrets.token_hex(3)}"
    other.mkdir()
    for field, value in (("runtime", "fake-bare"), ("cwd", str(other))):
        res = mcp_client.call("assign", {"session": first["session"], "text": "echo b", field: value})
        assert err(res)["code"] == "invalid_argument" and err(res)["field"] == field
    assert len(gateway.query("SELECT id FROM jobs WHERE session = ?", (first["session"],))) == 1



def test_t0203_03_cwd_rules(gateway_factory, workdir: Path, revision: str) -> None:
    # A data folder inside an allowed root is refused at start (T0903-25), so the data folder is always outside.
    gateway = gateway_factory()
    data_dir = gateway.data_dir
    with gateway.client(gateway.key(), revision) as client:
        res = assign(client, Path("relative/path"), "echo x")
        assert err(res)["code"] == "invalid_argument" and err(res)["field"] == "cwd"
        link = workdir / "etc-link"
        link.symlink_to("/etc")
        cases = [(workdir / "missing", "not a directory"), (Path("/tmp"), "outside allowed roots"),
                 (link, "outside allowed roots"), (data_dir, "outside allowed roots")]
        for path, reason in cases:
            res = assign(client, path, "echo x")
            assert err(res)["code"] == "cwd_not_allowed" and err(res)["reason"] == reason, (path, res)



def test_t0203_04_shared_cwd_warning(mcp_client: McpClient, workdir: Path) -> None:
    first = assign(mcp_client, workdir, "wait", name="first")
    wait_running(mcp_client, first["job"])
    second = assign(mcp_client, workdir, "echo b", name="second")
    assert second["state"] == "queued"
    assert any("first" in w for w in second["warnings"])
    mcp_client.call("interrupt", {"session": first["session"]})



def test_t0203_05_bad_model(mcp_client: McpClient, workdir: Path) -> None:
    res = assign(mcp_client, workdir, "echo x", model="nope")
    assert err(res)["code"] == "invalid_argument"
    assert "fake-small" in err(res)["message"] and "fake-large" in err(res)["message"]



def test_t0203_06_steer(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, job["job"])
    res = mcp_client.call("steer", {"session": job["session"], "text": "extra"})
    assert res == {"job": job["job"], "method": "steer"}
    mcp_client.call("steer", {"session": job["session"], "text": "release"})
    record = mcp_client.wait_job(job["job"])
    assert "steered: extra" in record["answer"]
    events = mcp_client.call("transcript", {"session": job["session"]})["events"]
    assert any(e["kind"] == "user_message" and e.get("steered") is True and e.get("text") == "extra" for e in events)



def test_t0203_07_steer_unsupported(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "sleep 3", runtime="fake-bare")
    wait_running(mcp_client, job["job"])
    res = err(mcp_client.call("steer", {"session": job["session"], "text": "x"}))
    assert res["code"] == "unsupported" and res["runtime"] == "fake-bare" and res["operation"] == "steer"
    assert "follow-up" in res["advice"]   # the engine names no tool of the 0602 face
    mcp_client.wait_job(job["job"])



def test_t0203_08_interrupt_cascade(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    # the client job's peer starts a peer of its own (the text's \\n is a line break inside the peer's text)
    root = assign(mcp_client, workdir, "peer-detach fake peer-detach fake wait\\nwait\nwait")
    wait_running(mcp_client, root["job"])
    peers = wait_for(lambda: len(rows := gateway.query("SELECT id FROM jobs WHERE root_job = ? AND id != ? AND "
                                                       "state = 'running'", (root["job"], root["job"]))) == 2
                     and rows)
    start = time.monotonic()
    res = mcp_client.call("interrupt", {"session": root["session"], "cascade": True})
    assert time.monotonic() - start < 25
    assert set(res["interrupted"]) == {root["job"], *(p["id"] for p in peers)}
    assert mcp_client.wait_job(root["job"], timeout=25)["state"] == "interrupted"
    for peer in peers:
        assert wait_for(lambda p=peer: gateway.query("SELECT state FROM jobs WHERE id = ?", (p["id"],))[0]["state"]
                        == "interrupted", 25)



def test_t0203_09_interrupt_idle_and_bare(mcp_client: McpClient, workdir: Path) -> None:
    idle = assign(mcp_client, workdir, "echo a")
    mcp_client.wait_job(idle["job"])
    assert err(mcp_client.call("interrupt", {"session": idle["session"]}))["code"] == "no_running_job"
    bare = assign(mcp_client, workdir, "wait", runtime="fake-bare")
    running = wait_running(mcp_client, bare["job"])
    res = mcp_client.call("interrupt", {"session": bare["session"]})
    assert res["method"] == "interrupt"
    record = mcp_client.wait_job(bare["job"], timeout=25)
    assert record["state"] == "interrupted"
    assert running["job"] == bare["job"]



def test_t0203_10_list(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    a = assign(mcp_client, workdir, "echo a", name="old")
    mcp_client.wait_job(a["job"])
    mcp_client.call("archive", {"session": a["session"]})
    b = assign(mcp_client, workdir, "wait", name="busy")
    wait_running(mcp_client, b["job"])
    time.sleep(1.1)
    sessions = mcp_client.call("list")["sessions"]
    assert [s["name"] for s in sessions] == ["busy"]
    busy = sessions[0]
    for field in ("id", "name", "runtime", "model", "effort", "cwd", "state", "last_message", "last_activity",
                  "caller_label", "root_job", "unfinished_jobs"):
        assert field in busy
    assert busy["state"] == "running"
    assert busy["unfinished_jobs"][0]["seconds_since_last_event"] is not None
    archived = mcp_client.call("list", {"archived": True})["sessions"]
    assert [s["name"] for s in archived] == ["old"] and archived[0]["state"] == "archived"
    elsewhere = WORK / f"e-{secrets.token_hex(3)}"
    elsewhere.mkdir()
    c = assign(mcp_client, elsewhere, "echo c", name="newest")
    mcp_client.wait_job(c["job"])
    assert [s["name"] for s in mcp_client.call("list", {"cwd": str(workdir)})["sessions"]] == ["busy"]
    assert [s["name"] for s in mcp_client.call("list")["sessions"]] == ["newest", "busy"]
    mcp_client.call("interrupt", {"session": b["session"]})



def test_t0203_11_transcript(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "events 120\necho gwk_abcd1234_x")
    mcp_client.wait_job(job["job"])
    page = mcp_client.call("transcript", {"session": job["session"], "limit": 50})
    ids = [e["id"] for e in page["events"]]
    assert len(ids) == 50 and ids == sorted(ids)
    assert page["more"] is False
    seen: list[int] = []
    since = 0
    while True:
        page = mcp_client.call("transcript", {"session": job["session"], "since": since, "limit": 50})
        seen += [e["id"] for e in page["events"]]
        since = page["next"]
        if not page["more"]:
            break
    assert len(seen) == len(set(seen)) >= 123
    dump = json.dumps(mcp_client.call("transcript", {"session": job["session"], "limit": 200}))
    assert "gwk_abcd1234_x" not in dump and "[redacted]" in dump
    assert err(mcp_client.call("transcript", {"session": job["session"], "limit": 500}))["code"] == "invalid_argument"



def test_t0203_12_archive(mcp_client: McpClient, workdir: Path) -> None:
    idle = assign(mcp_client, workdir, "echo a")
    mcp_client.wait_job(idle["job"])
    assert mcp_client.call("archive", {"session": idle["session"]})["method"] == "archive"
    busy = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, busy["job"])
    assert err(mcp_client.call("archive", {"session": busy["session"]}))["code"] == "conflict"
    mcp_client.call("interrupt", {"session": busy["session"]})



def test_t0203_13_unarchive(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "echo a", name="back")
    mcp_client.wait_job(job["job"])
    mcp_client.call("archive", {"session": job["session"]})
    assert "back" not in [s["name"] for s in mcp_client.call("list")["sessions"]]
    assert mcp_client.call("unarchive", {"session": "back"})["method"] == "unarchive"
    assert "back" in [s["name"] for s in mcp_client.call("list")["sessions"]]



def test_t0203_14_delete(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "write a.txt hello")
    mcp_client.wait_job(job["job"])
    res = mcp_client.call("delete", {"session": job["session"]})
    assert res["method"] == "delete"
    assert job["session"] not in [s["id"] for s in mcp_client.call("list")["sessions"]]
    assert gateway.query("SELECT id FROM jobs WHERE session = ?", (job["session"],)) == []
    assert gateway.query("SELECT id FROM events WHERE job = ?", (job["job"],)) == []
    assert gateway.query("SELECT id FROM audit WHERE target = ?", (job["session"],))
    assert (workdir / "a.txt").read_text() == "hello"



def test_t0203_15_prune(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "spawn-child 600")
    record = mcp_client.wait_job(job["job"])
    grandchild = int(re.search(r"spawn-child: (\d+)", record["answer"]).group(1))
    pgid = gateway.query("SELECT pgid FROM jobs WHERE id = ?", (job["job"],))[0]["pgid"]
    assert group_alive(pgid) and pid_alive(grandchild)
    gateway.advance(2 * 3600)
    res = mcp_client.call("prune", {"older_than": 1})
    assert job["session"] in res["archived"]
    assert pgid in res["stopped_process_groups"]
    assert wait_for(lambda: not pid_alive(grandchild), 15)
    row = gateway.query("SELECT pgid, pgid_boot FROM jobs WHERE id = ?", (job["job"],))
    assert row and row[0]["pgid"] is None and row[0]["pgid_boot"] is None   # confirmed gone: cleared



def test_t0203_16_timeout(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "spawn-child 600\nwait", timeout_s=60)
    wait_running(mcp_client, job["job"])
    wait_for(lambda: mcp_client.call("transcript", {"session": job["session"]})["events"]
             and any(e["kind"] == "tool_call" for e in mcp_client.call("transcript",
                                                                         {"session": job["session"]})["events"]))
    events = mcp_client.call("transcript", {"session": job["session"]})["events"]
    grandchild = next(e["data"]["pid"] for e in events if e["kind"] == "tool_call")
    pgid = gateway.query("SELECT pgid FROM jobs WHERE id = ?", (job["job"],))[0]["pgid"]
    gateway.advance(61)
    record = mcp_client.wait_job(job["job"], timeout=30)
    assert record["state"] == "interrupted" and record["error"]["code"] == "timeout"
    assert wait_for(lambda: not group_alive(pgid) and not pid_alive(grandchild), 15)



def test_t0203_17_pause(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    jobs = [assign(mcp_client, workdir, "token-file p.json\nwait")]
    jobs += [assign(mcp_client, workdir, "wait") for _ in range(2)]
    jobs.append(assign(mcp_client, workdir, "ignore-term\nwait"))
    for job in jobs:
        wait_running(mcp_client, job["job"])
    pgids = [gateway.query("SELECT pgid FROM jobs WHERE id = ?", (j["job"],))[0]["pgid"] for j in jobs]
    start = time.monotonic()
    code, out, errtext = gateway.admin("pause")
    assert code == 0, out + errtext
    assert time.monotonic() - start < 30
    assert gateway.query("SELECT id FROM jobs WHERE state = 'running'") == []
    assert all(not group_alive(p) for p in pgids)
    assert gateway.query("SELECT token_id FROM capabilities WHERE revoked_at IS NULL") == []
    assert err(assign(mcp_client, workdir, "echo x"))["code"] == "paused"
    assert err(mcp_client.call("steer", {"session": jobs[0]["session"], "text": "x"}))["code"] == "paused"
    assert mcp_client.call("result", {"job": jobs[0]["job"]})["state"] == "interrupted"
    assert len(mcp_client.call("list")["sessions"]) == 4
    assert err(mcp_client.call("interrupt", {"session": jobs[0]["session"]}))["code"] == "no_running_job"



def test_t0203_18_pause_survives_restart(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key()
    assert gateway.admin("pause")[0] == 0
    gateway.restart(signal.SIGTERM)
    with gateway.client(key) as client:
        assert client.call("catalog")["paused"] is True
        assert err(assign(client, workdir, "echo x"))["code"] == "paused"
        assert gateway.admin("resume")[0] == 0
        wait_for(lambda: client.call("catalog")["paused"] is False)
        job = assign(client, workdir, "echo resumed")
        assert client.wait_job(job["job"])["answer"] == "echo: resumed"



def test_t0203_19_permission_request_needs_input(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    (workdir / "build").mkdir(exist_ok=True)
    job = assign(mcp_client, workdir, "write a.txt x\nrequest-run rm -rf build\necho after", runtime="fake-bare")
    record = mcp_client.wait_job(job["job"])
    assert record["state"] == "needs_input"
    assert len(record["questions"]) == 1 and record["questions"][0].startswith("May I run `rm -rf build`?")
    assert "echo: after" not in (record["answer"] or "")
    assert (workdir / "a.txt").exists() and (workdir / "build").exists()
    events = gateway.query("SELECT kind, data FROM events WHERE job = ?", (job["job"],))
    permissions = [e for e in events if e["kind"] == "permission"]
    assert len(permissions) == 1 and "rm -rf build" in str(permissions[0]["data"])
    rows = gateway.query("SELECT outcome, target FROM audit WHERE action = 'permission' AND job = ?", (job["job"],))
    assert [(r["outcome"], r["target"]) for r in rows] == [("deny", "rm -rf build")]
    follow = mcp_client.call("assign", {"session": job["session"], "text": "echo skipped the cleanup"})
    final = mcp_client.wait_job(follow["job"])
    assert final["state"] == "done" and "echo: skipped the cleanup" in final["answer"]



def test_t0203_20_auto_approvals_job_done(gateway_factory, workdir: Path, revision: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config=AUTO_RUNTIMES)
    with gw.client(gw.key(), revision) as client:
        job = assign(client, workdir, "request-write a.txt x\nrequest-run touch built\necho after")
        record = client.wait_job(job["job"])
        assert record["state"] == "done" and not record.get("questions")
        assert "echo: after" in record["answer"]
        assert (workdir / "a.txt").read_text() == "x" and (workdir / "built").exists()
        events = gw.query("SELECT kind, data FROM events WHERE job = ?", (job["job"],))
        decisions = [(e["data"] if isinstance(e["data"], dict) else json.loads(e["data"]))["decision"]
                     for e in events if e["kind"] == "permission"]
        assert decisions == ["allow", "allow"]
        rows = gw.query("SELECT outcome, target FROM audit WHERE action = 'permission' AND job = ?", (job["job"],))
        assert [(r["outcome"], r["target"]) for r in rows] == [("allow", "a.txt"), ("allow", "touch built")]
        # the same request on a runtime left at "cli" still ends needs_input
        other = assign(client, workdir, "request-run touch other\necho after", runtime="fake-bare")
        final = client.wait_job(other["job"])
        assert final["state"] == "needs_input" and not (workdir / "other").exists()



def test_t0203_21_default_runtime_skips_missing_cli(gateway_factory, workdir: Path, revision: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"runtimes": {"fake": {"cli": "/opt/not-installed/fake-agent"},
                                              "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}})
    with gw.client(gw.key(), revision) as client:
        assert client.call("catalog")["runtimes"]["fake"]["disabled"] is True
        job = assign(client, workdir, "echo picked")
        assert client.wait_job(job["job"])["state"] == "done"
    assert gw.query("SELECT runtime FROM sessions WHERE id = ?", (job["session"],))[0]["runtime"] == "fake-bare"



def test_t0203_22_job_waits_for_background_work(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "background 3 build\necho started")
    wait_for(lambda: (workdir / "build.pid").exists())
    time.sleep(1.0)   # the agent's first result has arrived; its background task still runs
    assert mcp_client.call("result", {"job": job["job"]})["state"] == "running"
    record = mcp_client.wait_job(job["job"])
    assert record["state"] == "done" and record["answer"] == "background: build exit 0"
    rows = gateway.query("SELECT kind, data FROM events WHERE job = ? AND kind = 'background' ORDER BY id",
                         (job["job"],))
    statuses = [(r["data"] if isinstance(r["data"], dict) else json.loads(r["data"]))["data"]["status"] for r in rows]
    assert statuses == ["running", "completed"]



def test_t0203_23_interrupt_stops_background_work(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "background 120 long\necho started")
    pid = int(wait_for(lambda: (workdir / "long.pid").exists() and (workdir / "long.pid").read_text().strip()))
    time.sleep(0.5)
    assert pid_alive(pid) and mcp_client.call("result", {"job": job["job"]})["state"] == "running"
    mcp_client.call("interrupt", {"session": job["session"]})
    assert mcp_client.wait_job(job["job"], timeout=25)["state"] == "interrupted"
    assert not pid_alive(pid)   # stopped before the session takes its next job
    following = mcp_client.call("assign", {"session": job["session"], "text": "echo next"})
    assert mcp_client.wait_job(following["job"])["answer"].endswith("echo: next")



def test_t0203_24_teams_and_labels(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as a, gateway.client(gateway.key(tools="simple")) as b:
        r1 = run(a, workdir, "echo a", name="t72-1")
        r2 = run(a, workdir, "echo a", name="t72-2")
        r3 = run(a, workdir, "echo a", name="t72-3", team="1.1")
        r4 = run(b, workdir, "echo a", name="t72-4")
        assert [(r["label"], r["team"]) for r in (r1, r2, r3, r4)] == [
            ("1.1/1", "1.1"), ("1.2/1", "1.2"), ("1.1/2", "1.1"), ("2.1/1", "2.1")]
        for r in (r1, r2, r4):
            assert f'team: "{r["team"]}"' in r["next"]
        for client, r in ((a, r1), (a, r2), (a, r3), (b, r4)):
            assert client.wait_job(r["job"])["answer"] == "echo: a"



def test_t0203_25_peer_with_the_workers_cwd(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        lead = run(client, workdir, "peer fake-bare echo child")
        record = client.wait_job(lead["job"])
        assert "echo: child" in record["answer"]
        (peer,) = gateway.query("SELECT id FROM jobs WHERE started_by = ?", (lead["job"],))
        row = job_row(gateway, peer["id"])
        assert row["root_job"] == lead["job"] and row["cwd"] == os.path.realpath(workdir)
        peer_record = client.call("status", {"job": peer["id"]})
        assert peer_record["label"] == "1.1/2" and peer_record["started_by"]["job"] == lead["job"]
        assert peer["id"] in [p["job"] for p in client.call("status", {"job": lead["job"]})["peer_jobs"]]
        assert gateway.query("SELECT id FROM events WHERE job = ? AND kind = 'peer'", (lead["job"],))
        second = run(client, workdir, "token-file w73.json\nwait")
        token = token_of(workdir, "w73.json")
        other = WORK / f"o-{secrets.token_hex(3)}"
        other.mkdir()
        with gateway.client(token, REV_NEW) as worker:
            for cwd in (str(other), "/tmp"):
                assert err(worker.call("fake-bare", {"name": f"p-{secrets.token_hex(3)}", "task": "echo x", "cwd": cwd}))["code"] == "cwd_not_allowed"
        client.call("stop", {"job": second["job"]})



def test_t0203_26_detached_peer_outlives_its_starter(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        lead = run(client, workdir, "peer-detach fake-bare wait")
        assert client.wait_job(lead["job"])["state"] == "done"
        (peer,) = gateway.query("SELECT id FROM jobs WHERE started_by = ?", (lead["job"],))
        wait_running(client, peer["id"])
        assert gateway.query("SELECT token_id FROM capabilities WHERE job = ? AND revoked_at IS NULL", (peer["id"],))
        team = client.call("status", {"team": "1.1"})
        rows = {j["job"]: j for j in team["jobs"]}
        assert rows[lead["job"]]["state"] == "done" and rows[peer["id"]]["state"] == "running"
        assert rows[peer["id"]]["runtime"] == "fake-bare" and rows[peer["id"]]["started_by"] == lead["label"]
        res = client.call("stop", {"job": peer["id"]})
        assert res["interrupted"] == [peer["id"]]
        assert client.wait_job(peer["id"], timeout=25)["state"] == "interrupted"



def test_t0203_27_peers_start_peers(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        lead = run(client, workdir, "peer fake peer fake-bare echo x")
        record = client.wait_job(lead["job"], timeout=90)
        assert record["answer"].rstrip().endswith("echo: x")
        rows = gateway.query("SELECT id, number, root_job, started_by FROM jobs ORDER BY number")
        assert [r["number"] for r in rows] == [1, 2, 3]
        assert {r["root_job"] for r in rows} == {lead["job"]}
        assert [r["started_by"] for r in rows] == [None, rows[0]["id"], rows[1]["id"]]
        tokens = [gateway.query("SELECT token_id FROM capabilities WHERE job = ?", (r["id"],)) for r in rows]
        assert all(len(t) == 1 for t in tokens) and len({t[0]["token_id"] for t in tokens}) == 3



def test_t0203_28_worker_scope(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as a, gateway.client(gateway.key(tools="simple")) as b:
        c1 = run(a, workdir, "wait")                                          # 1.1/1
        c2 = run(a, workdir, "token-file w76.json\nwait", team="1.1")         # 1.1/2: the worker
        c3 = run(a, workdir, "peer-detach fake wait\nwait", team="1.1")       # 1.1/3 and its peer
        other_team = run(a, workdir, "wait")                                  # 1.2/1
        foreign = run(b, workdir, "wait")                                     # 2.1/1
        token = token_of(workdir, "w76.json")
        peer = wait_for(lambda: gateway.query("SELECT id FROM jobs WHERE started_by = ?", (c3["job"],)))[0]["id"]
        with gateway.client(token, REV_NEW) as worker:
            for target in (other_team, foreign):
                for tool, args in (("status", {"job": target["job"]}), ("wait", {"jobs": [target["job"]], "timeout_s": 1}),
                                   ("reply", {"job": target["job"], "text": "x"}), ("stop", {"job": target["job"]}),
                                   ("reply", {"session": target["session"], "text": "x"})):
                    assert err(worker.call(tool, args))["code"] == "not_found", (tool, args)
            assert err(worker.call("status", {"team": "1.2"}))["code"] == "not_found"
            bad = err(worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo x", "team": "1.2"}))
            assert bad["code"] == "invalid_argument" and bad["field"] == "team"
            for job in (c1["job"], peer):
                assert err(worker.call("stop", {"job": job}))["code"] == "not_found"
            assert err(worker.call("stop", {"team": "1.1"}))["code"] == "not_found"
            assert err(worker.call("reply", {"session": c2["session"], "text": "x"}))["code"] == "invalid_argument"
        stop_all(a, "1.1", "1.2")
        stop_all(b, "2.1")



def test_t0203_29_client_scope(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as a, gateway.client(gateway.key(tools="simple")) as b, \
            gateway.client(gateway.key(tools="simple")) as c, gateway.client(gateway.key()) as full:
        lead = run(a, workdir, "peer-detach fake wait\nwait")                 # team 1.1
        run(a, workdir, "echo two")                                           # team 1.2
        peer = wait_for(lambda: gateway.query("SELECT id FROM jobs WHERE started_by = ?", (lead["job"],)))[0]["id"]
        wait_running(a, peer)
        for other in (b, c):
            for tool, args in (("status", {"job": peer}), ("wait", {"jobs": [peer], "timeout_s": 1}),
                               ("stop", {"job": peer})):
                assert err(other.call(tool, args))["code"] == "not_found", tool
        overview = {t["team"]: t for t in a.call("status")["teams"]}
        assert peer in [j["job"] for j in overview["1.1"]["jobs"]]
        assert peer not in [j["job"] for j in overview["1.2"]["jobs"]]
        assert peer in [j["job"] for j in a.call("status", {"team": "1.1"})["jobs"]]
        assert full.call("result", {"job": peer})["state"] == "running"
        stop_all(a, "1.1")



def test_t0203_30_peer_jobs_per_hour(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"limits": {**LONG, "peer_jobs_per_hour": 2}})
    with gw.client(gw.key(tools="simple")) as client:
        lead = run(client, workdir, "token-file w79.json\nwait")
        with gw.client(token_of(workdir, "w79.json"), REV_NEW) as worker:
            assert worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo 1"})["job"]
            assert worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo 2"})["job"]
            third = err(worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo 3"}))
            assert third["code"] == "limit_exceeded" and third["limit"] == "peer_jobs_per_hour"
            assert third["max"] == 2 and "value" in third
            for _ in range(2):
                assert run(client, workdir, "echo more", team="1.1")["job"]
            gw.advance(61 * 60)
            assert worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo late"})["job"]
        client.call("stop", {"job": lead["job"]})



def test_t0203_31_concurrent_per_team(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"limits": {**LONG, "concurrent_per_team": 3}})
    with gw.client(gw.key(tools="simple")) as client:
        run(client, workdir, "token-file w80.json\nwait")
        run(client, workdir, "wait", team="1.1")
        with gw.client(token_of(workdir, "w80.json"), REV_NEW) as worker:
            assert worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "wait"})["job"]
            for res in (run(client, workdir, "wait", team="1.1"), worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "wait"})):
                assert err(res)["code"] == "limit_exceeded" and err(res)["limit"] == "concurrent_per_team", res
        assert run(client, workdir, "wait")["team"] == "1.2"
        stop_all(client, "1.1", "1.2")



def test_t0203_32_chain_budget(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"limits": {"chain_budget_s": 120, "calls_per_min": 100000, "assign_per_min": 100000}})
    with gw.client(gw.key(tools="simple")) as client:
        lead = run(client, workdir, "token-file w81.json\nwait")
        with gw.client(token_of(workdir, "w81.json"), REV_NEW) as worker:
            peer = worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "wait", "timeout_s": 3600})
            wait_running(client, peer["job"])
            start = gw.query("SELECT started_at FROM jobs WHERE id = ?", (lead["job"],))[0]["started_at"]
            deadline = gw.query("SELECT deadline_at FROM jobs WHERE id = ?", (peer["job"],))[0]["deadline_at"]
            assert abs(deadline - (start + 120)) < 0.01
            gw.advance(start + 90 - time.time())
            late = err(worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo late"}))
            assert late["code"] == "limit_exceeded" and late["limit"] == "budget"
        gw.advance(60)
        record = client.wait_job(peer["job"], timeout=30)
        assert record["state"] == "interrupted" and record["error"]["code"] == "timeout"
        client.call("stop", {"job": lead["job"]})



def test_t0203_33_runtime_tool_arguments(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        first = run(client, workdir, "echo a", name="t82-a")                    # team 1.1
        bare = run(client, workdir, "echo b", runtime="fake-bare", name="t82-b")  # team 1.2
        res = err(client.call("fake", {"task": "echo x", "session": bare["session"]}))
        assert res["code"] == "invalid_argument" and res["field"] == "session"
        res = err(client.call("fake", {"task": "echo x", "session": first["session"], "team": "1.2"}))
        assert res["code"] == "invalid_argument" and res["field"] == "team"
        follow = client.call("fake", {"task": "echo c", "session": first["session"]})
        assert follow["team"] == "1.1" and follow["session"] == first["session"]
        assert err(run(client, workdir, "echo x", team="9.9"))["code"] == "not_found"
        res = err(run(client, workdir, "echo x", team="x"))
        assert res["code"] == "invalid_argument" and res["field"] == "team"
        client.wait_job(follow["job"])



def test_t0203_34_wait(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        one, three = run(client, workdir, "sleep 1"), run(client, workdir, "sleep 3", team="1.1")
        start = time.monotonic()
        res = client.call("wait", {"jobs": [one["job"], three["job"]], "mode": "all", "timeout_s": 30})
        assert 2.0 < time.monotonic() - start < 15 and res["timed_out"] is False
        assert {r["job"] for r in res["finished"]} == {one["job"], three["job"]} and res["running"] == []
        one, three = run(client, workdir, "sleep 1", team="1.1"), run(client, workdir, "sleep 3", team="1.1")
        start = time.monotonic()
        res = client.call("wait", {"jobs": [one["job"], three["job"]], "mode": "any", "timeout_s": 30})
        assert time.monotonic() - start < 2.9 and res["timed_out"] is False
        assert [r["job"] for r in res["finished"]] == [one["job"]] and res["running"] == [three["job"]]
        held = run(client, workdir, "wait", team="1.1")
        start = time.monotonic()
        res = client.call("wait", {"jobs": [held["job"]], "timeout_s": 2})
        assert 1.5 < time.monotonic() - start < 6 and res["timed_out"] is True
        assert res["running"] == [held["job"]]
        client.call("stop", {"job": held["job"]})
        lead = run(client, workdir, "sleep 1\npeer-detach fake sleep 2")       # team 1.2
        res = client.call("wait", {"team": lead["team"], "timeout_s": 60})
        peers = gateway.query("SELECT id FROM jobs WHERE started_by = ?", (lead["job"],))
        assert len(peers) == 1 and peers[0]["id"] in {r["job"] for r in res["finished"]}
        for args in ({}, {"jobs": [one["job"]], "team": "1.1"}, {"jobs": [one["job"]] * 9},
                     {"jobs": [one["job"]], "timeout_s": 91}):
            assert err(client.call("wait", args))["code"] == "invalid_argument", args



def test_t0203_35_status_forms(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        running = run(client, workdir, "token-file w85.json\nwait")           # team 1.1
        done = run(client, workdir, "echo d")                                 # team 1.2
        client.wait_job(done["job"])
        overview = client.call("status")["teams"]
        assert [t["team"] for t in overview][:2] == ["1.2", "1.1"]
        for entry in overview:
            assert {"team", "created_at", "runtimes", "states", "jobs"} <= set(entry)
        assert [j["job"] for j in overview[1]["jobs"]] == [running["job"]]
        assert client.call("status", {"job": done["job"]})["state"] == "done"
        follow = client.call("fake", {"task": "echo e", "session": done["session"]})
        client.wait_job(follow["job"])
        team = client.call("status", {"team": "1.2"})
        assert team["team"] == "1.2" and [j["job"] for j in team["jobs"]] == [done["job"], follow["job"]]
        res = err(client.call("status", {"job": done["job"], "team": "1.2"}))
        assert res["code"] == "invalid_argument"
        with gateway.client(token_of(workdir, "w85.json"), REV_NEW) as worker:
            own = worker.call("status")
            assert own["team"] == "1.1" and [j["job"] for j in own["jobs"]] == [running["job"]]
        client.call("stop", {"team": "1.1"})



def test_t0203_36_stop(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        r1 = run(client, workdir, "wait")                                     # team 1.1
        wait_running(client, r1["job"])
        queued_job = client.call("fake", {"task": "echo q", "session": r1["session"]})
        r2 = run(client, workdir, "wait", team="1.1")
        wait_running(client, r2["job"])
        res = client.call("stop", {"job": queued_job["job"]})
        assert res == {"method": "stop", "interrupted": [], "dropped": [queued_job["job"]]}
        res = client.call("stop", {"job": r1["job"]})
        assert res["interrupted"] == [r1["job"]] and res["dropped"] == []
        assert client.wait_job(r1["job"], timeout=25)["state"] == "interrupted"
        assert client.call("status", {"job": r2["job"]})["state"] == "running"
        d = run(client, workdir, "echo d", team="1.1")
        client.wait_job(d["job"])
        assert err(client.call("stop", {"job": d["job"]}))["code"] == "no_running_job"
        b1 = run(client, workdir, "wait")                                     # team 1.2
        b2 = run(client, workdir, "wait", team="1.2")
        for job in (b1, b2):
            wait_running(client, job["job"])
        bq = client.call("fake", {"task": "echo q", "session": b1["session"]})
        res = client.call("stop", {"team": "1.2"})
        assert set(res["interrupted"]) == {b1["job"], b2["job"]} and res["dropped"] == [bq["job"]]
        assert gateway.admin("pause")[0] == 0
        try:
            assert err(client.call("stop", {"job": r2["job"]})).get("code") in (None, "no_running_job")
        finally:
            assert gateway.admin("resume")[0] == 0



def test_t0203_37_reply(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        held = run(client, workdir, "wait")
        wait_running(client, held["job"])
        res = client.call("reply", {"job": held["job"], "text": "release"})
        assert res == {"job": held["job"], "method": "steer"}
        assert "steered: release" in client.wait_job(held["job"])["answer"]
        idle = run(client, workdir, "echo one")
        client.wait_job(idle["job"])
        res = client.call("reply", {"session": idle["session"], "text": "echo two"})
        assert res["method"] == "assign" and res["team"] == idle["team"]
        assert client.wait_job(res["job"])["answer"].endswith("echo: two")   # fake-agent prefixes "resumed: 2"
        bare = run(client, workdir, "sleep 3", runtime="fake-bare")
        wait_running(client, bare["job"])
        res = client.call("reply", {"job": bare["job"], "text": "echo later"})
        assert res["method"] == "assign" and res["state"] == "queued"
        assert client.wait_job(res["job"])["answer"] == "echo: later"



def test_t0203_38_peers_off(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    text = "probe-env GW_CAP_TOKEN\npeer fake echo x"
    off = gateway_factory(config={"peers": {"enabled": False}})
    on = gateway_factory()
    for gw, key in ((off, off.key(tools="simple")), (on, on.key(tools="simple", peers=False))):
        with gw.client(key) as client:
            job = run(client, workdir, text)
            answer = client.wait_job(job["job"])["answer"].splitlines()
            assert answer[:2] == ["unset", "unset token"], answer
        assert gw.query("SELECT id FROM jobs WHERE started_by = ?", (job["job"],)) == []
        assert gw.query("SELECT token_id FROM capabilities") == []
    with on.client(on.key(tools="simple")) as client:
        job = run(client, workdir, text)
        answer = client.wait_job(job["job"], timeout=90)["answer"]
        assert answer.startswith("set") and "peer: echo: x" in answer


def test_t0203_59_connectors_off_keeps_the_gateway_entry(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    """Connectors default off; `[runtimes] connectors` and `[runtimes.<name>] connectors` turn them on; peers work."""
    text = "probe-connectors\nprobe-env GW_CAP_TOKEN\nprobe-env GW_MCP_URL\npeer fake echo x"
    base = {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}
    configs = {
        "off": ({"runtimes": base}, "off"),
        "all on": ({"runtimes": {"connectors": True, **base}}, "on"),
        "per runtime on": ({"runtimes": {"connectors": False, "fake": {"cli": FAKE_AGENT, "connectors": True}}}, "on"),
        "per runtime off": ({"runtimes": {"connectors": True, "fake": {"cli": FAKE_AGENT, "connectors": False}}}, "off"),
    }
    for label, (config, expected) in configs.items():
        gw = gateway_factory(config=config)
        with gw.client(gw.key(tools="simple")) as client:
            job = run(client, workdir, text)
            answer = client.wait_job(job["job"], timeout=90)["answer"].splitlines()
            # the worker's own gateway entry (URL and capability token) is there, and its peer call works
            assert answer[:3] == [expected, "set", "set"], (label, answer)
            assert "peer: echo: x" in answer, (label, answer)


# ---- in-process engine cases (T0203-39 to T0203-42) -------------------------------------------------------


class Recorder:
    """A `JobListener` that keeps each record and the stored state it saw when called."""

    def __init__(self, store: Store, fail: bool = False) -> None:
        self.store = store
        self.fail = fail
        self.records: list[Mapping[str, Any]] = []
        self.stored: list[str] = []

    async def on_final(self, record: Mapping[str, Any]) -> None:
        self.records.append(record)
        self.stored.append(str(self.store.job(str(record["job"]))["state"]))
        if self.fail:
            raise RuntimeError("listener failed on purpose")


def caller(key: str, scope: str = "team") -> Caller:
    return Caller(principal="owner", kind="client", scope=scope, admin=False,  # type: ignore[arg-type]
                  key_id=key.split("_")[1], job=None, team=None, correlation_id=f"t-{secrets.token_hex(3)}")


def in_process(gw: Gateway) -> tuple[TeamJobEngine, Store]:
    """The engine of `gw`'s configuration and data directory, built in this process, with passing checks stored."""
    if gw.checked:
        gw.seed_checks()
    settings = load_settings(gw.config_path)
    store = Store(settings.data_dir)
    return TeamJobEngine(settings, store, build_runtimes(settings), time.time), store


async def state_of(engine: TeamJobEngine, who: Caller, job: str) -> str:
    return str((await engine.status(who, job=job))["state"])


async def until(predicate: Callable[[], Any], timeout: float = 20) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if await predicate():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("condition not met in time")


async def test_t0203_39_max_running(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"limits": {"max_running": 2}}, start=False)
    key = gw.key(tools="simple")
    engine, store = in_process(gw)
    a = caller(key)
    await engine.start()
    try:
        jobs = []
        for n in range(5):
            cwd = workdir / f"m{n}"
            cwd.mkdir()
            jobs.append((await engine.submit(a, SubmitRequest(text="wait", name=f"m{n}", cwd=str(cwd),
                                                               runtime="fake"))).job)
        await until(lambda: _count(engine, a, jobs, "running", 2))
        await asyncio.sleep(1)
        states = [await state_of(engine, a, j) for j in jobs]
        assert sorted(states) == ["queued"] * 3 + ["running"] * 2
        first = next(j for j, s in zip(jobs, states, strict=True) if s == "running")
        oldest_queued = next(j for j, s in zip(jobs, states, strict=True) if s == "queued")
        session = (await engine.status(a, job=first))["session"]
        await engine.steer(a, session, "release")
        await until(lambda: _is(engine, a, oldest_queued, "running"))
        assert await state_of(engine, a, first) == "done"
    finally:
        await engine.close()
        store.close()


async def _count(engine: TeamJobEngine, who: Caller, jobs: list[str], state: str, n: int) -> bool:
    return [await state_of(engine, who, j) for j in jobs].count(state) == n


async def _is(engine: TeamJobEngine, who: Caller, job: str, state: str) -> bool:
    return await state_of(engine, who, job) == state


async def test_t0203_40_listener_and_restart(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key(tools="simple")
    with gateway.client(key) as client:
        receipt = run(client, workdir, "wait", name="rs")
        job = receipt["job"]
        wait_running(client, job)
    wait_for(lambda: gateway.query("SELECT vendor_id FROM sessions WHERE name = 'rs'")[0]["vendor_id"])
    pgid = wait_for(lambda: gateway.query("SELECT pgid FROM jobs WHERE id = ?", (job,))[0]["pgid"])
    gateway.stop(signal.SIGKILL)                     # the old engine dies with the job running
    engine, store = in_process(gateway)
    recorder = Recorder(store)
    engine.subscribe(recorder)
    await engine.start()
    try:
        assert [r["job"] for r in recorder.records] == [job]          # before start() returned
        assert recorder.stored == ["failed"]
        record = store.job(job)
        assert record["state"] == "failed" and record["error_code"] == "gateway_restart"
        assert await asyncio.to_thread(wait_for, lambda: not group_alive(pgid), 20)   # SIGTERM, then SIGKILL
        a = caller(key)
        follow = await engine.submit(a, SubmitRequest(text="echo again", session="rs"))
        out = await engine.wait(a, jobs=[follow.job], timeout_s=30)
        assert "resumed: 2" in out["finished"][0]["answer"]
        if engine.listener_tasks:                       # each listener runs in its own task, after wait() can return
            await asyncio.wait(set(engine.listener_tasks), timeout=5)
        assert len(recorder.records) == 2
    finally:
        await engine.close()
        store.close()


def test_t0203_41_mypy_job_engine(tmp_path: Path) -> None:
    check = ROOT / "tests" / "typecheck" / "job_engine_check.py"
    proc = subprocess.run([sys.executable, "-m", "mypy", "--strict", "--follow-imports=silent",
                           "--ignore-missing-imports", "--cache-dir", str(tmp_path / "mypy"), str(check)],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr


async def test_t0203_42_listeners(gateway_factory, workdir: Path,  # type: ignore[no-untyped-def]
                                  caplog: pytest.LogCaptureFixture) -> None:
    gw = gateway_factory(start=False)
    key = gw.key(tools="simple")
    engine, store = in_process(gw)
    failing, recorder = Recorder(store, fail=True), Recorder(store)
    engine.subscribe(failing)
    engine.subscribe(recorder)
    a = caller(key)
    await engine.start()
    caplog.set_level(logging.ERROR)
    try:
        jobs = {}
        for name, text in (("done", "echo ok"), ("failed", "fail boom"), ("interrupted", "wait")):
            cwd = workdir / name
            cwd.mkdir()
            jobs[name] = (await engine.submit(a, SubmitRequest(text=text, name=name, cwd=str(cwd),
                                                                runtime="fake"))).job
        await until(lambda: _is(engine, a, jobs["interrupted"], "running"))
        await engine.interrupt(a, "interrupted")
        out = await engine.wait(a, jobs=list(jobs.values()), timeout_s=30)
        assert {r["job"]: r["state"] for r in out["finished"]} == {j: s for s, j in jobs.items()}
        await until(lambda: _settled(recorder, 3))
        await asyncio.sleep(0.5)
        for listener in (failing, recorder):
            assert sorted(str(r["job"]) for r in listener.records) == sorted(jobs.values())
            assert sorted(listener.stored) == ["done", "failed", "interrupted"]
            assert {str(r["job"]): r["state"] for r in listener.records} == {j: s for s, j in jobs.items()}
        assert caplog.text.count("job listener failed") == 3
        for state, job in jobs.items():
            assert store.job(job)["state"] == state
    finally:
        await engine.close()
        store.close()


async def _settled(listener: Recorder, n: int) -> bool:
    return len(listener.records) >= n


# ---- version 2: runtime contract state (ADR 0024) ---------------------------------------------------------


def _check_rows(gw: Gateway, runtime: str = "fake") -> list[dict[str, Any]]:
    return gw.query("SELECT outcome, detail FROM audit WHERE action = 'runtime:check' AND target = ? ORDER BY id",
                    (runtime,))


def _contract(gw: Gateway, runtime: str = "fake") -> dict[str, Any]:
    return gw.query("SELECT * FROM runtime_checks WHERE runtime = ?", (runtime,))[0]


def test_t0203_43_check_before_job_on_new_version(gateway_factory, workdir: Path, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    version = tmp_path / "fake-version"
    version.write_text("0.6.0\n")
    gw = gateway_factory(env={"FAKE_AGENT_VERSION_FILE": str(version)})
    with gw.client(gw.key(tools="simple")) as client:
        first = run(client, workdir, "echo a")
        assert client.wait_job(first["job"])["state"] == "done"
        assert _check_rows(gw) == []                        # setup's check covers 0.6.0
        version.write_text("0.7.0\n")
        gw.advance(61)                                      # the cached probe expires
        second = run(client, workdir, "echo b")
        assert client.wait_job(second["job"], timeout=90)["state"] == "done"
        assert [r["outcome"] for r in _check_rows(gw)] == ["ok"]
        row = _contract(gw)
        assert (row["contract_state"], row["cli_version"], row["activity"]) == ("ok", "0.7.0", None)
        version.write_text("0.8.0-broken\n")
        gw.advance(61)
        third = run(client, workdir, "echo c")
        record = client.wait_job(third["job"], timeout=90)
        assert record["state"] == "failed" and record["error"]["code"] == "contract_failed"
        assert "0.8.0-broken" in record["error"]["message"] and "smoke" in record["error"]["message"]
        entry = client.call("runtimes")["runtimes"]["fake"]
        assert entry["contract_state"] == "failed" and entry["disabled"] is True
        assert entry["contract_cli_version"] == "0.8.0-broken" and entry["contract_reason"].startswith("smoke:")
        res = err(run(client, workdir, "echo d"))
        assert res["code"] == "disabled_runtime" and "contract check failed on 0.8.0-broken" in res["reason"]
        assert client.call("runtimes")["runtimes"]["fake-bare"]["contract_state"] == "unchecked"   # same CLI
        assert [r["outcome"] for r in _check_rows(gw)] == ["ok", "failed"]


def test_t0203_44_one_check_while_jobs_wait(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(checked=False)
    with gw.client(gw.key(tools="simple")) as client:
        jobs = [run(client, workdir, f"echo {n}")["job"] for n in range(3)]
        records = [client.wait_job(job, timeout=120) for job in jobs]
        assert [r["state"] for r in records] == ["done"] * 3
        assert [r["outcome"] for r in _check_rows(gw)] == ["ok"]
        checked_at = _contract(gw)["checked_at"]
        started = gw.query("SELECT started_at FROM jobs ORDER BY created_at")
        assert all(r["started_at"] >= checked_at for r in started)
        assert _check_rows(gw, "fake-bare") == []           # no job ran on fake-bare


def test_t0203_45_updating_runtime(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    with gw.client(gw.key(tools="simple")) as client:
        first = run(client, workdir, "sleep 4", name="s45")
        follow = client.call("fake", {"session": "s45", "task": "echo b"})
        long = run(client, workdir, "sleep 60")
        wait_running(client, long["job"])
        store = gw.store()
        try:
            assert store.claim_runtime("fake", "updating", "operator", time.time() + 300)
            assert not store.claim_runtime("fake", "checking", "gateway", time.time() + 300)
            res = err(run(client, workdir, "echo x"))
            assert res["code"] == "runtime_updating" and res["runtime"] == "fake"
            assert client.call("runtimes")["runtimes"]["fake"]["activity"] == "updating"
            other = run(client, workdir, "echo other", runtime="fake-bare")
            assert client.wait_job(other["job"])["state"] == "done"
            assert client.wait_job(first["job"])["state"] == "done"
            time.sleep(3)
            assert client.call("status", {"job": follow["job"]})["state"] == "queued"
            store.set_runtime_activity("fake", "stopping", time.time() + 300)
            stopped = client.wait_job(long["job"], timeout=30)
            assert stopped["state"] == "interrupted" and "being updated" in stopped["error"]["message"]
            store.set_runtime_activity("fake", None)
            assert client.wait_job(follow["job"])["state"] == "done"
            store.set_runtime_activity("fake", "updating", time.time() - 1)   # expired: ignored
            assert client.wait_job(run(client, workdir, "echo y")["job"])["state"] == "done"
        finally:
            store.close()


def test_t0203_46_daily_check(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    off = gateway_factory(checked=False)
    on = gateway_factory(config={"runtimes": {"daily_check": True, "fake": {"cli": FAKE_AGENT},
                                              "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}},
                         checked=False)
    wait_for(lambda: len(_check_rows(on)) == 1 and len(_check_rows(on, "fake-bare")) == 1, timeout=90)
    assert _contract(on)["contract_state"] == "ok" and _contract(on, "fake-bare")["contract_state"] == "ok"
    assert _check_rows(off) == [] and _check_rows(off, "fake-bare") == []


async def test_t0203_47_daily_check_after_a_day(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(start=False)
    engine, store = in_process(gw)
    started: list[str] = []
    engine._start_check = started.append  # type: ignore[method-assign,assignment]  # noqa: SLF001
    try:
        checked_at = store.runtime_check("fake")["checked_at"]  # type: ignore[index]
        await engine._daily_checks(checked_at + 3600)  # noqa: SLF001
        assert started == []
        await engine._daily_checks(checked_at + 86401)  # noqa: SLF001
        assert started == ["fake", "fake-bare"]
    finally:
        store.close()



# ---- team folders (project cases) ---------------------------------------------------------------------------

MARKER = ".mcp-agent-gateway-team"


def team_root(gw: Gateway) -> Path:
    root = load_settings(gw.config_path).workspace_root
    assert root is not None
    return Path(root)


def test_t0203_48_team_folders(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    root = team_root(gw)
    with gw.client(gw.key(tools="simple")) as client:
        first = run(client, None, "echo a", name="t48-a")
        assert first["team"] == "1.1" and first["cwd"] == str(root / "1.1"), first
        assert (root / "1.1" / MARKER).is_file()
        second = run(client, None, "echo b", team="1.1", name="t48-b")
        assert second["team"] == "1.1" and second["cwd"] == first["cwd"]
        third = run(client, workdir, "echo c", name="t48-c")
        assert third["team"] == "1.2" and os.path.realpath(third["cwd"]) == os.path.realpath(workdir)
        assert not (root / "1.2").exists()
        for receipt in (first, second, third):
            assert client.wait_job(receipt["job"])["state"] == "done"
    off = gateway_factory(config={"workspaces": {"enabled": False}})
    with off.client(off.key(tools="simple")) as client:
        res = err(run(client, None, "echo x", name="t48-off"))
        assert res["code"] == "invalid_argument" and res["field"] == "cwd"


async def test_t0203_49_idle_team_cleanup(gateway_factory, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"workspaces": {"idle_days": 1}}, start=False)
    key = gw.key(tools="simple")
    engine, store = in_process(gw)
    offset = [0.0]
    engine.now = lambda: time.time() + offset[0]  # type: ignore[method-assign]

    async def no_deadline(run: Any, deadline: float) -> None:
        await asyncio.Event().wait()

    # The clock jumps two days ahead while `t49-busy` runs; the deadline watcher, which polls every 0.5 s, could
    # time that job out before `clean_team_folders` sees it, and `1.2` would be kept for "recent activity", not
    # "active jobs". This case tests the cleanup, so the job keeps no deadline; job timeouts have their own cases.
    engine._watch_deadline = no_deadline  # type: ignore[method-assign]  # noqa: SLF001
    root = team_root(gw)
    a = caller(key)
    await engine.start()
    try:
        idle = await engine.submit(a, SubmitRequest(text="echo idle", name="t49-idle", runtime="fake"))
        busy = await engine.submit(a, SubmitRequest(text="wait", name="t49-busy", runtime="fake"))
        assert (idle.team, busy.team) == ("1.1", "1.2")
        await engine.wait(a, jobs=[idle.job], timeout_s=30)
        await until(lambda: _is(engine, a, busy.job, "running"))
        unknown = root / "9.9"
        unknown.mkdir()
        (unknown / MARKER).write_text("x")
        os.utime(unknown, (time.time() - 3 * 86400,) * 2)
        (root / "8.8").mkdir()
        target = tmp_path / "keep"
        target.mkdir()
        (target / MARKER).write_text("x")
        (root / "7.7").symlink_to(target)
        offset[0] = 2 * 86400
        results = {r.team: r for r in await engine.clean_team_folders()}
        assert results["1.1"].removed and results["9.9"].removed
        assert not (root / "1.1").exists() and not unknown.exists()
        assert not results["1.2"].removed and results["1.2"].reason == "active jobs" and (root / "1.2").is_dir()
        assert not results["8.8"].removed and results["8.8"].reason == "no marker file"
        assert not results["7.7"].removed and results["7.7"].reason == "symlink" and (target / MARKER).is_file()
        assert (store.session(idle.session) or {})["archived"]
        audit = store._q("SELECT target FROM audit WHERE action = 'workspace:clean'")  # noqa: SLF001
        assert sorted(r["target"] for r in audit) == ["1.1", "9.9"]
        follow = await engine.submit(a, SubmitRequest(text="echo again", session=idle.session))
        assert (root / "1.1" / MARKER).is_file()
        out = await engine.wait(a, jobs=[follow.job], timeout_s=30)
        assert out["finished"][0]["state"] == "done"
    finally:
        await engine.close()
        store.close()


def test_t0203_50_admin_teams_clean(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    root = team_root(gw)
    with gw.client(gw.key(tools="simple")) as client:
        first = run(client, None, "echo a", name="t50-a")
        client.wait_job(first["job"])
    code, out, _ = gw.admin("teams", "clean", "--team", "1.1")
    assert code == 0 and "kept 1.1: recent activity" in out and (root / "1.1").is_dir()
    gw.advance(8 * 86400)
    code, out, _ = gw.admin("teams", "clean", "--dry-run", "--json")
    data = json.loads(out)
    assert code == 0 and data["teams"][0]["reason"] == "dry run (idle)" and (root / "1.1").is_dir()
    gw.advance(-8 * 86400)
    code, out, _ = gw.admin("teams", "clean", "--team", "1.1", "--force")
    assert code == 0 and "removed 1.1" in out and not (root / "1.1").exists()
    audit = gw.query("SELECT target FROM audit WHERE action = 'admin:workspace-clean'")
    assert [r["target"] for r in audit] == ["1.1"]
    assert gw.admin("teams", "clean", "--team", "9.9")[0] == 3
    assert gw.admin("teams", "clean", "--team", "x")[0] == 2
    off = gateway_factory(config={"workspaces": {"enabled": False}}, start=False)
    assert off.admin("teams", "clean")[0] == 2


def test_t0203_51_team_named_folder(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    root = team_root(gw)
    project = os.path.realpath(workdir)
    with gw.client(gw.key(tools="simple")) as client:
        first = run(client, workdir, "echo a", name="t51-a")
        later = run(client, None, "echo b", team="1.1", name="t51-b")
        assert later["team"] == "1.1" and os.path.realpath(later["cwd"]) == project, later
        assert not (root / "1.1").exists()
        opened = run(client, None, "echo c", name="t51-c")
        assert opened["team"] == "1.2" and opened["cwd"] == str(root / "1.2")
        other = workdir / "other"
        other.mkdir()
        named = run(client, other, "echo d", team="1.2", name="t51-d")
        last = run(client, None, "echo e", team="1.2", name="t51-e")
        assert os.path.realpath(last["cwd"]) == os.path.realpath(other), last
        for receipt in (first, later, opened, named, last):
            assert client.wait_job(receipt["job"])["state"] == "done", receipt
        shutil.rmtree(root / "1.2")                                             # as the cleanup would
        back = run(client, root / "1.2", "echo f", team="1.2", name="t51-f")    # back to the team folder
        assert back["cwd"] == str(root / "1.2") and (root / "1.2" / MARKER).is_file(), back
        again = run(client, None, "echo g", team="1.2", name="t51-g")
        assert again["cwd"] == str(root / "1.2"), again
        for receipt in (back, again):
            assert client.wait_job(receipt["job"])["state"] == "done", receipt
    off = gateway_factory(config={"workspaces": {"enabled": False}})
    with off.client(off.key(tools="simple")) as client:
        first = run(client, workdir, "echo a", name="t51-off-a")
        later = run(client, None, "echo b", team=first["team"], name="t51-off-b")
        assert os.path.realpath(later["cwd"]) == project, later
        client.wait_job(later["job"])


def test_t0203_60_stateless_handles(gateway: Gateway, workdir: Path) -> None:
    """MCP service layout v3, Both modes: a job handle is a secure random value, its row is stored before the
    receipt, the record is reached only by the verified client that owns it, and results carry a time to live."""
    with gateway.client(gateway.key(tools="simple")) as a, gateway.client(gateway.key(tools="simple")) as b:
        receipts = [run(a, workdir, f"echo h{n}", name=f"t60-{n}") for n in range(3)]
        handles = [r["job"] for r in receipts]
        assert all(re.fullmatch(r"job_[0-9a-f]{16}", h) for h in handles) and len(set(handles)) == 3
        sessions = [r["session"] for r in receipts]
        assert all(re.fullmatch(r"ses_[0-9a-f]{16}", s) for s in sessions)
        for handle in handles:   # committed before the receipt returned
            assert gateway.query("SELECT id FROM jobs WHERE id = ?", (handle,)), handle
        for handle in handles:
            assert a.wait_job(handle)["state"] == "done"
            for tool, args in (("status", {"job": handle}), ("wait", {"jobs": [handle], "timeout_s": 1})):
                assert err(b.call(tool, args))["code"] == "not_found", tool
    ttl = int(load_settings(gateway.config_path).results["ttl_s"])
    assert ttl == 604800   # results live 7 days by default ([results].ttl_s), then the job record expires
