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
import time
from pathlib import Path

import httpx
import pytest
from conftest import (AUTO_RUNTIMES, FAKE_AGENT, PUBLIC, Gateway, assign, err, group_alive, run, token_of, wait_for,
                      wait_running)
from gw_testkit.mcp import REV_NEW, REV_OLD, McpClient, RpcError, parse_sse

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker

TOOL_ORDER = ["assign", "steer", "interrupt", "list", "result", "transcript", "archive", "unarchive", "delete",
              "prune", "catalog", "peers", "upload", "download", "files"]   # the file tools close both sets
READ_TOOLS = ["list", "result", "transcript", "catalog", "peers", "download", "files"]


# ---- tool cases ---------------------------------------------------------------------------------------


def test_t0602_01_assign_plain(mcp_client: McpClient, workdir: Path) -> None:
    start = time.monotonic()
    receipt = assign(mcp_client, workdir, "echo hi", name="hi")
    assert time.monotonic() - start < 2
    assert receipt["state"] == "queued" and receipt["job"].startswith("job_") and receipt["session"].startswith("ses_")
    assert receipt["cwd"] == os.path.realpath(workdir)
    record = mcp_client.wait_job(receipt["job"])
    assert record["state"] == "done" and record["answer"] == "echo: hi"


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


def test_t0602_18_catalog(gateway_factory, workdir: Path, revision: str) -> None:
    gw = gateway_factory(env={"GW_FAKE_LOGGED_IN_FAKE_BARE": "0"})
    with gw.client(gw.key(), revision) as client:
        cat = client.call("catalog")
        for name in ("fake", "fake-bare"):
            entry = cat["runtimes"][name]
            for field in ("version", "logged_in", "supports", "models"):
                assert field in entry
            assert "sandbox" not in entry   # decision 11: sandbox status belongs to each runtime CLI
        assert cat["limits"] == {"peer_jobs_per_hour": 12, "concurrent_per_team": 8, "job_timeout_s": 3600,
                                 "chain_budget_s": 7200, "max_running": 4}
        assert cat["peers"] is True and "budget" not in cat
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
        team = worker.call("status")
        assert team["team"] == mcp_client.call("result", {"job": job["job"]})["team"]
        assert job["job"] in {j["job"] for j in team["jobs"]}
    with gateway.client(token, REV_NEW, headers={"Host": PUBLIC}) as remote:
        resp = remote.raw("tools/call", {"name": "status", "arguments": {}})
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


def test_t0602_35_task_cancel(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key(tools="simple")
    # `client` declares the tasks extension, so its runtime tool calls come back as tasks; `plain` does not.
    with gateway.client(key, REV_NEW, tasks=True) as client, gateway.client(key, REV_NEW) as plain:
        task = client.call_raw("fake", {"name": "t35-a", "cwd": str(workdir), "task": "peer-detach fake wait\nwait"})
        first = wait_for(lambda: gateway.query("SELECT id, team_id FROM jobs WHERE started_by IS NULL"))[0]
        label = plain.call("status", {"job": first["id"]})["team"]
        second = plain.call("fake", {"name": "t35-b", "cwd": str(workdir), "task": "wait", "team": label})
        peer = wait_for(lambda: gateway.query("SELECT id FROM jobs WHERE started_by = ? AND state = 'running'",
                                              (first["id"],)))[0]
        ack = client.request("tasks/cancel", {"taskId": task["taskId"]})
        assert ack.get("resultType") == "complete"
        assert client.wait_task(task["taskId"], ("cancelled",))["status"] == "cancelled"
        for job in (first["id"], peer["id"]):
            assert wait_for(lambda j=job: gateway.query("SELECT state FROM jobs WHERE id = ?", (j,))[0]["state"]
                            == "interrupted", 25)
        assert plain.call("status", {"job": second["job"]})["state"] == "running"
        plain.call("stop", {"job": second["job"]})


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


# ---- capability token, client, and timeout cases (0.5.0 delegation cases 43 to 49, 51, 52 retired) ----------


def worker_token(client: McpClient, workdir: Path, text: str = "wait", **extra) -> tuple[dict, str]:
    name = f"tok-{secrets.token_hex(3)}"
    job = assign(client, workdir, f"token-file {name}.json\n{text}", name=name, **extra)
    wait_for(lambda: (workdir / f"{name}.json").exists())
    return job, json.loads((workdir / f"{name}.json").read_text())["token"]


@pytest.mark.live
def test_t0602_50_real_clients() -> None:
    """Claude Code, Codex, and claude.ai connected with gw-admin connect: simple and full keys; needs real clients."""


def test_t0602_53_finished_token(mcp_client: McpClient, workdir: Path, gateway: Gateway) -> None:
    job, token = worker_token(mcp_client, workdir, text="echo done")
    mcp_client.wait_job(job["job"])
    with gateway.client(token, REV_NEW) as worker:
        resp = worker.raw("tools/call", {"name": "status", "arguments": {}})
    assert resp.status_code == 401 and 'error="invalid_token"' in resp.headers["www-authenticate"]


# ---- audit case ----------------------------------------------------------------------------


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


# ---- optional auto approval per runtime (decision 12) ---------------------------------------------------


def test_t0602_59_catalog_approvals(gateway_factory, revision: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config=AUTO_RUNTIMES)
    with gw.client(gw.key("read"), revision) as client:
        runtimes = client.call("catalog")["runtimes"]
    # the key absent means "cli"
    assert runtimes["fake"]["approvals"] == "auto" and runtimes["fake-bare"]["approvals"] == "cli"


def test_t0607_41_connectors_in_runtimes_and_catalog(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    """`connectors` is `off`, `on`, or `not enforced` in `runtimes` and `catalog`; `fake-bare` cannot enforce it."""
    base = {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}
    cases = [({"runtimes": base}, {"fake": "off", "fake-bare": "not enforced"}),
             ({"runtimes": {"connectors": True, **base}}, {"fake": "on", "fake-bare": "on"}),
             ({"runtimes": {"fake": {"cli": FAKE_AGENT, "connectors": True},
                            "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}}}, {"fake": "on",
                                                                                   "fake-bare": "not enforced"})]
    for config, expected in cases:
        gw = gateway_factory(config=config)
        with gw.client(gw.key("read")) as client:
            catalog = client.call("catalog")["runtimes"]
        with gw.client(gw.key(tools="simple")) as client:
            listed = client.call("runtimes")["runtimes"]
        for name, value in expected.items():
            assert catalog[name]["connectors"] == listed[name]["connectors"] == value, (config, name)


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


def test_t0602_67_no_message_through_the_public_host(gateway_factory, tmp_path: Path, workdir: Path,  # type: ignore[no-untyped-def]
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
            child = worker.call("fake", {"name": f"p-{secrets.token_hex(3)}", "task": "echo child"}, meta=codex_meta(), headers=CODEX_UA)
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


# ---- team and peer cases (version 5, ADR 0019) ----------------------------------------------------------

SIMPLE_ORDER = ["fake", "fake-bare", "wait", "status", "stop", "reply", "runtimes", "upload", "download", "files"]   # client keys (version 7)
WORKER_ORDER = ["fake", "fake-bare", "wait", "status", "stop", "reply"]               # capability tokens


def test_t0602_78_simple_tool_list(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    with gw.client(gw.key(tools="simple")) as client:
        tools = client.list_tools()
        assert [t["name"] for t in tools] == SIMPLE_ORDER
        assert all(t["inputSchema"]["additionalProperties"] is False for t in tools)
        res = err(assign(client, workdir, "echo x"))
        assert res["code"] == "insufficient_scope" and res["tool_set"] == "full"
        job = run(client, workdir, "token-file w78.json\nwait")
        with gw.client(token_of(workdir, "w78.json"), REV_NEW) as worker:
            assert [t["name"] for t in worker.list_tools()] == WORKER_ORDER
        client.call("stop", {"job": job["job"]})
    with gw.client(gw.key()) as full:
        res = err(full.call("wait", {"jobs": [job["job"]]}))
        assert res["code"] == "insufficient_scope" and res["tool_set"] == "simple"
    runtimes = {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT, "enabled": False}}
    off = gateway_factory(config={"runtimes": runtimes})
    with off.client(off.key(tools="simple")) as client:
        assert [t["name"] for t in client.list_tools()] == [n for n in SIMPLE_ORDER if n != "fake-bare"]


def test_t0602_90_runtime_tool_as_task(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key(tools="simple")
    with gateway.client(key, REV_NEW, tasks=True) as client:
        task = client.call_raw("fake", {"name": "t90", "cwd": str(workdir), "task": "sleep 2"})
        assert task["resultType"] == "task" and task["status"] == "working"
        assert task["pollIntervalMs"] == 10000 and task["ttlMs"] == 604800000
        final = client.wait_task(task["taskId"], ("completed",))
        record = final["result"]["structuredContent"]
        assert record["state"] == "done" and record["label"] == "1.1/1" and record["team"] == "1.1"
    with gateway.client(key, REV_OLD) as old:
        tools = {t["name"]: t for t in old.list_tools()}
        for name in ("fake", "fake-bare"):
            assert tools[name]["execution"]["taskSupport"] == "optional"


def test_t0602_91_full_key_in_teams(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key()) as client:
        assert [t["name"] for t in client.list_tools()] == TOOL_ORDER
        first = assign(client, workdir, "peer fake echo p")
        record = client.wait_job(first["job"], timeout=60)
        assert record["label"] == "1.1/1" and record["team"] == "1.1"
        follow = client.call("assign", {"session": first["session"], "text": "echo again"})
        assert client.wait_job(follow["job"])["team"] == "1.1"
        chain = client.call("peers", {"job": first["job"]})
        assert chain["root_job"] == first["job"] and chain["team"] == "1.1"
        (peer,) = [j for j in chain["jobs"] if j["job"] != first["job"]]
        assert peer["started_by"] == "1.1/1" and peer["parent_job"] == first["job"]
        assert set(chain["remaining"]) == {"peer_jobs_this_hour", "concurrent", "budget_s"}


def test_t0602_92_assign_rate_shared(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"limits": {"assign_per_min": 2, "calls_per_min": 100000}})
    with gw.client(gw.key()) as full, gw.client(gw.key(tools="simple")) as simple:
        assert assign(full, workdir, "echo a")["job"]
        assert run(simple, workdir, "echo b")["job"]
        res = err(run(simple, workdir, "echo c"))
        assert res["code"] == "rate_limited" and res["retry_after_s"] > 0


# ---- simple tool cases (version 5, ADR 0020 and ADR 0021) -------------------------------------------------


@pytest.mark.timeout(180)
def test_t0602_84_wait_keepalive(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        held = run(client, workdir, "wait")
        body, extra = client.body("tools/call", {"name": "wait", "arguments": {"jobs": [held["job"]], "timeout_s": 40}})
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {client.token}", **client.headers, **extra}
        pings: list[float] = []
        lines: list[str] = []
        start = time.monotonic()
        with httpx.Client(timeout=60, trust_env=False) as http, \
                http.stream("POST", client.url, json=body, headers=headers) as resp:
            assert resp.status_code == 200
            streamed = resp.headers["content-type"].startswith("text/event-stream")
            for line in resp.iter_lines():
                if line.startswith(":"):
                    pings.append(time.monotonic() - start)
                lines.append(line)
        elapsed = time.monotonic() - start
        assert elapsed < 41
        if streamed:   # fastmcp's form: recorded in test-report.md
            marks = [0.0, *pings, elapsed]
            assert max(b - a for a, b in zip(marks, marks[1:])) <= 16
        text = "\n".join(lines)
        assert '"timed_out": true' in text.replace('"timed_out":true', '"timed_out": true')
        client.call("stop", {"job": held["job"]})


@pytest.mark.live
def test_t0602_88_background_jobs_live() -> None:
    """Live: runtime tools from Claude Code with tasks and wait, Codex completion messages, peers across runtimes."""


def test_t0602_93_codex_message_for_a_runtime_tool(gateway_factory, tmp_path: Path, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw, log = notify_gateway(gateway_factory, tmp_path)
    with gw.client(gw.key(tools="simple")) as client:
        receipt = client.call("fake", {"name": "lead-r", "cwd": str(workdir), "task": "echo hi"}, meta=codex_meta(),
                              headers=CODEX_UA)
        assert THREAD in receipt["notification"]
        assert client.wait_job(receipt["job"])["state"] == "done"
        wait_for(lambda: queued(log))
    time.sleep(1.0)
    assert queued(log) == [message("lead-r", receipt["session"], "done")]


# ---- version 7: the runtimes tool and the contract state (ADR 0024) ---------------------------------------

RUNTIME_ENTRY_KEYS = {"cli", "version", "logged_in", "auth_method", "approvals", "connectors", "supports", "unsupported",
                      "disabled", "disabled_reason", "contract_state", "contract_checked_at",
                      "contract_cli_version", "contract_reason", "activity", "models", "usage"}


def test_t0602_94_runtimes_tool(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        tools = {t["name"]: t for t in client.list_tools()}
        assert list(tools)[6] == "runtimes" and len(tools) == 10    # 2 runtime tools + 5 + 3 file tools
        assert tools["runtimes"]["annotations"]["readOnlyHint"] is True
        assert tools["runtimes"]["inputSchema"]["properties"] == {}
        out = client.call("runtimes")
        assert set(out) == {"runtimes", "warnings"} and list(out["runtimes"]) == ["fake", "fake-bare"]
        fake = out["runtimes"]["fake"]
        assert set(fake) == RUNTIME_ENTRY_KEYS
        assert fake["cli"] == FAKE_AGENT and fake["version"] == "0.6.0" and fake["logged_in"] is True
        assert (fake["disabled"], fake["contract_state"], fake["contract_cli_version"]) == (False, "ok", "0.6.0")
        assert fake["contract_checked_at"] and fake["contract_reason"] is None and fake["activity"] is None
        assert fake["models"]["fake-small"] == {"efforts": ["low", "high"], "default": True, "default_effort": "low"}
        job = run(client, workdir, "token-file w94.json\nwait")
        with gateway.client(token_of(workdir, "w94.json"), REV_NEW) as worker:
            assert "runtimes" not in [t["name"] for t in worker.list_tools()]
            res = err(worker.call("runtimes"))
            assert res["code"] == "insufficient_scope" and "client keys only" in res["message"]
        client.call("stop", {"job": job["job"]})
    with gateway.client(gateway.key()) as full:
        assert "runtimes" not in [t["name"] for t in full.list_tools()]
        assert err(full.call("runtimes"))["code"] == "insufficient_scope"


def test_t0602_95_catalog_contract_fields(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(checked=False)
    with gw.client(gw.key()) as client:
        entry = client.call("catalog")["runtimes"]["fake"]
        assert set(entry) == RUNTIME_ENTRY_KEYS
        assert (entry["contract_state"], entry["contract_checked_at"], entry["contract_cli_version"]) == (
            "unchecked", None, None)
        assert entry["disabled"] is False      # unchecked is not disabled: the first job runs the check
