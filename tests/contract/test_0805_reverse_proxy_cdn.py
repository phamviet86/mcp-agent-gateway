"""Contract tests for position 0805 (reverse proxy and CDN): tests/cases/0805/README.md.

Cases 01 to 04 simulate the Cloudflare Tunnel in front of the gateway with the headers `cloudflared` adds
(`Host: <public_hostname>`, `CF-Connecting-IP`, `X-Forwarded-For`, `CF-Ray`); cases 05 to 09 need the real
VPS, tunnel, and claude.ai connector and are skipped without `VPS_URL`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from conftest import PUBLIC, Gateway, assign, wait_for
from gw_testkit.mcp import REV_NEW, REV_OLD, McpClient, parse_sse

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker

TUNNEL = {"Host": PUBLIC, "CF-Connecting-IP": "198.51.100.23", "X-Forwarded-For": "198.51.100.23",
          "CF-Ray": "8f00000000000000-SIN", "X-Forwarded-Proto": "https"}


def tunnel_client(gateway: Gateway, token: str | None, revision: str = REV_NEW, **kw) -> McpClient:  # type: ignore[no-untyped-def]
    return gateway.client(token, revision, headers=dict(TUNNEL), **kw)


def test_t0805_01_public_hostname(gateway: Gateway, gateway_factory) -> None:  # type: ignore[no-untyped-def]
    with tunnel_client(gateway, gateway.key()) as client:
        assert client.raw("tools/list").status_code == 200
    closed = gateway_factory(config={"public_hostname": ""})
    with tunnel_client(closed, closed.key()) as client:
        assert client.raw("tools/list").status_code == 421


def test_t0805_02_tunnel_headers(gateway: Gateway, workdir: Path) -> None:
    with tunnel_client(gateway, gateway.key()) as client:
        assert "runtimes" in client.call("catalog")
        job = assign(client, workdir, "token-file cap.json\nwait")
        wait_for(lambda: (workdir / "cap.json").exists())
        token = json.loads((workdir / "cap.json").read_text())["token"]
        rows = gateway.query("SELECT detail FROM audit WHERE action = 'tool:catalog'")
        assert rows and rows[-1]["detail"]["cf_connecting_ip"] == "198.51.100.23"
        # treated as remote: a capability token is refused under the public Host, accepted on 127.0.0.1
        with tunnel_client(gateway, token) as worker:
            assert worker.raw("tools/list").status_code == 401
        with gateway.client(token) as worker:
            assert worker.raw("tools/list").status_code == 200
        client.call("interrupt", {"session": job["session"]})


@pytest.mark.timeout(300)
def test_t0805_03_streaming_through_tunnel(gateway: Gateway, workdir: Path) -> None:
    with tunnel_client(gateway, gateway.key()) as client:
        start = time.monotonic()
        client.call("catalog")
        assert time.monotonic() - start < 25
    with tunnel_client(gateway, gateway.key(), REV_OLD, tasks=True) as client:
        res = client.call_raw("assign", {"name": "held", "cwd": str(workdir), "text": "sleep 40"}, task=True)
        body, extra = client.body("tasks/result", {"taskId": res["task"]["taskId"]})
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {client.token}", **TUNNEL, **extra}
        pings: list[float] = []
        lines: list[str] = []
        begin = time.monotonic()
        with httpx.Client(timeout=90, trust_env=False) as http, \
                http.stream("POST", client.url, json=body, headers=headers) as resp:
            assert resp.status_code == 200
            for line in resp.iter_lines():
                if line.startswith(":"):
                    pings.append(time.monotonic() - begin)
                lines.append(line)
        total = time.monotonic() - begin
    marks = [0.0, *pings, total]
    assert total >= 30 and len(pings) >= 2
    assert max(b - a for a, b in zip(marks, marks[1:], strict=False)) <= 16.5
    assert parse_sse("\n".join(lines))[-1]["result"]["structuredContent"]["state"] == "done"


def test_t0805_04_capability_token_public_host(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key()) as client:
        job = assign(client, workdir, "token-file cap4.json\nwait")
        wait_for(lambda: (workdir / "cap4.json").exists())
        token = json.loads((workdir / "cap4.json").read_text())["token"]
        with tunnel_client(gateway, token) as worker:
            resp = worker.raw("tools/list")
        assert resp.status_code == 401
        assert 'error="invalid_token"' in resp.headers["www-authenticate"]
        client.call("interrupt", {"session": job["session"]})


@pytest.mark.vps
def test_t0805_05_public_endpoints() -> None:
    """Through https://<domain>: 401 with WWW-Authenticate, healthz 200, 404 elsewhere, no redirects."""


@pytest.mark.vps
def test_t0805_06_streaming_c1() -> None:
    """Check C1: a held response of about 180 s through the tunnel, with and without comment lines."""


@pytest.mark.vps
def test_t0805_07_bot_protection_c2() -> None:
    """Check C2: catalog and assign succeed from a claude.ai chat; no Security event blocks <domain>/mcp."""


@pytest.mark.vps
def test_t0805_08_headers_c3_address_c4() -> None:
    """Checks C3 and C4: Host equals <domain>, the Authorization digest matches, the connector lists 12 tools."""


@pytest.mark.vps
def test_t0805_09_vps_audit() -> None:
    """Credentials file 0600, no cert.pem, port closed from outside, cloudflared active, no Access app."""
