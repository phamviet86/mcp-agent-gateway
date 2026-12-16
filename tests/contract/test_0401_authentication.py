"""Contract tests for position 0401 (gateway API keys): tests/cases/0401/README.md."""

from __future__ import annotations

import hashlib
import hmac
import os
import pty
import subprocess
import sys
import json
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from conftest import GW_ADMIN, PUBLIC, Gateway, adds, assign, fake_client, runs, wait_for, wait_running
from gw_auth import ApiKeyVerifier, AuthFailure, Principal
from gw_store import Store
from gw_testkit.mcp import REV_NEW, McpClient

KEY_RE = re.compile(r"^gwk_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")
KEY_ANY = re.compile(r"gwk_[0-9a-f]{8}_[A-Za-z0-9_-]{43}")
PING = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "catalog", "arguments": {},
                   "_meta": {"io.modelcontextprotocol/protocolVersion": REV_NEW}}}


def post(gateway: Gateway, auth: str | None, host: str | None = None, **headers: str) -> httpx.Response:
    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers}
    if auth is not None:
        hdrs["Authorization"] = auth
    if host:
        hdrs["Host"] = host
    with httpx.Client(timeout=30, trust_env=False) as http:
        return http.post(gateway.url, json=PING, headers=hdrs)


@pytest.mark.integration
def test_t0401_01_create_key(gateway: Gateway) -> None:
    code, out, err = gateway.admin("key", "create", "--name", "t1")
    assert code == 0 and err.strip()
    lines = out.strip().splitlines()
    assert len(lines) == 1 and KEY_RE.match(lines[0])
    key = lines[0]
    _, key_id, secret = key.split("_", 2)
    (row,) = gateway.query("SELECT * FROM api_keys WHERE key_id = ?", (key_id,))
    assert row["scopes"] == "read run" and row["principal"] == "owner"
    assert row["sha256"] == hashlib.sha256(secret.encode()).hexdigest()
    dump = gateway.store().dump_all_text()
    assert secret not in dump and key not in dump


@pytest.mark.integration
def test_t0401_02_last_used(gateway: Gateway) -> None:
    key = gateway.key()
    key_id = key.split("_")[1]

    def last() -> float | None:
        return gateway.query("SELECT last_used_at FROM api_keys WHERE key_id = ?", (key_id,))[0]["last_used_at"]

    assert post(gateway, f"Bearer {key}").status_code == 200
    first = last()
    assert first is not None
    assert post(gateway, f"Bearer {key}").status_code == 200
    assert last() == first
    gateway.advance(61)
    assert post(gateway, f"Bearer {key}").status_code == 200
    assert last() > first


@pytest.mark.integration
def test_t0401_03_invalid_values(gateway: Gateway, gateway_factory) -> None:  # type: ignore[no-untyped-def]
    # fail closed (MCP service layout v2): with no key in the database every /mcp call is refused; /healthz is open
    empty = gateway_factory()
    assert empty.query("SELECT COUNT(*) AS n FROM api_keys")[0]["n"] == 0
    for value in (None, f"Bearer gwk_{secrets.token_hex(4)}_{'A' * 43}"):
        resp = post(empty, value) if value else httpx.post(empty.url, json={}, trust_env=False)
        assert resp.status_code == 401, value
    assert httpx.get(f"{empty.base}/healthz", trust_env=False).status_code == 200
    key = gateway.key()
    key_id = key.split("_")[1]
    values = [f"Bearer gwk_{key_id}_{'A' * 43}", f"Bearer gwk_{secrets.token_hex(4)}_{'A' * 43}", "Bearer gwk_x",
              "Bearer abc_1a2b3c4d_x", "Basic dXNlcjpwYXNz"]
    bodies = set()
    for value in values:
        resp = post(gateway, value)
        assert resp.status_code == 401, value
        assert resp.headers["www-authenticate"] == 'Bearer realm="mcp", error="invalid_token"', value
        bodies.add(resp.text)
    assert len(bodies) == 1


@pytest.mark.integration
def test_t0401_04_revoke(gateway: Gateway) -> None:
    key = gateway.key(name="t1")
    assert post(gateway, f"Bearer {key}").status_code == 200
    assert gateway.admin("key", "revoke", "t1")[0] == 0
    resp = post(gateway, f"Bearer {key}")
    assert resp.status_code == 401 and 'error="invalid_token"' in resp.headers["www-authenticate"]
    assert gateway.query("SELECT revoked_at FROM api_keys WHERE key_id = ?", (key.split("_")[1],))[0]["revoked_at"]


@pytest.mark.unit
def test_t0401_05_compare_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(tmp_path / "data")
    from gw_auth import generate
    from gw_auth import verifier as verifier_module

    new = generate("gwk")
    store.create_api_key(key_id=new.key_id, name="k", principal="owner", scopes="read run", sha256=new.sha256)
    calls: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def spy(a, b):  # type: ignore[no-untyped-def]
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(verifier_module.hmac, "compare_digest", spy)
    verifier = ApiKeyVerifier(store)
    wrong = f"gwk_{new.key_id}_{'B' * 43}"
    unknown = f"gwk_{secrets.token_hex(4)}_{'B' * 43}"
    for value in (wrong, unknown):
        calls.clear()
        result = verifier.verify_sync(f"Bearer {value}", True)
        assert isinstance(result, AuthFailure)
        assert len(calls) == 1
        a, b = calls[0]
        assert len(a) == len(b) == 64 and re.fullmatch(r"[0-9a-f]{64}", a) and re.fullmatch(r"[0-9a-f]{64}", b)
    store.close()


@pytest.mark.integration
def test_t0401_06_read_scope(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key("read")) as client:
        names = [t["name"] for t in client.list_tools()]
        assert not set(names) & {"assign", "steer", "interrupt", "archive", "unarchive", "delete", "prune"}
        res = assign(client, workdir, "echo x")["error"]
        assert res["code"] == "insufficient_scope" and res["scope"] == "run"


@pytest.mark.integration
def test_t0401_07_admin_scope(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key(principal="other")) as other:
        other.wait_job(assign(other, workdir, "echo o")["job"])
    with gateway.client(gateway.key()) as client:
        res = client.call("list", {"all": True})["error"]
        assert res["code"] == "insufficient_scope" and res["scope"] == "admin"
        client.wait_job(assign(client, workdir, "echo m")["job"])
    with gateway.client(gateway.key("read run admin")) as admin:
        principals = {s["principal"] for s in admin.call("list", {"all": True})["sessions"]}
        assert principals == {"owner", "other"}


@pytest.mark.integration
def test_t0401_08_principal_isolation(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key()) as a:
        job = assign(a, workdir, "echo shared", name="shared")
        a.wait_job(job["job"])
    with gateway.client(gateway.key()) as b:
        assert b.call("result", {"session": "shared"})["answer"] == "echo: shared"
    with gateway.client(gateway.key(principal="other")) as c:
        assert c.call("result", {"job": job["job"]})["error"]["code"] == "not_found"
        assert c.call("result", {"session": "shared"})["error"]["code"] == "not_found"


@pytest.mark.integration
def test_t0401_09_known_key_limit(gateway: Gateway) -> None:
    key = gateway.key()
    key_id = key.split("_")[1]
    wrong = f"Bearer gwk_{key_id}_{'C' * 43}"
    statuses = [post(gateway, wrong) for _ in range(7)]
    assert [r.status_code for r in statuses[:5]] == [401] * 5
    assert [r.status_code for r in statuses[5:]] == [429, 429]
    assert [r.headers["retry-after"] for r in statuses[5:]] == ["1", "2"]
    assert post(gateway, f"Bearer {key}").status_code == 200
    assert post(gateway, wrong).status_code == 401


@pytest.mark.integration
def test_t0401_10_unknown_limit(gateway: Gateway) -> None:
    key = gateway.key()
    responses = [post(gateway, f"Bearer gwk_{secrets.token_hex(4)}_{'D' * 43}") for _ in range(31)]
    assert all(r.status_code == 401 for r in responses[:30])
    assert responses[30].status_code == 429 and responses[30].headers["retry-after"] == "60"
    assert post(gateway, f"Bearer {key}").status_code == 200


@pytest.mark.integration
def test_t0401_11_forwarded_headers(gateway: Gateway) -> None:
    key_a, key_b = gateway.key(), gateway.key()
    id_a, id_b = key_a.split("_")[1], key_b.split("_")[1]
    for n in range(6):
        resp = post(gateway, f"Bearer gwk_{id_a}_{'E' * 43}", PUBLIC,
                    **{"CF-Connecting-IP": f"198.51.100.{n}", "X-Forwarded-For": f"203.0.113.{n}"})
    assert resp.status_code == 429
    resp = post(gateway, f"Bearer gwk_{id_b}_{'E' * 43}", PUBLIC, **{"CF-Connecting-IP": "198.51.100.200"})
    assert resp.status_code == 401
    assert post(gateway, f"Bearer {key_b}", PUBLIC, **{"CF-Connecting-IP": "198.51.100.9"}).status_code == 200
    rows = gateway.query("SELECT detail FROM audit WHERE key_id = ?", (id_a,))
    assert rows and all(r["detail"].get("cf_connecting_ip", "").startswith("198.51.100.") for r in rows)
    assert all("cf_connecting_ip" not in json.dumps(r) for r in gateway.query("SELECT * FROM api_keys"))


@pytest.mark.integration
def test_t0401_12_no_secret_anywhere(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key()
    secret = key.split("_", 2)[2]
    with gateway.client(key) as client:
        client.wait_job(assign(client, workdir, "echo hello")["job"])
    post(gateway, f"Bearer gwk_{key.split('_')[1]}_{'F' * 43}")
    post(gateway, "Basic dXNlcjpwYXNz")
    text = gateway.logs() + gateway.store().dump_all_text()
    assert secret not in text and key not in text and "dXNlcjpwYXNz" not in text
    assert key.split("_")[1] in text


@pytest.mark.integration
def test_t0401_13_create_errors(gateway: Gateway) -> None:
    gateway.key(name="dup")
    count = len(gateway.query("SELECT key_id FROM api_keys"))
    assert gateway.admin("key", "create", "--name", "dup")[0] == 1
    assert gateway.admin("key", "create", "--name", "Bad_Name")[0] == 2
    assert gateway.admin("key", "create", "--name", "ok-name", "--scopes", "write")[0] == 2
    assert len(gateway.query("SELECT key_id FROM api_keys")) == count


@pytest.mark.integration
def test_t0401_14_list(gateway: Gateway) -> None:
    key = gateway.key(name="listed")
    gateway.key(name="gone")
    gateway.admin("key", "revoke", "gone")
    code, text, _ = gateway.admin("key", "list")
    assert code == 0 and "listed" in text and "gone" not in text and key.split("_", 2)[2] not in text
    code, out, _ = gateway.admin("key", "list", "--json")
    rows = json.loads(out)
    assert [r["name"] for r in rows] == ["listed"]
    assert set(rows[0]) == {"key_id", "number", "name", "principal", "scopes", "tool_set", "peers", "registration",
                            "created_at", "last_used_at", "revoked_at"}
    rows = json.loads(gateway.admin("key", "list", "--all", "--json")[1])
    gone = next(r for r in rows if r["name"] == "gone")
    assert gone["revoked_at"]


@pytest.mark.integration
def test_t0401_15_revoke_refs(gateway: Gateway) -> None:
    by_id = gateway.key(name="by-id").split("_")[1]
    gateway.key(name="by-name")
    by_name_id = gateway.query("SELECT key_id FROM api_keys WHERE name = 'by-name'")[0]["key_id"]
    code, out, _ = gateway.admin("key", "revoke", by_id)
    assert code == 0 and out.strip() == f"revoked gwk_{by_id} (by-id)"
    code, out, _ = gateway.admin("key", "revoke", "by-name")
    assert code == 0 and out.strip() == f"revoked gwk_{by_name_id} (by-name)"
    assert gateway.admin("key", "revoke", "nosuch")[0] == 3


@pytest.mark.integration
def test_t0401_16_concurrent_admin(gateway: Gateway) -> None:
    key = gateway.key()
    errors: list[str] = []

    def call() -> int:
        return post(gateway, f"Bearer {key}").status_code

    with ThreadPoolExecutor(max_workers=25) as pool:
        calls = [pool.submit(call) for _ in range(50)]
        creates = [pool.submit(gateway.admin, "key", "create", "--name", f"bulk-{n}") for n in range(20)]
        codes = [c.result() for c in calls]
        results = [c.result() for c in creates]
    assert codes == [200] * 50
    for code, _out, err in results:
        if code != 0:
            errors.append(err)
    assert errors == []
    assert "database busy" not in gateway.logs()


@pytest.mark.live
def test_t0401_17_claude_ai_connector() -> None:
    """claude.ai custom connector with a static Authorization header, through a public HTTPS URL that the host
    provides; then revoke its key. Needs claude.ai and that URL."""


@pytest.mark.integration
def test_t0401_18_capability_checks(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key()
    with gateway.client(key) as client:
        job = assign(client, workdir, "token-file a.json\nwait", name="cap-a")
        wait_for(lambda: (workdir / "a.json").exists())
        token = json.loads((workdir / "a.json").read_text())["token"]
        assert post(gateway, f"Bearer {token}").status_code == 200
        client.call("interrupt", {"session": "cap-a"})
        client.wait_job(job["job"])
        assert post(gateway, f"Bearer {token}").status_code == 401
        job2 = assign(client, workdir, "token-file b.json\nwait", name="cap-b", timeout_s=120)
        wait_for(lambda: (workdir / "b.json").exists())
        token2 = json.loads((workdir / "b.json").read_text())["token"]
        assert post(gateway, f"Bearer {token2}").status_code == 200
        # Past expires_at: move the clock beyond the deadline, but check before the deadline watcher reacts.
        job_row = gateway.query("SELECT deadline_at FROM jobs WHERE id = ?", (job2["job"],))[0]
        gateway.advance(job_row["deadline_at"] - __import__("time").time() + 5)
        assert post(gateway, f"Bearer {token2}").status_code == 401
        client.wait_job(job2["job"], timeout=30)
        job3 = assign(client, workdir, "token-file c.json\nwait", name="cap-c")
        wait_for(lambda: (workdir / "c.json").exists())
        token3 = json.loads((workdir / "c.json").read_text())["token"]
        assert post(gateway, f"Bearer {token3}").status_code == 200
        assert gateway.admin("principal", "disable", "owner")[0] == 0
        assert post(gateway, f"Bearer {token3}").status_code == 401
        assert wait_for(lambda: gateway.query("SELECT state FROM jobs WHERE id = ?", (job3["job"],))[0]["state"]
                        == "interrupted", 30)
        assert gateway.admin("principal", "enable", "owner")[0] == 0


# ---- gw-admin connect claude-code and connect codex (contract 0401 v4) -----------------------------------------------------------------

COMMAND = {"claude": "claude-code", "codex": "codex"}   # stand-in program name -> connect client


def active_keys(gateway: Gateway) -> list[dict]:
    return json.loads(gateway.admin("key", "list", "--json")[1])


@pytest.mark.integration
def test_t0401_19_connect_claude_code(gateway: Gateway, tmp_path: Path) -> None:
    script, log = fake_client(tmp_path / "bin", "claude")
    code, out, err = gateway.admin("connect", "claude-code", "--cli", str(script))
    assert code == 0, err
    check, run = runs(log)
    assert check["argv"] == ["mcp", "get", "mcp-agent-gateway"]   # checked before any key exists
    assert run["argv"] == ["mcp", "add-json", "--scope", "user", "mcp-agent-gateway", "-"]
    server = json.loads(run["stdin"])
    assert server["type"] == "http" and server["url"] == gateway.url
    key = server["headers"]["Authorization"].removeprefix("Bearer ")
    assert KEY_RE.match(key) and post(gateway, f"Bearer {key}").status_code == 200
    secret = key.split("_", 2)[2]
    for text in (out, err, json.dumps(run["argv"]), json.dumps(run["env"]), gateway.logs()):
        assert secret not in text
    assert f"gwk_{key.split('_')[1]}" in out and "user scope" in out
    (row,) = active_keys(gateway)
    assert row["name"] == "claude-code" and row["principal"] == "owner" and row["scopes"] == ["read", "run"]
    audit = gateway.query("SELECT outcome, detail FROM audit WHERE action = 'admin:connect'")
    assert [r["outcome"] for r in audit] == ["ok"] and secret not in json.dumps(audit, default=str)


@pytest.mark.integration
def test_t0401_20_connect_codex_env_file(gateway: Gateway, tmp_path: Path) -> None:
    script, log = fake_client(tmp_path / "bin", "codex")
    url = f"https://{PUBLIC}/mcp"
    code, out, err = gateway.admin("connect", "codex", "--cli", str(script), "--name", "laptop-codex",
                                   "--principal", "alice", "--server-name", "gw2", "--url", url)
    assert code == 0, err
    (run,) = runs(log)
    assert run["argv"] == ["mcp", "add", "gw2", "--url", url, "--bearer-token-env-var", "MCP_AGENT_GATEWAY_API_KEY"]
    env_file = gateway.config_dir / "gw2-codex.env"
    assert (env_file.stat().st_mode & 0o777) == 0o600
    match = re.fullmatch(r"export MCP_AGENT_GATEWAY_API_KEY=(\S+)\n", env_file.read_text())
    assert match and KEY_RE.match(match.group(1))
    key = match.group(1)
    assert post(gateway, f"Bearer {key}").status_code == 200
    secret = key.split("_", 2)[2]
    for text in (out, err, run["stdin"], json.dumps(run["argv"]), json.dumps(run["env"]), gateway.logs()):
        assert secret not in text
    assert f"[ -f {env_file} ] && . {env_file}" in out
    (row,) = active_keys(gateway)
    assert row["name"] == "laptop-codex" and row["principal"] == "alice" and row["scopes"] == ["read", "run"]


@pytest.mark.integration
def test_t0401_21_connect_dry_run(gateway: Gateway, tmp_path: Path) -> None:
    for client in ("claude", "codex"):
        script, log = fake_client(tmp_path / "bin", client)
        code, out, err = gateway.admin("connect", COMMAND[client], "--cli", str(script), "--dry-run")
        assert code == 0, err
        assert "gwk_<redacted>" in out and not KEY_ANY.search(out) and "no key is created" in out
        assert runs(log) == []
        command = "mcp add-json --scope user mcp-agent-gateway -" if client == "claude" else \
            f"mcp add mcp-agent-gateway --url {gateway.url} --bearer-token-env-var MCP_AGENT_GATEWAY_API_KEY"
        assert command in out
        assert ("mcp get mcp-agent-gateway" in out) == (client == "claude")
    assert active_keys(gateway) == [] and not (gateway.config_dir / "mcp-agent-gateway-codex.env").exists()
    assert gateway.admin("connect", "codex", "--env-var", "GW_KEY", "--dry-run")[0] == 2


@pytest.mark.integration
def test_t0401_22_connect_failure_revokes_the_key(gateway: Gateway, tmp_path: Path) -> None:
    errors = {}
    for client in ("claude", "codex"):
        script, log = fake_client(tmp_path / f"bin-{client}", client, exit_code=1)
        code, out, err = gateway.admin("connect", COMMAND[client], "--cli", str(script))
        assert code == 1 and "revoked" in err and not KEY_ANY.search(out + err)
        assert len(adds(log)) == 1
        errors[client] = err
    assert "Bearer gwk_<redacted>" in errors["claude"]   # the client echoed the key; gw-admin redacted it
    assert active_keys(gateway) == [] and not (gateway.config_dir / "mcp-agent-gateway-codex.env").exists()
    revoked = json.loads(gateway.admin("key", "list", "--all", "--json")[1])
    assert len(revoked) == 2 and all(r["revoked_at"] for r in revoked)
    outcomes = [r["outcome"] for r in gateway.query("SELECT outcome FROM audit WHERE action = 'admin:connect'")]
    assert outcomes == ["ok", "client_failed", "ok", "client_failed"]
    # the Claude Code entry exists: connect stops before it creates a key and names the fixes
    script, log = fake_client(tmp_path / "bin-ok", "claude")
    assert gateway.admin("connect", "claude-code", "--cli", str(script))[0] == 0
    code, _, err = gateway.admin("connect", "claude-code", "--cli", str(script))
    assert code == 1 and "already has an MCP server named mcp-agent-gateway" in err and "--replace" in err
    assert "claude mcp remove --scope user mcp-agent-gateway" in err and len(adds(log)) == 1 and len(active_keys(gateway)) == 1
    # with --replace, an active key with the same name stops it before the client changes anything
    code, _, err = gateway.admin("connect", "claude-code", "--cli", str(script), "--replace")
    assert code == 1 and "already named claude-code" in err and "--name" in err
    assert len(adds(log)) == 1 and [r["argv"][1] for r in runs(log)].count("remove") == 0


@pytest.mark.integration
def test_t0401_24_connect_again_revokes_the_earlier_key(gateway: Gateway, tmp_path: Path) -> None:
    manual = gateway.key(name="manual")   # a key from `key create` is never touched by connect
    script, log = fake_client(tmp_path / "bin-codex", "codex")
    env_file = gateway.config_dir / "mcp-agent-gateway-codex.env"
    assert gateway.admin("connect", "codex", "--cli", str(script), "--name", "codex-a")[0] == 0
    key_a = env_file.read_text().split("=", 1)[1].strip()
    code, out, err = gateway.admin("connect", "codex", "--cli", str(script), "--name", "codex-b")
    assert code == 0, err
    key_b = env_file.read_text().split("=", 1)[1].strip()
    id_a, id_b = key_a.split("_")[1], key_b.split("_")[1]
    assert f"revoked the earlier key gwk_{id_a}" in out and not KEY_ANY.search(out + err)
    assert post(gateway, f"Bearer {key_a}").status_code == 401 and post(gateway, f"Bearer {key_b}").status_code == 200
    # a failed reconnection restores the env file and keeps the current key
    failing, _ = fake_client(tmp_path / "bin-codex-fail", "codex", exit_code=1)
    assert gateway.admin("connect", "codex", "--cli", str(failing), "--name", "codex-c")[0] == 1
    assert env_file.read_text().split("=", 1)[1].strip() == key_b and (env_file.stat().st_mode & 0o777) == 0o600
    assert post(gateway, f"Bearer {key_b}").status_code == 200
    # Claude Code: --replace removes the entry, adds the new key, and revokes the earlier one
    script, log = fake_client(tmp_path / "bin-claude", "claude")
    assert gateway.admin("connect", "claude-code", "--cli", str(script), "--name", "claude-a")[0] == 0
    key_c = json.loads(adds(log)[0]["stdin"])["headers"]["Authorization"].removeprefix("Bearer ")
    code, out, err = gateway.admin("connect", "claude-code", "--cli", str(script), "--name", "claude-b", "--replace")
    assert code == 0, err
    assert [r["argv"][1] for r in runs(log)] == ["get", "add-json", "get", "remove", "add-json"]
    assert runs(log)[3]["argv"] == ["mcp", "remove", "--scope", "user", "mcp-agent-gateway"]
    key_d = json.loads(adds(log)[1]["stdin"])["headers"]["Authorization"].removeprefix("Bearer ")
    assert "replaced the earlier entry" in out and f"revoked the earlier key gwk_{key_c.split('_')[1]}" in out
    assert post(gateway, f"Bearer {key_c}").status_code == 401 and post(gateway, f"Bearer {key_d}").status_code == 200
    assert sorted(r["name"] for r in active_keys(gateway)) == ["claude-b", "codex-b", "manual"]
    assert post(gateway, f"Bearer {manual}").status_code == 200
    rows = gateway.query("SELECT registration FROM api_keys WHERE revoked_at IS NULL ORDER BY name")
    assert [r["registration"] for r in rows] == ["claude:mcp-agent-gateway", "codex:mcp-agent-gateway", None]


@pytest.mark.integration
def test_t0401_25_connect_claude_code_inside_a_claude_code_session(gateway: Gateway, tmp_path: Path) -> None:
    script, log = fake_client(tmp_path / "bin", "claude")
    session = {"CLAUDECODE": "1"}
    code, out, err = gateway.admin("connect", "claude-code", "--cli", str(script), env=session)
    assert code == 2 and "Claude Code session" in err and "own terminal" in err and "no key was created" in err
    assert runs(log) == [] and active_keys(gateway) == []
    code, out, err = gateway.admin("connect", "claude-code", "--cli", str(script), "--dry-run", env=session)
    assert code == 0 and "no key is created" in out and "own terminal" in out and runs(log) == []
    codex, codex_log = fake_client(tmp_path / "bin", "codex")
    assert gateway.admin("connect", "codex", "--cli", str(codex), env=session)[0] == 0   # codex is not affected
    assert len(adds(codex_log)) == 1
    outcomes = [r["outcome"] for r in gateway.query("SELECT outcome FROM audit WHERE action = 'admin:connect'")]
    assert outcomes == ["refused", "ok"]


# ---- version 3 (stack 0.6.0): tool sets, gw-admin connect, query-string refusal, teams -----------------------

CONNECTOR_URL = f"https://{PUBLIC}/mcp"


def admin_tty(gateway: Gateway, *args: str) -> tuple[int, str, str]:
    """`gw-admin` with standard output on a pseudo-terminal, as a user runs it in a terminal."""
    master, slave = pty.openpty()
    try:
        proc = subprocess.run([GW_ADMIN, *args], env=gateway.env(), stdout=slave, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, text=True, timeout=60)
    finally:
        os.close(slave)
    chunks: list[bytes] = []
    while True:
        try:
            data = os.read(master, 65536)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    os.close(master)
    return proc.returncode, b"".join(chunks).decode().replace("\r\n", "\n"), proc.stderr


def key_count(gateway: Gateway) -> int:
    return int(gateway.query("SELECT COUNT(*) AS n FROM api_keys")[0]["n"])


@pytest.mark.integration
def test_t0401_26_tool_set_and_peers_flags(gateway: Gateway) -> None:
    assert gateway.admin("key", "create", "--name", "k1")[0] == 0
    assert gateway.admin("key", "create", "--name", "k2", "--tools", "full")[0] == 0
    assert gateway.admin("key", "create", "--name", "k3", "--no-peers")[0] == 0
    code, _, err = gateway.admin("key", "create", "--name", "k4", "--tools", "wide")
    assert code == 2 and key_count(gateway) == 3
    code, out, _ = gateway.admin("key", "list", "--json")
    rows = {r["name"]: r for r in json.loads(out)}
    assert (rows["k1"]["tool_set"], rows["k1"]["peers"]) == ("simple", 1)
    assert (rows["k2"]["tool_set"], rows["k2"]["peers"]) == ("full", 1)
    assert (rows["k3"]["tool_set"], rows["k3"]["peers"]) == ("simple", 0)
    assert [rows[n]["number"] for n in ("k1", "k2", "k3")] == [1, 2, 3]
    assert all({"number", "tool_set", "peers", "registration"} <= set(r) for r in rows.values())
    assert not KEY_ANY.search(out) and "sha256" not in out


@pytest.mark.integration
def test_t0401_27_connect_claude_code_and_codex(gateway: Gateway, tmp_path: Path) -> None:
    claude, claude_log = fake_client(tmp_path / "bin-claude", "claude")
    code, out, err = gateway.admin("connect", "claude-code", "--cli", str(claude))
    assert code == 0, err
    assert [r["argv"][:3] for r in runs(claude_log)] == [["mcp", "get", "mcp-agent-gateway"], ["mcp", "add-json", "--scope"]]
    key_a = json.loads(adds(claude_log)[0]["stdin"])["headers"]["Authorization"].removeprefix("Bearer ")
    codex, codex_log = fake_client(tmp_path / "bin-codex", "codex")
    code, out2, err2 = gateway.admin("connect", "codex", "--cli", str(codex), "--tools", "full", "--no-peers")
    assert code == 0, err2
    env_file = gateway.config_dir / "mcp-agent-gateway-codex.env"
    key_b = env_file.read_text().split("=", 1)[1].strip()
    for key in (key_a, key_b):
        assert KEY_RE.match(key) and post(gateway, f"Bearer {key}").status_code == 200
        assert key.split("_", 2)[2] not in out + err + out2 + err2 + gateway.logs()
    rows = {r["key_id"]: r for r in gateway.query("SELECT * FROM api_keys WHERE revoked_at IS NULL")}
    a, b = rows[key_a.split("_")[1]], rows[key_b.split("_")[1]]
    assert (a["registration"], a["tool_set"], a["peers"]) == ("claude:mcp-agent-gateway", "simple", 1)
    assert (b["registration"], b["tool_set"], b["peers"]) == ("codex:mcp-agent-gateway", "full", 0)
    audit = gateway.query("SELECT outcome FROM audit WHERE action = 'admin:connect'")
    assert [r["outcome"] for r in audit] == ["ok", "ok"]
    with gateway.client(key_a) as client:
        assert [t["name"] for t in client.list_tools()][-8:-3] == ["wait", "status", "stop", "reply", "runtimes"]


@pytest.mark.integration
def test_t0401_28_connect_claude_ai(gateway: Gateway) -> None:
    code, out, err = admin_tty(gateway, "connect", "claude-ai", "--url", CONNECTOR_URL)
    assert code == 0, err
    assert "Name: mcp-agent-gateway" in out and f"URL: {CONNECTOR_URL}" in out and "Static headers" in out
    assert "Header name: Authorization" in out and "cannot edit" in out
    first = re.search(r"Header value: Bearer (\S+)", out).group(1)  # type: ignore[union-attr]
    assert KEY_RE.match(first)
    with gateway.client(first) as client:
        assert {t["name"] for t in client.list_tools()} >= {"wait", "status", "stop", "reply"}
    (row,) = gateway.query("SELECT registration, tool_set FROM api_keys WHERE key_id = ?", (first.split("_")[1],))
    assert row["registration"] == "claude-ai:mcp-agent-gateway"
    code, out, err = admin_tty(gateway, "connect", "claude-ai", "--url", CONNECTOR_URL, "--name", "claude-ai-2")
    assert code == 0, err
    second = re.search(r"Header value: Bearer (\S+)", out).group(1)  # type: ignore[union-attr]
    assert f"revoked the earlier key gwk_{first.split('_')[1]}" in out
    assert post(gateway, f"Bearer {first}").status_code == 401 and post(gateway, f"Bearer {second}").status_code == 200
    assert [r["outcome"] for r in gateway.query("SELECT outcome FROM audit WHERE action = 'admin:connect'")] == \
        ["ok", "ok"]


@pytest.mark.integration
def test_t0401_29_connect_claude_ai_refusals(gateway: Gateway) -> None:
    refused = [[], ["--url", f"http://{PUBLIC}/mcp"], ["--url", "https://127.0.0.1/mcp"],
               ["--url", "https://localhost/mcp"]]
    for extra in refused:
        code, out, err = admin_tty(gateway, "connect", "claude-ai", *extra)
        assert code == 2 and "no key was created" in err, (extra, err)
    code, out, err = gateway.admin("connect", "claude-ai", "--url", CONNECTOR_URL)   # stdout piped
    assert code == 2 and "terminal" in err and not KEY_ANY.search(out + err)
    assert key_count(gateway) == 0
    code, out, err = gateway.admin("connect", "claude-ai", "--url", CONNECTOR_URL, "--dry-run")
    assert code == 0 and "Bearer gwk_<redacted>" in out and not KEY_ANY.search(out + err)
    assert key_count(gateway) == 0


@pytest.mark.integration
def test_t0401_30_register_was_removed(gateway: Gateway, tmp_path: Path) -> None:
    for client, target in (("claude", "gw-admin connect claude-code"), ("codex", "gw-admin connect codex")):
        script, log = fake_client(tmp_path / f"bin-{client}", client)
        code, out, err = gateway.admin("register", client, "--cli", str(script))
        assert code == 2 and out == "", (out, err)
        lines = err.strip().splitlines()
        assert len(lines) == 1 and target in lines[0], err
        assert runs(log) == []
    assert key_count(gateway) == 0


@pytest.mark.integration
def test_t0401_31_key_in_query_string(gateway: Gateway) -> None:
    key = gateway.key()
    failures = lambda: int(gateway.query("SELECT COUNT(*) AS n FROM audit WHERE action = 'auth:failure'")[0]["n"])  # noqa: E731
    before = failures()
    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    with httpx.Client(timeout=30, trust_env=False) as http:
        for name in ("key", "token", "api_key", "access_token"):
            for auth in ({"Authorization": f"Bearer {key}"}, {}):
                res = http.post(f"{gateway.url}?{name}=x", json=PING, headers={**hdrs, **auth})
                assert res.status_code == 400, (name, auth, res.text)
                assert "www-authenticate" not in res.headers
        res = http.post(f"{gateway.url}?foo=1", json=PING, headers={**hdrs, "Authorization": f"Bearer {key}"})
        assert res.status_code == 200
    assert failures() == before


@pytest.mark.integration
def test_t0401_33_capability_tokens_and_teams(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gateway = gateway_factory()
    key = gateway.key(tools="simple")
    with gateway.client(key) as client:
        one = client.call("fake", {"name": "t33-one", "task": "token-file one.json\nwait", "cwd": str(workdir)})
        two = client.call("fake", {"name": "t33-two", "task": "token-file two.json\nwait", "cwd": str(workdir)})
        assert (one["team"], two["team"]) == ("1.1", "1.2"), (one, two)
        wait_for(lambda: (workdir / "one.json").exists())
        token = json.loads((workdir / "one.json").read_text())["token"]
        store = gateway.store()
        try:
            principal = ApiKeyVerifier(store).verify_sync(f"Bearer {token}", True)
        finally:
            store.close()
        assert isinstance(principal, Principal)
        assert (principal.kind, principal.tool_set, principal.team_label) == ("worker", "simple", "1.1")
        with gateway.client(token) as worker:
            for args in ({"job": two["job"]}, {"team": "1.2"}):
                assert worker.call("status", args)["error"]["code"] == "not_found", args
            assert worker.call("reply", {"session": two["session"], "text": "hi"})["error"]["code"] == "not_found"
            assert worker.call("stop", {"job": two["job"]})["error"]["code"] == "not_found"
        client.call("stop", {"team": "1.1"})
        client.call("stop", {"team": "1.2"})
    no_peers = gateway.key(tools="simple", peers=False)
    with gateway.client(no_peers) as client:
        job = client.call("fake", {"name": "t33-x", "task": "echo x", "cwd": str(workdir)})["job"]
        client.wait_job(job)
    assert gateway.query("SELECT * FROM capabilities WHERE job = ?", (job,)) == []
    off = gateway_factory(config={"peers": {"enabled": False}})
    with off.client(off.key(tools="simple")) as client:
        job = client.call("fake", {"name": "t33-x", "task": "echo x", "cwd": str(workdir)})["job"]
        client.wait_job(job)
    assert off.query("SELECT * FROM capabilities WHERE job = ?", (job,)) == []


@pytest.mark.live
def test_t0401_23_connect_real_clients_live() -> None:
    """gw-admin connect claude-code and connect codex against the real CLIs on the user's computer; each client
    lists mcp-agent-gateway, and each connects with the key and calls catalog."""
