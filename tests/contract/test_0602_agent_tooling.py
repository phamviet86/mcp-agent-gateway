"""Contract tests for position 0602 (agent tooling): tests/cases/0602/README.md.

Each test runs against a real `mcp-gateway serve` on 127.0.0.1 with the fake runtimes; tests that take the
`mcp_client` fixture run once per MCP revision.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from conftest import FAKE_AGENT, PUBLIC, WORK, Gateway, assign, group_alive, pid_alive, wait_for, wait_running
from gw_testkit.mcp import REV_NEW, REV_OLD, REVISIONS, McpClient, RpcError, parse_sse

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker

TOOL_ORDER = ["assign", "steer", "interrupt", "list", "result", "transcript", "archive", "unarchive", "delete",
              "prune", "catalog", "peers"]
READ_TOOLS = ["list", "result", "transcript", "catalog", "peers"]


def err(res: dict) -> dict:
    return res.get("error") or {}


# ---- tool cases ---------------------------------------------------------------------------------------


def test_t0602_01_assign_plain(mcp_client: McpClient, workdir: Path) -> None:
    start = time.monotonic()
    receipt = assign(mcp_client, workdir, "echo hi", name="hi")
    assert time.monotonic() - start < 2
    assert receipt["state"] == "queued" and receipt["job"].startswith("job_") and receipt["session"].startswith("ses_")
    assert receipt["cwd"] == os.path.realpath(workdir)
    record = mcp_client.wait_job(receipt["job"])
    assert record["state"] == "done" and record["answer"] == "echo: hi"


def test_t0602_02_followup_queues(mcp_client: McpClient, workdir: Path) -> None:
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


def test_t0602_03_followup_mismatch(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    first = assign(mcp_client, workdir, "echo a")
    mcp_client.wait_job(first["job"])
    other = WORK / f"o-{secrets.token_hex(3)}"
    other.mkdir()
    for field, value in (("runtime", "fake-bare"), ("cwd", str(other))):
        res = mcp_client.call("assign", {"session": first["session"], "text": "echo b", field: value})
        assert err(res)["code"] == "invalid_argument" and err(res)["field"] == field
    assert len(gateway.query("SELECT id FROM jobs WHERE session = ?", (first["session"],))) == 1


def test_t0602_04_cwd_rules(gateway_factory, workdir: Path, revision: str) -> None:
    data_dir = WORK / f"gwdata-{secrets.token_hex(3)}"
    gateway = gateway_factory(config={"data_dir": str(data_dir)})
    with gateway.client(gateway.key(), revision) as client:
        res = assign(client, Path("relative/path"), "echo x")
        assert err(res)["code"] == "invalid_argument" and err(res)["field"] == "cwd"
        link = workdir / "etc-link"
        link.symlink_to("/etc")
        cases = [(workdir / "missing", "not a directory"), (Path("/tmp"), "outside allowed roots"),
                 (link, "outside allowed roots"), (data_dir, "gateway directory")]
        for path, reason in cases:
            res = assign(client, path, "echo x")
            assert err(res)["code"] == "cwd_not_allowed" and err(res)["reason"] == reason, (path, res)


def test_t0602_05_shared_cwd_warning(mcp_client: McpClient, workdir: Path) -> None:
    first = assign(mcp_client, workdir, "wait", name="first")
    wait_running(mcp_client, first["job"])
    second = assign(mcp_client, workdir, "echo b", name="second")
    assert second["state"] == "queued"
    assert any("first" in w for w in second["warnings"])
    mcp_client.call("interrupt", {"session": first["session"]})


def test_t0602_06_bad_model(mcp_client: McpClient, workdir: Path) -> None:
    res = assign(mcp_client, workdir, "echo x", model="nope")
    assert err(res)["code"] == "invalid_argument"
    assert "fake-small" in err(res)["message"] and "fake-large" in err(res)["message"]


def test_t0602_07_steer(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, job["job"])
    res = mcp_client.call("steer", {"session": job["session"], "text": "extra"})
    assert res == {"job": job["job"], "method": "steer"}
    mcp_client.call("steer", {"session": job["session"], "text": "release"})
    record = mcp_client.wait_job(job["job"])
    assert "steered: extra" in record["answer"]
    events = mcp_client.call("transcript", {"session": job["session"]})["events"]
    assert any(e["kind"] == "user_message" and e.get("steered") is True and e.get("text") == "extra" for e in events)


def test_t0602_08_steer_unsupported(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "sleep 3", runtime="fake-bare")
    wait_running(mcp_client, job["job"])
    res = err(mcp_client.call("steer", {"session": job["session"], "text": "x"}))
    assert res["code"] == "unsupported" and res["runtime"] == "fake-bare" and res["operation"] == "steer"
    assert "assign" in res["advice"]
    mcp_client.wait_job(job["job"])


def test_t0602_09_interrupt_cascade(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "delegate fake wait")
    wait_running(mcp_client, root["job"])
    child = wait_for(lambda: gateway.query("SELECT id, state FROM jobs WHERE parent_job = ? AND state = 'running'",
                                           (root["job"],)))[0]["id"]
    start = time.monotonic()
    res = mcp_client.call("interrupt", {"session": root["session"], "cascade": True})
    assert time.monotonic() - start < 25
    assert set(res["interrupted"]) == {root["job"], child}
    assert mcp_client.wait_job(root["job"], timeout=25)["state"] == "interrupted"
    assert wait_for(lambda: gateway.query("SELECT state FROM jobs WHERE id = ?", (child,))[0]["state"]
                    == "interrupted", 25)


def test_t0602_10_interrupt_idle_and_bare(mcp_client: McpClient, workdir: Path) -> None:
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


def test_t0602_11_list(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


def test_t0602_12_result(mcp_client: McpClient, workdir: Path) -> None:
    a = assign(mcp_client, workdir, "echo one")
    mcp_client.wait_job(a["job"])
    b = mcp_client.call("assign", {"session": a["session"], "text": "echo two"})
    mcp_client.wait_job(b["job"])
    assert mcp_client.call("result", {"job": a["job"]})["answer"] == "echo: one"
    latest = mcp_client.call("result", {"session": a["session"]})
    assert latest["job"] == b["job"] and latest["jobs"] == [a["job"], b["job"]]
    assert err(mcp_client.call("result", {"job": a["job"], "session": a["session"]}))["code"] == "invalid_argument"
    assert err(mcp_client.call("result", {}))["code"] == "invalid_argument"


def test_t0602_13_transcript(mcp_client: McpClient, workdir: Path) -> None:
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


def test_t0602_14_archive(mcp_client: McpClient, workdir: Path) -> None:
    idle = assign(mcp_client, workdir, "echo a")
    mcp_client.wait_job(idle["job"])
    assert mcp_client.call("archive", {"session": idle["session"]})["method"] == "archive"
    busy = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, busy["job"])
    assert err(mcp_client.call("archive", {"session": busy["session"]}))["code"] == "conflict"
    mcp_client.call("interrupt", {"session": busy["session"]})


def test_t0602_15_unarchive(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "echo a", name="back")
    mcp_client.wait_job(job["job"])
    mcp_client.call("archive", {"session": job["session"]})
    assert "back" not in [s["name"] for s in mcp_client.call("list")["sessions"]]
    assert mcp_client.call("unarchive", {"session": "back"})["method"] == "unarchive"
    assert "back" in [s["name"] for s in mcp_client.call("list")["sessions"]]


def test_t0602_16_delete(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "write a.txt hello")
    mcp_client.wait_job(job["job"])
    res = mcp_client.call("delete", {"session": job["session"]})
    assert res["method"] == "delete"
    assert job["session"] not in [s["id"] for s in mcp_client.call("list")["sessions"]]
    assert gateway.query("SELECT id FROM jobs WHERE session = ?", (job["session"],)) == []
    assert gateway.query("SELECT id FROM events WHERE job = ?", (job["job"],)) == []
    assert gateway.query("SELECT id FROM audit WHERE target = ?", (job["session"],))
    assert (workdir / "a.txt").read_text() == "hello"


def test_t0602_17_prune(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


def test_t0602_18_catalog(gateway_factory, workdir: Path, revision: str) -> None:
    gw = gateway_factory(env={"GW_FAKE_LOGGED_IN_FAKE_BARE": "0"})
    with gw.client(gw.key(), revision) as client:
        cat = client.call("catalog")
        for name in ("fake", "fake-bare"):
            entry = cat["runtimes"][name]
            for field in ("version", "logged_in", "supports", "models"):
                assert field in entry
            assert "sandbox" not in entry   # decision 11: sandbox status belongs to each runtime CLI
        assert cat["limits"] == {"depth": 2, "fanout": 4, "concurrent_per_root": 8, "job_timeout_s": 3600,
                                 "root_budget_s": 7200, "max_running": 4}
        assert cat["runtimes"]["fake"]["disabled"] is False
        assert cat["runtimes"]["fake-bare"]["disabled"] is True
        assert cat["runtimes"]["fake-bare"]["disabled_reason"] == "not logged in"
        assert not any("sandbox" in w for w in cat["warnings"])
        assert cat["revision"] == revision and cat["tasks"] is True and cat["paused"] is False
        res = assign(client, workdir, "echo x", runtime="fake-bare")
        assert err(res)["code"] == "disabled_runtime" and err(res)["reason"] == "not logged in"


def test_t0602_19_tools_list_scopes(gateway: Gateway, workdir: Path, revision: str) -> None:
    with gateway.client(gateway.key("read"), revision) as client:
        assert [t["name"] for t in client.list_tools()] == READ_TOOLS
        assert err(assign(client, workdir, "echo x"))["code"] == "insufficient_scope"
    with gateway.client(gateway.key("read run"), revision) as client:
        tools = client.list_tools()
        assert [t["name"] for t in tools] == TOOL_ORDER
        for tool in tools:
            assert tool["inputSchema"]["type"] == "object"
            assert tool["inputSchema"]["additionalProperties"] is False
            assert "outputSchema" in tool


def test_t0602_20_foreign_handles(gateway: Gateway, workdir: Path, revision: str) -> None:
    with gateway.client(gateway.key(), revision, tasks=True) as owner:
        receipt = owner.call_raw("assign", {"name": "mine", "cwd": str(workdir), "text": "wait"}, task=True)
        task_id = receipt.get("taskId") or receipt["task"]["taskId"]
        session = owner.call("list")["sessions"][0]
        job = session["unfinished_jobs"][0]["id"]
        wait_running(owner, job)
        with gateway.client(gateway.key(principal="other"), revision) as other:
            calls = [("steer", {"session": session["id"], "text": "x"}), ("interrupt", {"session": "mine"}),
                     ("result", {"job": job}), ("result", {"session": session["id"]}),
                     ("transcript", {"session": session["id"]}), ("archive", {"session": session["id"]}),
                     ("unarchive", {"session": session["id"]}), ("delete", {"session": session["id"]}),
                     ("peers", {"job": job}),
                     ("assign", {"session": session["id"], "text": "echo x"})]
            for tool, args in calls:
                assert err(other.call(tool, args))["code"] == "not_found", tool
            for method in ("tasks/get", "tasks/cancel"):
                with pytest.raises(RpcError) as info:
                    other.request(method, {"taskId": task_id})
                assert info.value.code == -32602
        assert owner.call("result", {"job": job})["state"] == "running"
        owner.call("interrupt", {"session": "mine"})


# ---- HTTP face cases ----------------------------------------------------------------------------------


def listening_addresses(port: int) -> set[str]:
    out: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            local, state = parts[1], parts[3]
            addr, hex_port = local.rsplit(":", 1)
            if state == "0A" and int(hex_port, 16) == port:
                if len(addr) == 8:
                    out.add(socket.inet_ntoa(bytes.fromhex(addr)[::-1]))
                else:
                    out.add(addr)
    return out


def test_t0602_21_bind_address(gateway_factory) -> None:
    bad = gateway_factory(config={"host": "0.0.0.0"}, start=False)
    bad.start(wait=False)
    assert bad.proc is not None
    assert bad.proc.wait(20) == 2
    assert "host" in bad.logs()
    good = gateway_factory()
    assert listening_addresses(good.port) == {"127.0.0.1"}


def test_t0602_22_host_header(gateway: Gateway) -> None:
    key = gateway.key()
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": REV_NEW}}}
    with httpx.Client(timeout=10, trust_env=False) as http:
        for auth in ({}, {"Authorization": f"Bearer {key}"}):
            assert http.post(gateway.url, json=body, headers={"Host": "evil.test", **auth}).status_code == 421
        for host in (gateway.host, f"localhost:{gateway.port}", PUBLIC):
            resp = http.post(gateway.url, json=body, headers={"Host": host, "Authorization": f"Bearer {key}"})
            assert resp.status_code == 200 and "result" in resp.json(), host


def test_t0602_23_origin(gateway: Gateway) -> None:
    key = gateway.key()
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": REV_NEW}}}
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(timeout=10, trust_env=False) as http:
        assert http.post(gateway.url, json=body, headers={**headers, "Origin": "https://evil.test"}).status_code == 403
        assert http.post(gateway.url, json=body, headers=headers).status_code == 200
        assert http.post(gateway.url, json=body,
                         headers={**headers, "Origin": "https://client.example.test"}).status_code == 200


def test_t0602_24_unauthorized(http: httpx.Client) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
    resp = http.post("/mcp", json=body)
    assert resp.status_code == 401 and resp.headers["www-authenticate"].startswith('Bearer realm="mcp"')
    resp = http.post("/mcp", json=body, headers={"Authorization": "Bearer gwk_00000000_" + "x" * 43})
    assert resp.status_code == 401 and 'error="invalid_token"' in resp.headers["www-authenticate"]


def test_t0602_25_methods_and_paths(http: httpx.Client) -> None:
    assert http.get("/mcp").status_code == 405
    assert http.delete("/mcp").status_code == 405
    assert http.post("/sse").status_code == 404


def test_t0602_26_rate_limit(gateway_factory, workdir: Path, revision: str) -> None:
    gw = gateway_factory(config={"limits": {"assign_per_min": 2, "calls_per_min": 1000}})
    with gw.client(gw.key(), revision) as client:
        assert "job" in assign(client, workdir, "echo 1")
        assert "job" in assign(client, workdir, "echo 2")
        third = err(assign(client, workdir, "echo 3"))
        assert third["code"] == "rate_limited" and third["retry_after_s"] >= 1


def test_t0602_27_healthz(gateway: Gateway, http: httpx.Client) -> None:
    resp = http.get("/healthz")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}
    db = gateway.data_dir / "gateway.db"
    os.chmod(db, 0o000)
    try:
        resp = wait_for(lambda: (r := http.get("/healthz")).status_code == 503 and r, 10)
        assert resp.json() == {"status": "degraded"}
    finally:
        os.chmod(db, 0o600)


def test_t0602_28_extra_field(mcp_client: McpClient, workdir: Path) -> None:
    res = err(assign(mcp_client, workdir, "echo x", foo=1))
    assert res["code"] == "invalid_argument" and res["field"] == "foo"


def test_t0602_29_capability_token_host(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job = assign(mcp_client, workdir, "token-file tok.json\nwait")
    wait_for(lambda: (workdir / "tok.json").exists())
    token = json.loads((workdir / "tok.json").read_text())["token"]
    assert token and token.startswith("gwc_")
    with gateway.client(token, REV_NEW) as worker:
        assert "runtimes" in worker.call("catalog")
    with gateway.client(token, REV_NEW, headers={"Host": PUBLIC}) as remote:
        resp = remote.raw("tools/call", {"name": "catalog", "arguments": {}})
        assert resp.status_code == 401 and 'error="invalid_token"' in resp.headers["www-authenticate"]
    mcp_client.call("interrupt", {"session": job["session"]})


def read_stream(client: McpClient, task_id: str, timeout: float) -> tuple[list[float], str]:
    body, extra = client.body("tasks/result", {"taskId": task_id})
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": f"Bearer {client.token}", **client.headers, **extra}
    pings: list[float] = []
    chunks: list[str] = []
    start = time.monotonic()
    with httpx.Client(timeout=timeout, trust_env=False) as http, \
            http.stream("POST", client.url, json=body, headers=headers) as resp:
        assert resp.status_code == 200
        assert resp.headers["x-accel-buffering"] == "no"
        for line in resp.iter_lines():
            if line.startswith(": ping"):
                pings.append(time.monotonic() - start)
            chunks.append(line)
    return pings, "\n".join(chunks)


@pytest.mark.timeout(300)
def test_t0602_30_tasks_result_keepalive(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(), REV_OLD, tasks=True) as client:
        res = client.call_raw("assign", {"name": "long", "cwd": str(workdir), "text": "sleep 40"}, task=True)
        start = time.monotonic()
        pings, text = read_stream(client, res["task"]["taskId"], 90)
        total = time.monotonic() - start
    marks = [0.0, *pings, total]
    assert len(pings) >= 2
    assert max(b - a for a, b in zip(marks, marks[1:], strict=False)) <= 16.5
    final = parse_sse(text)[-1]["result"]
    assert final["structuredContent"]["state"] == "done"


# ---- revision and task cases --------------------------------------------------------------------------


@pytest.fixture
def task_client(gateway: Gateway):
    with gateway.client(gateway.key(), REV_NEW, tasks=True) as client:
        yield client


def new_task(client: McpClient, workdir: Path, text: str) -> dict:
    return client.call_raw("assign", {"name": f"t-{secrets.token_hex(3)}", "cwd": str(workdir), "text": text})


def test_t0602_31_task_created(task_client: McpClient, workdir: Path) -> None:
    task = new_task(task_client, workdir, "sleep 2")
    assert task["resultType"] == "task" and task["status"] == "working"
    assert task["pollIntervalMs"] == 10000 and task["ttlMs"] == 604800000
    got = task_client.request("tasks/get", {"taskId": task["taskId"]})
    assert got["taskId"] == task["taskId"] and got["status"] == "working"


def test_t0602_32_task_completed(task_client: McpClient, workdir: Path) -> None:
    task = new_task(task_client, workdir, "echo done")
    final = task_client.wait_task(task["taskId"], ("completed",))
    record = final["result"]["structuredContent"]
    assert record == task_client.call("result", {"job": record["job"]})
    assert json.loads(final["result"]["content"][0]["text"]) == record
    assert final["result"]["isError"] is False and record["answer"] == "echo: done"


def test_t0602_33_task_input_required(task_client: McpClient, workdir: Path) -> None:
    task = new_task(task_client, workdir, "ask Which port?")
    waiting = task_client.wait_task(task["taskId"], ("input_required",))
    keys = list(waiting["inputRequests"])
    assert len(keys) == 1 and re.fullmatch(r"q-job_[0-9a-f]{16}-1", keys[0])
    first_job = keys[0][2:-2]
    ack = task_client.request("tasks/update", {"taskId": task["taskId"],
                                               "inputResponses": {keys[0]: {"action": "accept",
                                                                            "content": {"answer": "8080"}}}})
    assert ack.get("resultType") == "complete"
    assert task_client.request("tasks/get", {"taskId": task["taskId"]})["status"] in ("working", "completed")
    final = task_client.wait_task(task["taskId"], ("completed",))
    record = final["result"]["structuredContent"]
    assert record["job"] != first_job and record["state"] == "done"
    first = task_client.call("result", {"job": first_job})
    assert record["session"] == first["session"]
    assert "8080" in record["answer"] and "Which port?" in record["answer"]


def test_t0602_34_task_failed(task_client: McpClient, workdir: Path) -> None:
    task = new_task(task_client, workdir, "fail boom")
    final = task_client.wait_task(task["taskId"], ("completed",))
    assert final["result"]["isError"] is True
    error = final["result"]["structuredContent"]["error"]
    assert error["code"] == "runtime_failed" and error["message"] == "boom"


def test_t0602_35_task_cancel(task_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    task = new_task(task_client, workdir, "delegate fake wait")
    child = wait_for(lambda: gateway.query("SELECT j.id, j.parent_job FROM jobs j WHERE j.parent_job IS NOT NULL "
                                           "AND j.state = 'running'"))[0]
    ack = task_client.request("tasks/cancel", {"taskId": task["taskId"]})
    assert ack.get("resultType") == "complete"
    assert task_client.wait_task(task["taskId"], ("cancelled",))["status"] == "cancelled"
    for job in (child["parent_job"], child["id"]):
        assert wait_for(lambda j=job: gateway.query("SELECT state FROM jobs WHERE id = ?", (j,))[0]["state"]
                        == "interrupted", 25)


def test_t0602_36_removed_methods(task_client: McpClient) -> None:
    for method in ("tasks/result", "tasks/list"):
        with pytest.raises(RpcError) as info:
            task_client.request(method, {"taskId": "tsk_" + "0" * 32})
        assert info.value.code == -32601


def test_t0602_37_old_revision_tasks(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(), REV_OLD, tasks=True) as client:
        init = client.initialize()
        assert "mcp-session-id" not in {k.lower() for k in client.last_initialize_response.headers}
        assert init["capabilities"]["tasks"]["requests"]["tools"]["call"] == {}
        assert "list" in init["capabilities"]["tasks"] and "cancel" in init["capabilities"]["tasks"]
        tools = {t["name"]: t for t in client.list_tools()}
        assert tools["assign"]["execution"]["taskSupport"] == "optional"
        assert all("execution" not in t for n, t in tools.items() if n != "assign")
        res = client.call_raw("assign", {"name": "old", "cwd": str(workdir), "text": "echo x"}, task=True)
        task = res["task"]
        assert task["taskId"].startswith("tsk_") and task["status"] == "working"
        assert task["ttl"] == 600000 and task["pollInterval"] == 10000


def test_t0602_38_old_tasks_result(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(), REV_OLD, tasks=True) as client:
        res = client.call_raw("assign", {"name": "blk", "cwd": str(workdir), "text": "sleep 2"}, task=True)
        start = time.monotonic()
        result = client.request("tasks/result", {"taskId": res["task"]["taskId"]}, timeout=60)
        assert time.monotonic() - start >= 1.0
        assert result["structuredContent"]["state"] == "done" and result["isError"] is False


def test_t0602_39_old_tasks_list(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(), REV_OLD, tasks=True) as owner, \
            gateway.client(gateway.key(principal="other"), REV_OLD, tasks=True) as other:
        mine = owner.call_raw("assign", {"name": "o1", "cwd": str(workdir), "text": "echo a"}, task=True)
        theirs = other.call_raw("assign", {"name": "o2", "cwd": str(workdir), "text": "echo b"}, task=True)
        assert [t["taskId"] for t in owner.request("tasks/list")["tasks"]] == [mine["task"]["taskId"]]
        assert [t["taskId"] for t in other.request("tasks/list")["tasks"]] == [theirs["task"]["taskId"]]


def test_t0602_40_old_task_failed(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(), REV_OLD, tasks=True) as client:
        res = client.call_raw("assign", {"name": "f", "cwd": str(workdir), "text": "fail boom"}, task=True)
        assert client.wait_task(res["task"]["taskId"], ("failed", "completed"))["status"] == "failed"


def test_t0602_41_unsupported_version(gateway: Gateway) -> None:
    with gateway.client(gateway.key(), "1900-01-01") as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "1900-01-01"}}}
        data = client.post(body).json()
    assert data["error"]["code"] == -32022
    assert data["error"]["data"]["supported"] == ["2026-07-28", "2025-11-25"]


def test_t0602_42_restart_recovery(gateway: Gateway, workdir: Path, revision: str) -> None:
    key = gateway.key()
    with gateway.client(key, revision, tasks=True) as client:
        res = client.call_raw("assign", {"name": "rs", "cwd": str(workdir), "text": "wait"}, task=True)
        task_id = res.get("taskId") or res["task"]["taskId"]
        job = client.call("list")["sessions"][0]["unfinished_jobs"][0]["id"]
        wait_running(client, job)
    wait_for(lambda: gateway.query("SELECT vendor_id FROM sessions WHERE name = 'rs'")[0]["vendor_id"])
    pgid = wait_for(lambda: gateway.query("SELECT pgid FROM jobs WHERE id = ?", (job,))[0]["pgid"])
    gateway.restart(signal.SIGKILL)
    with gateway.client(key, revision, tasks=True) as client:
        record = client.call("result", {"job": job})
        assert record["state"] == "failed" and record["error"]["code"] == "gateway_restart"
        task = client.request("tasks/get", {"taskId": task_id})
        assert task["status"] in ("completed", "failed")
        assert wait_for(lambda: not group_alive(pgid), 20)
    with gateway.client(key, revision) as client:
        follow = client.call("assign", {"session": "rs", "text": "echo again"})
        assert "resumed: 2" in client.wait_job(follow["job"])["answer"]


# ---- delegation cases ---------------------------------------------------------------------------------


def children_of(gateway: Gateway, job: str) -> list[dict]:
    return gateway.query("SELECT j.*, s.cwd FROM jobs j JOIN sessions s ON s.id = j.session WHERE parent_job = ? "
                         "ORDER BY j.created_at", (job,))


def test_t0602_43_delegate(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "delegate fake-bare echo child")
    record = mcp_client.wait_job(root["job"])
    assert "echo: child" in record["answer"]
    (child,) = children_of(gateway, root["job"])
    assert child["depth"] == 2 and child["cwd"] == os.path.realpath(workdir)
    child_record = mcp_client.call("result", {"job": child["id"]})
    assert child_record["parent_job"] == root["job"] and child_record["depth"] == 2


def test_t0602_44_no_grandchild(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "delegate fake delegate fake echo x")
    record = mcp_client.wait_job(root["job"])
    assert "unset token" in record["answer"]
    (child,) = children_of(gateway, root["job"])
    assert children_of(gateway, child["id"]) == []


def test_t0602_45_fanout(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "\n".join(["spawn fake echo c"] * 5))
    record = mcp_client.wait_job(root["job"])
    assert len(children_of(gateway, root["job"])) == 4
    assert "spawn: error limit_exceeded" in record["answer"]
    audit = gateway.query("SELECT detail FROM audit WHERE action = 'tool:assign' AND outcome = 'limit_exceeded'")
    assert audit


def test_t0602_46_concurrent_per_root(gateway_factory, workdir: Path, revision: str) -> None:
    gw = gateway_factory(config={"limits": {"concurrent_per_root": 3, "calls_per_min": 100000,
                                            "assign_per_min": 100000}})
    with gw.client(gw.key(), revision) as client:
        root = assign(client, workdir, "spawn fake wait\nspawn fake wait\nsleep 2\nspawn fake echo third")
        record = client.wait_job(root["job"])
        assert "spawn: error limit_exceeded" in record["answer"]
        rows = gw.query("SELECT detail FROM audit WHERE action = 'tool:assign' AND outcome = 'limit_exceeded'")
        assert rows
        for child in children_of(gw, root["job"]):
            client.call("interrupt", {"session": child["session"]})


def test_t0602_47_budget(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "token-file root.json\nspawn fake wait\nwait", budget_s=120)
    wait_running(mcp_client, root["job"])
    (child,) = wait_for(lambda: children_of(gateway, root["job"]))
    wait_for(lambda: gateway.query("SELECT deadline_at FROM jobs WHERE id = ?", (child["id"],))[0]["deadline_at"])
    root_start = gateway.query("SELECT started_at FROM jobs WHERE id = ?", (root["job"],))[0]["started_at"]
    child_deadline = gateway.query("SELECT deadline_at FROM jobs WHERE id = ?", (child["id"],))[0]["deadline_at"]
    assert abs(child_deadline - (root_start + 120)) < 0.01
    token = json.loads((workdir / "root.json").read_text())["token"]
    gateway.advance(90)
    with gateway.client(token, REV_NEW) as worker:
        res = err(worker.call("assign", {"name": "late", "text": "echo late"}))
    assert res["code"] == "limit_exceeded" and res["limit"] == "budget"
    mcp_client.call("interrupt", {"session": root["session"]})


def worker_token(client: McpClient, workdir: Path, text: str = "wait", **extra) -> tuple[dict, str]:
    name = f"tok-{secrets.token_hex(3)}"
    job = assign(client, workdir, f"token-file {name}.json\n{text}", name=name, **extra)
    wait_for(lambda: (workdir / f"{name}.json").exists())
    return job, json.loads((workdir / f"{name}.json").read_text())["token"]


def test_t0602_48_cycle(gateway_factory, workdir: Path, revision: str) -> None:
    gw = gateway_factory(config={"limits": {"depth": 3, "calls_per_min": 100000, "assign_per_min": 100000}})
    with gw.client(gw.key(), revision) as client:
        root = assign(client, workdir, "spawn fake token-file child.json\\nwait\nwait", name="rootsess")
        wait_for(lambda: (workdir / "child.json").exists())
        token = json.loads((workdir / "child.json").read_text())["token"]
        with gw.client(token, REV_NEW) as worker:
            res = err(worker.call("assign", {"session": root["session"], "text": "echo loop"}))
        assert res["code"] == "limit_exceeded" and res["limit"] == "cycle"
        client.call("interrupt", {"session": root["session"]})


def test_t0602_49_cross_tree(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    tree1, token = worker_token(mcp_client, workdir)
    tree2 = assign(mcp_client, workdir, "wait")
    wait_running(mcp_client, tree2["job"])
    with gateway.client(token, REV_NEW) as worker:
        assert err(worker.call("steer", {"session": tree2["session"], "text": "x"}))["code"] == "not_found"
        assert err(worker.call("result", {"job": tree2["job"]}))["code"] == "not_found"
    for job in (tree1, tree2):
        mcp_client.call("interrupt", {"session": job["session"]})


@pytest.mark.live
def test_t0602_50_real_clients() -> None:
    """Claude Code, Codex, and the claude.ai connector against a real gateway: needs real clients."""


def test_t0602_51_child_cwd_outside(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job, token = worker_token(mcp_client, workdir)
    with gateway.client(token, REV_NEW) as worker:
        res = err(worker.call("assign", {"name": "out", "cwd": "/tmp", "text": "echo x"}))
    assert res["code"] == "cwd_not_allowed"
    mcp_client.call("interrupt", {"session": job["session"]})


def test_t0602_52_depth2_no_token(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    root = assign(mcp_client, workdir, "delegate fake probe-env GW_CAP_TOKEN")
    record = mcp_client.wait_job(root["job"])
    assert "delegate: unset" in record["answer"]
    (child,) = children_of(gateway, root["job"])
    assert gateway.query("SELECT token_id FROM capabilities WHERE job = ?", (child["id"],)) == []


def test_t0602_53_finished_token(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job, token = worker_token(mcp_client, workdir, text="echo done")
    mcp_client.wait_job(job["job"])
    with gateway.client(token, REV_NEW) as worker:
        resp = worker.raw("tools/call", {"name": "catalog", "arguments": {}})
    assert resp.status_code == 401 and 'error="invalid_token"' in resp.headers["www-authenticate"]


def test_t0602_54_timeout(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


# ---- pause and audit cases ----------------------------------------------------------------------------


def test_t0602_55_pause(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


def test_t0602_56_pause_survives_restart(gateway: Gateway, workdir: Path) -> None:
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


def test_t0602_57_audit_rows(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key()
    key_id = key.split("_")[1]
    with gateway.client(key) as client:
        job = assign(client, workdir, "echo gwk_deadbeef_secretvalue", name="aud")
        client.wait_job(job["job"])
    rows = gateway.query("SELECT * FROM audit WHERE action = 'tool:assign'")
    assert len(rows) == 1
    row = rows[0]
    assert row["principal"] == "owner" and row["key_id"] == key_id and row["outcome"] == "ok"
    assert row["correlation_id"]
    detail = json.dumps(row["detail"])
    assert "gwk_deadbeef_secretvalue" not in detail and "[redacted]" in detail
    dump = gateway.store().dump_all_text()
    assert key not in dump and key.split("_", 2)[2] not in dump and "Bearer gw" not in dump


# ---- permission request case (decision 11) -------------------------------------------------------------


def test_t0602_58_permission_request_needs_input(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


# ---- optional auto approval per runtime (decision 12) ---------------------------------------------------

AUTO_RUNTIMES = {"runtimes": {"fake": {"cli": FAKE_AGENT, "approvals": "auto"}, "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}}


def test_t0602_59_catalog_approvals(gateway_factory, revision: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config=AUTO_RUNTIMES)
    with gw.client(gw.key("read"), revision) as client:
        runtimes = client.call("catalog")["runtimes"]
    # the key absent means "cli"
    assert runtimes["fake"]["approvals"] == "auto" and runtimes["fake-bare"]["approvals"] == "cli"


def test_t0602_60_auto_approvals_job_done(gateway_factory, workdir: Path, revision: str) -> None:  # type: ignore[no-untyped-def]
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


# ---- default runtime skips a missing CLI ---------------------------------------------------------------------

def test_t0602_61_default_runtime_skips_missing_cli(gateway_factory, workdir: Path, revision: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"runtimes": {"fake": {"cli": "/opt/not-installed/fake-agent"},
                                              "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}})
    with gw.client(gw.key(), revision) as client:
        assert client.call("catalog")["runtimes"]["fake"]["disabled"] is True
        job = assign(client, workdir, "echo picked")
        assert client.wait_job(job["job"])["state"] == "done"
    assert gw.query("SELECT runtime FROM sessions WHERE id = ?", (job["session"],))[0]["runtime"] == "fake-bare"


# ---- background work (stack decision 15) -------------------------------------------------------------------

def test_t0602_62_job_waits_for_background_work(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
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


def test_t0602_63_interrupt_stops_background_work(mcp_client: McpClient, workdir: Path) -> None:
    job = assign(mcp_client, workdir, "background 120 long\necho started")
    pid = int(wait_for(lambda: (workdir / "long.pid").exists() and (workdir / "long.pid").read_text().strip()))
    time.sleep(0.5)
    assert pid_alive(pid) and mcp_client.call("result", {"job": job["job"]})["state"] == "running"
    mcp_client.call("interrupt", {"session": job["session"]})
    assert mcp_client.wait_job(job["job"], timeout=25)["state"] == "interrupted"
    assert not pid_alive(pid)   # stopped before the session takes its next job
    following = mcp_client.call("assign", {"session": job["session"], "text": "echo next"})
    assert mcp_client.wait_job(following["job"])["answer"].endswith("echo: next")


# ---- Codex completion message (stack decision 16) ----------------------------------------------------------

THREAD = "0199a0f0-1111-7222-8333-944445555666"
CODEX_UA = {"User-Agent": "codex-mcp-client/0.174.0"}


def codex_meta(trigger: str = "user", client: str | None = None) -> dict:
    """A `tools/call` `_meta` with the keys Codex 0.174.0 sent over HTTP in live run 6: `x-codex-turn-metadata`
    and a top-level `threadId`, no client info. Values other than the trigger are placeholders. `client` adds
    `io.modelcontextprotocol/clientInfo`, which Codex sends only in `initialize`."""
    meta: dict = {"x-codex-turn-metadata": {"session_id": THREAD, "thread_id": THREAD,
                                            "turn_id": "0199a0f0-2222-7333-8444-955556666777",
                                            "turn_trigger": trigger, "thread_source": "cli", "model": "gpt-5.5"},
                  "threadId": THREAD}
    if client is not None:
        meta["io.modelcontextprotocol/clientInfo"] = {"name": client, "version": "0.174.0"}
    return meta


def fake_codex(root: Path, exit_code: int = 0) -> tuple[Path, Path]:
    """A `codex` stand-in that records its argv, one JSON line per run, and exits with `exit_code`."""
    root.mkdir(parents=True, exist_ok=True)
    log = root / "codex-argv.jsonl"
    script = root / "codex"
    script.write_text(f"#!{os.path.realpath(sys.executable)}\n"
                      "import json, sys\n"
                      f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                      f"sys.exit({exit_code})\n")
    script.chmod(0o755)
    return script, log


def notify_gateway(gateway_factory, tmp_path: Path, exit_code: int = 0, **extra):  # type: ignore[no-untyped-def]
    script, log = fake_codex(tmp_path / f"codex-{secrets.token_hex(3)}", exit_code)
    runtimes = {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"},
                "codex": {"enabled": False, "cli": str(script)}}
    return gateway_factory(config={"runtimes": runtimes, **extra}), log


def queued(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def message(name: str, session: str, state: str) -> list[str]:
    return ["queue", "--thread", THREAD, "--message",
            f"MCP gateway session {name} ({session}) is {state}. Call the gateway result tool for this session."]


def test_t0602_64_codex_message_when_job_ends(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                              revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path)
    with gw.client(gw.key(), revision) as client:
        receipt = client.call("assign", {"name": "lead-a", "cwd": str(workdir), "text": "echo hi"}, meta=codex_meta(),
                              headers=CODEX_UA)
        assert THREAD in receipt["notification"] and "message" in receipt["next"]
        assert client.wait_job(receipt["job"])["state"] == "done"
        wait_for(lambda: queued(log))
        failed = client.call("assign", {"name": "lead-b", "cwd": str(workdir), "text": "fail boom"},
                             meta=codex_meta(trigger="queue"), headers=CODEX_UA)   # a turn `codex queue` started
        assert client.wait_job(failed["job"])["state"] == "failed"
        wait_for(lambda: len(queued(log)) == 2)
        asked = client.call("assign", {"name": "lead-c", "cwd": str(workdir), "text": "ask Which branch?"},
                            meta=codex_meta(client="codex-mcp-client"))   # client info, no Codex User-Agent
        assert client.wait_job(asked["job"])["state"] == "needs_input"
        wait_for(lambda: len(queued(log)) == 3)
        stopped = client.call("assign", {"name": "lead-d", "cwd": str(workdir), "text": "wait"}, meta=codex_meta(),
                              headers=CODEX_UA)
        wait_running(client, stopped["job"])
        client.call("interrupt", {"session": stopped["session"]})
        assert client.wait_job(stopped["job"], timeout=25)["state"] == "interrupted"
    time.sleep(1.0)
    assert queued(log) == [message("lead-a", receipt["session"], "done"),
                           message("lead-b", failed["session"], "failed"),
                           message("lead-c", asked["session"], "needs_input")]   # none for interrupted
    rows = gw.query("SELECT outcome FROM audit WHERE action = 'notify:codex'")
    assert [r["outcome"] for r in rows] == ["ok", "ok", "ok"]


def test_t0602_65_no_message_for_codex_exec_or_when_off(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                                        revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path)
    with gw.client(gw.key(), revision) as client:
        receipt = client.call("assign", {"name": "exec", "cwd": str(workdir), "text": "echo hi"},
                              meta=codex_meta(trigger="exec"), headers=CODEX_UA)
        assert "notification" not in receipt and client.wait_job(receipt["job"])["state"] == "done"
    off, off_log = notify_gateway(gateway_factory, tmp_path, notify_codex=False)
    with off.client(off.key(), revision) as client:
        receipt = client.call("assign", {"name": "off", "cwd": str(workdir), "text": "echo hi"}, meta=codex_meta(),
                              headers=CODEX_UA)
        assert "notification" not in receipt and client.wait_job(receipt["job"])["state"] == "done"
    time.sleep(1.0)
    assert queued(log) == [] and queued(off_log) == []


def test_t0602_66_no_message_for_other_clients(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                               revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path)
    with gw.client(gw.key(), revision) as client:
        receipt = client.call("assign", {"name": "claude", "cwd": str(workdir), "text": "echo hi"},
                              meta=codex_meta(client="claude-code"))
        assert "notification" not in receipt and client.wait_job(receipt["job"])["state"] == "done"
        no_agent = client.call("assign", {"name": "no-agent", "cwd": str(workdir), "text": "echo hi"},
                               meta=codex_meta())   # Codex keys, but neither the User-Agent nor client info
        assert "notification" not in no_agent and client.wait_job(no_agent["job"])["state"] == "done"
        plain = assign(client, workdir, "echo plain")
        assert "notification" not in plain and client.wait_job(plain["job"])["state"] == "done"
    time.sleep(1.0)
    assert queued(log) == []


def test_t0602_67_no_message_through_the_tunnel(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                                revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path)
    key = gw.key()
    with gw.client(key, revision, headers={"Host": PUBLIC}) as remote:
        receipt = remote.call("assign", {"name": "remote", "cwd": str(workdir), "text": "echo hi"}, meta=codex_meta(),
                              headers=CODEX_UA)
        assert receipt["job"] and "notification" not in receipt
    with gw.client(key, revision) as client:
        assert client.wait_job(receipt["job"])["state"] == "done"
    time.sleep(1.0)
    assert queued(log) == []


def test_t0602_68_no_message_for_child_jobs(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                            revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path)
    with gw.client(gw.key(), revision) as client:
        root = client.call("assign", {"name": "root", "cwd": str(workdir), "text": "token-file root.json\nwait"},
                           meta=codex_meta(), headers=CODEX_UA)
        assert "notification" in root
        wait_for(lambda: (workdir / "root.json").exists())
        token = json.loads((workdir / "root.json").read_text())["token"]
        with gw.client(token, REV_NEW) as worker:
            child = worker.call("assign", {"name": "child", "text": "echo child"}, meta=codex_meta(), headers=CODEX_UA)
            assert child["job"] and "notification" not in child
        assert client.wait_job(child["job"])["state"] == "done"
        client.call("interrupt", {"session": root["session"]})
        assert client.wait_job(root["job"], timeout=25)["state"] == "interrupted"
    time.sleep(1.0)
    assert queued(log) == []


def test_t0602_69_message_failure_is_recorded(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
                                              revision: str) -> None:
    gw, log = notify_gateway(gateway_factory, tmp_path, exit_code=3)
    with gw.client(gw.key(), revision) as client:
        receipt = client.call("assign", {"name": "lead", "cwd": str(workdir), "text": "echo hi"}, meta=codex_meta(),
                              headers=CODEX_UA)
        record = client.wait_job(receipt["job"])
        assert record["state"] == "done" and record["answer"] == "echo: hi"
        rows = wait_for(lambda: gw.query("SELECT data FROM events WHERE job = ? AND kind = 'notification_error'",
                                         (receipt["job"],)))
        data = rows[0]["data"] if isinstance(rows[0]["data"], dict) else json.loads(rows[0]["data"])
        assert "status 3" in data["message"] and data["thread"] == THREAD
        assert client.call("result", {"job": receipt["job"]})["state"] == "done"   # the job state is unchanged
    assert len(queued(log)) == 1
    assert [r["outcome"] for r in gw.query("SELECT outcome FROM audit WHERE action = 'notify:codex'")] == ["failed"]


@pytest.mark.unit
def test_t0602_71_codex_detection_rule() -> None:
    from mcp_gateway.notifications import codex_thread

    ua = CODEX_UA["User-Agent"]
    for trigger in ("user", "queue"):
        assert codex_thread(codex_meta(trigger), ua) == THREAD                      # as observed: no client info
        assert codex_thread(codex_meta(trigger, client="codex-mcp-client"), None) == THREAD
        assert codex_thread(codex_meta(trigger, client="codex-mcp-client"), "python-httpx/0.29.0") == THREAD
        assert codex_thread(codex_meta(trigger), None) is None                      # neither signal
        assert codex_thread(codex_meta(trigger), "python-httpx/0.29.0") is None
        assert codex_thread(codex_meta(trigger, client="claude-code"), None) is None
    assert codex_thread(codex_meta("exec"), ua) is None
    assert codex_thread(codex_meta("exec", client="codex-mcp-client"), ua) is None
    as_text = codex_meta()
    as_text["x-codex-turn-metadata"] = json.dumps(as_text["x-codex-turn-metadata"])
    assert codex_thread(as_text, ua) == THREAD
    for broken in ({"thread_id": "", "turn_trigger": "user"}, {"turn_trigger": "user"},
                   {"thread_id": THREAD}, {"thread_id": THREAD, "turn_trigger": ""}, "not json", None):
        assert codex_thread({"x-codex-turn-metadata": broken, "threadId": THREAD}, ua) is None
    assert codex_thread({"threadId": THREAD}, ua) is None                          # threadId alone is not enough


@pytest.mark.live
def test_t0602_70_codex_message_live() -> None:
    """An interactive Codex CLI session assigns a job over 127.0.0.1; when it is done, the Codex thread gets
    the gateway's message as a new turn (checks the `User-Agent` and `x-codex-turn-metadata`; live run 6 found
    no client info in the `_meta`, see T0602-71)."""
