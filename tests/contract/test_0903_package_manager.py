"""Contract tests for position 0903 (package manager and service): tests/cases/0903/README.md.

Cases 01 to 08 run in the test image: `uv` checks the lockfile offline, the image holds the production
install `/opt/prod-venv` made with `uv sync --locked --no-dev --no-editable`, and the launchd and systemd
templates are rendered for user `tester`. Cases 09 and 10 need a Mac and a VPS and are skipped.
"""

from __future__ import annotations

import configparser
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
from conftest import APP_DIR, FAKE_AGENT, MCP_GATEWAY, ROOT, Gateway, assign, group_alive, pid_alive, wait_for

PROD_VENV = Path(os.environ.get("GW_PROD_VENV", "/opt/prod-venv"))
TESTER_HOME = "/home/tester"
PROJECT_DIR = f"{TESTER_HOME}/mcp-agent-gateway/app"  # the app/ folder of a checkout, where uv sync puts .venv
KEY_SHAPED = re.compile(r"gwk_[0-9a-f]{8}_|gwc_[0-9a-f]{8}_|sk-[A-Za-z0-9]{16,}|[A-Za-z0-9+_-]{40,}")
DEV_ONLY = ("pytest", "pytest-asyncio", "pytest-timeout", "mypy", "pglast", "gw-testkit")


def render(template: str) -> str:
    text = (APP_DIR / "service" / template).read_text()
    return text.replace("{{HOME}}", TESTER_HOME).replace("{{PROJECT_DIR}}", PROJECT_DIR)


@pytest.mark.unit
def test_t0903_01_lockfile(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv, "uv is not installed in the test image"
    proc = subprocess.run([uv, "lock", "--check", "--offline"], cwd=APP_DIR, capture_output=True, text=True,
                          env={**os.environ, "UV_CACHE_DIR": str(tmp_path / "uv")}, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert (APP_DIR / "uv.lock").is_file()
    assert (APP_DIR / ".python-version").read_text().strip() == "3.13"


@pytest.mark.unit
def test_t0903_02_production_install() -> None:
    for name in ("mcp-gateway", "gw-admin"):
        assert (PROD_VENV / "bin" / name).is_file(), f"{name} missing from {PROD_VENV}"
    out = subprocess.run([str(PROD_VENV / "bin" / "mcp-gateway"), "--version"], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "mcp-gateway 0.5.0"
    names = subprocess.run([str(PROD_VENV / "bin" / "python"), "-c",
                            "import importlib.metadata as m; print('\\n'.join(d.metadata['Name'] for d in m.distributions()))"],
                           capture_output=True, text=True, timeout=60).stdout.lower().split()
    installed = {n.replace("_", "-") for n in names}
    assert "mcp-gateway" in installed
    assert not installed & set(DEV_ONLY)


@pytest.mark.integration
def test_t0903_03_check(tmp_path: Path) -> None:
    sample = (ROOT / "tests" / "config" / "config.toml").read_text()
    sample = re.sub(r'(?m)^data_dir = .*$', f'data_dir = "{tmp_path / "data"}"', sample)
    config = tmp_path / "config.toml"
    config.write_text(sample)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GW_")}
    env.update({"GW_CONFIG": str(config), "HOME": str(tmp_path)})
    proc = subprocess.run([MCP_GATEWAY, "check"], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.strip().splitlines()
    assert [line.split()[:3] for line in lines] == [
        ["ok", "config", str(config)], ["ok", "database", str(tmp_path / "data")], ["ok", "notify_codex", "true"],
        ["ok", "runtime", "fake:"], ["ok", "runtime", "fake-bare:"]]


INVALID = [
    ({"foo": 1}, "foo"),
    ({"bind": "0.0.0.0"}, "bind"),
    ({"port": 80}, "port"),
    ({"allowed_roots": ["work"]}, "allowed_roots"),
    ({"allowed_roots": ["/"]}, "allowed_roots"),
    ({"allowed_roots": ["$HOME"]}, "allowed_roots"),
    ({"allowed_roots": []}, "allowed_roots"),
    ({"keepalive_s": 40}, "keepalive_s"),
    # removed in 0.3.0 by decision 11: the runtime CLIs own sandbox and network access
    ({"policy": {"on_unknown": "allow"}}, "policy"),
    ({"runtimes": {"fake": {"cli": FAKE_AGENT, "network": True}}}, "runtimes.fake.network"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("change", "key"), INVALID, ids=[f"{k}-{n}" for n, (_, k) in enumerate(INVALID)])
def test_t0903_04_invalid_config(gateway_factory, change: dict, key: str) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(start=False)
    home = gw.root / "home"
    home.mkdir(exist_ok=True)
    if change.get("allowed_roots") == ["$HOME"]:
        change = {"allowed_roots": [str(home)]}
    gw.config.update(change)
    gw.write_config()
    proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2, proc.stderr
    assert f"configuration error in {key}" in proc.stderr
    if key in ("policy", "runtimes.fake.network"):
        assert "runtime CLI's own configuration" in proc.stderr


@pytest.mark.integration
def test_t0903_11_approvals_shown(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"runtimes": {"fake": {"cli": FAKE_AGENT, "approvals": "cli"},
                                              "fake-bare": {"cli": FAKE_AGENT}}}, start=False)
    proc = subprocess.run([MCP_GATEWAY, "check"], env=gw.env(), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = {line.split()[2]: line for line in proc.stdout.splitlines() if line.split()[1:2] == ["runtime"]}
    assert lines["fake:"].endswith("approvals cli") and lines["fake-bare:"].endswith("approvals auto")
    code, out, err = gw.admin("status", "--json")
    assert code == 0, err
    runtimes = json.loads(out)["runtimes"]
    assert runtimes["fake"]["approvals"] == "cli" and runtimes["fake-bare"]["approvals"] == "auto"


@pytest.mark.integration
@pytest.mark.parametrize("value", ["yes", "never", True, ""])
def test_t0903_12_invalid_approvals(gateway_factory, value: object) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"runtimes": {"fake": {"cli": FAKE_AGENT, "approvals": value}}}, start=False)
    proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2, proc.stderr
    assert "configuration error in runtimes.fake.approvals" in proc.stderr and '"cli" or "auto"' in proc.stderr


@pytest.mark.integration
def test_t0903_13_notify_codex_key(gateway_factory, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # decision 16: the top-level notify_codex key, default true, shown by check; a non-boolean exits 2
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 0\n")
    codex.chmod(0o755)
    runtimes = {"fake": {"cli": FAKE_AGENT}, "codex": {"enabled": False, "cli": str(codex)}}
    expected = {None: f"ok notify_codex true (codex queue through {codex})", False: "ok notify_codex false"}
    for value, line in expected.items():
        extra = {"runtimes": runtimes} if value is None else {"runtimes": runtimes, "notify_codex": value}
        gw = gateway_factory(config=extra, start=False)
        proc = subprocess.run([MCP_GATEWAY, "check"], env=gw.env(), capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert line in proc.stdout.splitlines()
    gw = gateway_factory(start=False)
    proc = subprocess.run([MCP_GATEWAY, "check"], env=gw.env(), capture_output=True, text=True, timeout=120)
    assert "ok notify_codex true (no message is sent: [runtimes.codex].cli is not an executable file)" \
        in proc.stdout.splitlines()
    for value in ("yes", 1):
        gw = gateway_factory(config={"notify_codex": value}, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "configuration error in notify_codex: must be true or false" in proc.stderr


@pytest.mark.unit
def test_t0903_05_launchd_template() -> None:
    plist = plistlib.loads(render("local.mcp-gateway.plist.template").encode())
    assert plist["Label"] == "local.mcp-gateway"
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert plist["ExitTimeOut"] > 30   # SIGTERM to SIGKILL wait above the gateway's 30-second shutdown
    env = plist["EnvironmentVariables"]
    paths = [*plist["ProgramArguments"][:1], plist["WorkingDirectory"], env["HOME"], plist["StandardOutPath"],
             plist["StandardErrorPath"], *env["PATH"].split(":")]
    assert all(p.startswith("/") for p in paths), paths


@pytest.mark.unit
def test_t0903_06_systemd_template(tmp_path: Path) -> None:
    text = render("mcp-gateway.service.template")
    analyze = shutil.which("systemd-analyze")  # absent from python:3.13-slim; the static parse always runs
    if analyze:
        unit = tmp_path / "mcp-gateway.service"
        unit.write_text(text)
        proc = subprocess.run([analyze, "verify", "--user", str(unit)], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
    parser = configparser.ConfigParser(strict=False, interpolation=None, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string(text)
    assert set(parser.sections()) == {"Unit", "Service", "Install"}
    service = parser["Service"]
    assert service["ExecStart"].split()[0].startswith("/") and service["WorkingDirectory"].startswith("/")
    assert service["Restart"] == "on-failure" and service["KillMode"] == "control-group"
    assert int(service["TimeoutStopSec"]) > 30
    assert parser["Install"]["WantedBy"] == "default.target"


@pytest.mark.unit
def test_t0903_07_no_relative_paths_or_keys() -> None:
    files = {"plist": render("local.mcp-gateway.plist.template"), "unit": render("mcp-gateway.service.template"),
             "config": (APP_DIR / "config.example.toml").read_text()}
    for name, text in files.items():
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
        body = "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())
        assert "~" not in body, name
        assert not re.search(r"(?<![\w/.])\.\.?/", body), name
        assert not KEY_SHAPED.search(body.replace(PROJECT_DIR, "")), name
    config = files["config"]
    for value in re.findall(r'(?m)^\s*(?:cli|data_dir)\s*=\s*"([^"]*)"', config):
        assert value == "" or value.startswith("/"), value
    roots = re.search(r"(?m)^allowed_roots\s*=\s*\[(.*?)\]", config)
    assert roots and all(r.startswith("/") for r in re.findall(r'"([^"]+)"', roots.group(1)))


@pytest.mark.integration
def test_t0903_08_sigterm(gateway: Gateway, workdir: Path) -> None:
    with gateway.client(gateway.key()) as client:
        job = assign(client, workdir, "spawn-child 600\nwait")
        events = wait_for(lambda: [e for e in client.call("transcript", {"session": job["session"]})["events"]
                                   if e["kind"] == "tool_call"])
    grandchild = int(events[0]["data"]["pid"])
    pgid = gateway.query("SELECT pgid FROM jobs WHERE id = ?", (job["job"],))[0]["pgid"]
    assert group_alive(pgid) and pid_alive(grandchild)
    start = time.monotonic()
    code = gateway.stop(signal.SIGTERM, timeout=35)
    assert time.monotonic() - start < 30 and code == 0, gateway.logs()[-2000:]
    assert gateway.query("SELECT state FROM jobs WHERE id = ?", (job["job"],))[0]["state"] == "interrupted"
    assert not group_alive(pgid) and not pid_alive(grandchild)


@pytest.mark.live
def test_t0903_09_launchd_on_mac() -> None:
    """On a Mac: load, kickstart -k, reboot logged in and without a console login; record the Keychain result."""


@pytest.mark.vps
def test_t0903_10_systemd_on_vps() -> None:
    """On a VPS: enable-linger, enable the unit, log out, reboot; systemctl --user stop leaves no job process."""
