"""Contract tests for position 0903 (package manager and service): tests/cases/0903/README.md.

Cases 01 to 08, 11 to 16, 18, 20, and 25 run in the test image: `uv` checks the lockfile offline, the image holds the
production install `/opt/prod-venv` made with `uv sync --locked --no-dev --no-editable`, and the launchd and
systemd templates are rendered for user `tester`. Cases 09, 10, 19, and 21 need a Mac or a Linux host with a real
service manager and are skipped as not-tested-for-real. Case 17 is retired (ADR 0023) and has no test.
"""

from __future__ import annotations

import argparse
import configparser
import io
import json
import os
import plistlib
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import httpx
import pytest
from conftest import (APP_DIR, FAKE_AGENT, GW_ADMIN, MCP_GATEWAY, PUBLIC, ROOT, WORK, Gateway, assign, err, fake_client,
                      group_alive, pid_alive, run, runs, wait_for)

from mcp_gateway import service

PROD_VENV = Path(os.environ.get("GW_PROD_VENV", "/opt/prod-venv"))
TESTER_HOME = "/home/tester"
PROJECT_DIR = f"{TESTER_HOME}/.mcp-agent-gateway"  # the runtime folder that holds .venv (MCP service layout v3)
KEY_SHAPED = re.compile(r"gwk_[0-9a-f]{8}_|gwc_[0-9a-f]{8}_|sk-[A-Za-z0-9]{16,}|[A-Za-z0-9+_-]{40,}")
DEV_ONLY = ("pytest", "pytest-asyncio", "pytest-timeout", "mypy", "pglast", "gw-testkit")


def render(template: str) -> str:
    text = (APP_DIR / "service" / template).read_text()
    path = f"{TESTER_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin"
    return (text.replace("{{HOME}}", TESTER_HOME).replace("{{PROJECT_DIR}}", PROJECT_DIR).replace("{{PATH}}", path)
            .replace("{{CREDENTIALS}}\n", ""))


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
    version = tomllib.loads((APP_DIR / "pyproject.toml").read_text())["project"]["version"]
    assert out.returncode == 0 and out.stdout.strip() == f"mcp-gateway {version}" == "mcp-gateway 1.0.0"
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
        ["ok", "secrets", f"{tmp_path}/.config/mcp-agent-gateway/secrets:"],
        ["ok", "runtime", "fake:"], ["ok", "runtime", "fake-bare:"]]
    assert lines[3].endswith(": none"), lines[3]


INVALID = [
    ({"foo": 1}, "foo"),
    ({"bind": "0.0.0.0"}, "bind"),
    ({"port": 80}, "port"),
    ({"allowed_roots": ["work"]}, "allowed_roots"),
    ({"allowed_roots": ["/"]}, "allowed_roots"),
    ({"allowed_roots": ["$HOME"]}, "allowed_roots"),
    # empty allowed_roots: allowed since layout v3 while team folders are on (T0903-34), refused when they are off
    ({"allowed_roots": [], "workspaces": {"enabled": False}}, "allowed_roots"),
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
def test_t0903_27_connectors_key(gateway_factory, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """`[runtimes] connectors` and `[runtimes.<name>] connectors`: booleans, default off, per-runtime override."""
    from mcp_gateway.settings import load_settings

    bad = [({"connectors": "yes", "fake": {"cli": FAKE_AGENT}}, "runtimes.connectors"),
           ({"connectors": 1, "fake": {"cli": FAKE_AGENT}}, "runtimes.connectors"),
           ({"fake": {"cli": FAKE_AGENT, "connectors": "on"}}, "runtimes.fake.connectors"),
           ({"fake": {"cli": FAKE_AGENT, "connectors": ""}}, "runtimes.fake.connectors")]
    for runtimes, key in bad:
        gw = gateway_factory(config={"runtimes": runtimes}, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2, proc.stderr
        assert f"configuration error in {key}: must be true or false" in proc.stderr, proc.stderr

    def effective(runtimes: dict) -> dict[str, bool]:  # type: ignore[type-arg]
        gw = gateway_factory(config={"runtimes": runtimes}, start=False)
        return {n: r.connectors for n, r in load_settings(gw.config_path).runtimes.items()}

    two = {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT}}
    assert effective(two) == {"fake": False, "fake-bare": False}
    assert effective({"connectors": True, **two}) == {"fake": True, "fake-bare": True}
    assert effective({"connectors": True, "fake": {"cli": FAKE_AGENT, "connectors": False},
                      "fake-bare": {"cli": FAKE_AGENT}}) == {"fake": False, "fake-bare": True}
    assert effective({"fake": {"cli": FAKE_AGENT, "connectors": True},
                      "fake-bare": {"cli": FAKE_AGENT}}) == {"fake": True, "fake-bare": False}
    # one warning at start for a runtime that cannot enforce `off`; none when connectors are on
    off = gateway_factory(config={"runtimes": two})
    on = gateway_factory(config={"runtimes": {"connectors": True, **two}})
    assert off.logs().count("fake-bare: connectors are off in the configuration") == 1
    assert "fake: connectors are off" not in off.logs() and "connectors are off" not in on.logs()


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
    plist = plistlib.loads(render("local.mcp-agent-gateway.plist.template").encode())
    assert plist["Label"] == "local.mcp-agent-gateway"
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert plist["ExitTimeOut"] > 30   # SIGTERM to SIGKILL wait above the gateway's 30-second shutdown
    env = plist["EnvironmentVariables"]
    paths = [*plist["ProgramArguments"][:1], plist["WorkingDirectory"], env["HOME"], plist["StandardOutPath"],
             plist["StandardErrorPath"], *env["PATH"].split(":")]
    assert all(p.startswith("/") for p in paths), paths


@pytest.mark.unit
def test_t0903_06_systemd_template(tmp_path: Path) -> None:
    text = render("mcp-agent-gateway.service.template")
    analyze = shutil.which("systemd-analyze")  # absent from python:3.13-slim; the static parse always runs
    if analyze:
        unit = tmp_path / "mcp-agent-gateway.service"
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
    # the user manager has no such unit; the parser keeps only the last of repeated keys, so read the lines
    assert not [line for line in text.splitlines() if "network-online.target" in line and not line.startswith("#")]
    # MCP service layout v3: the unit creates every folder but the data folder, each with mode 0700
    for kind in ("Configuration", "State", "Cache", "Logs", "Runtime"):
        assert service[f"{kind}Directory"] == "mcp-agent-gateway", kind
        assert service[f"{kind}DirectoryMode"] == "0700", kind
    assert "LoadCredential" not in service   # no secret file, no credential line


@pytest.mark.unit
def test_t0903_07_no_relative_paths_or_keys() -> None:
    files = {"plist": render("local.mcp-agent-gateway.plist.template"), "unit": render("mcp-agent-gateway.service.template"),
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


@pytest.mark.live
def test_t0903_10_systemd_on_linux_host() -> None:
    """On a Linux host: enable-linger, enable the unit, log out, reboot; systemctl --user stop leaves no job process."""


# ---- gw-admin setup and gw-admin service (contract 0903 v6) ------------------------------------------

STAND_INS = {"claude": "claude", "codex": "codex", "antigravity": "agy", "opencode": "opencode"}


def stand_ins(folder: Path, names: tuple[str, ...] = tuple(STAND_INS.values())) -> Path:
    """Runtime stand-ins: a version line, a login check that passes, else `fake-agent`."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        script = folder / name
        script.write_text(f"#!/bin/sh\ncase \"$1\" in\n  --version) echo \"{name} 2.6.4\"; exit 0;;\n"
                          f"  models) echo opencode/free; exit 0;;\n  auth|login) exit 0;;\nesac\nexec {FAKE_AGENT} \"$@\"\n")
        script.chmod(0o755)
    return folder


def setup_env(tmp_path: Path, bin_dir: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GW_")}
    (tmp_path / "home").mkdir(parents=True, exist_ok=True)
    env.update({"GW_CONFIG": str(tmp_path / "cfg" / "config.toml"), "XDG_DATA_HOME": str(tmp_path / "xdg"),
                "HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:/usr/bin:/bin",
                "GW_SETUP_ADAPTER": "gw_testkit.fake_runtime:FakeRuntime", "NO_PROXY": "*", "no_proxy": "*"})
    env.update(extra)
    return env


def gw_admin(env: dict[str, str], *args: str, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run([GW_ADMIN, *args], env=env, capture_output=True, text=True, timeout=timeout)


def roots(tmp_name: str) -> list[Path]:
    base = WORK / f"setup-{tmp_name}"
    folders = [base / "a", base / "b"]
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    return folders


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_t0903_14_setup_first_run(tmp_path: Path) -> None:
    env = setup_env(tmp_path, stand_ins(tmp_path / "bin"))
    a, b = roots(tmp_path.name)
    proc = gw_admin(env, "setup", "--root", str(a), "--root", str(b))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    for name, cli in STAND_INS.items():
        version = "2.6.4" if name == "opencode" else f"{cli} 2.6.4"
        assert f"pass {name} {version} approvals auto" in lines, proc.stdout
    assert any("unattended" in line and "Google" in line and "terms" in line for line in lines)
    config = Path(env["GW_CONFIG"])
    assert stat_mode(config) == 0o600 and stat_mode(config.parent) == 0o700
    data = tomllib.loads(config.read_text())
    assert data["allowed_roots"] == [str(a), str(b)]
    for name, cli in STAND_INS.items():
        entry = data["runtimes"][name]
        assert entry["enabled"] is True and entry["cli"] == str(tmp_path / "bin" / cli) and entry["approvals"] == "auto"
    check = subprocess.run([MCP_GATEWAY, "check"], env=env, capture_output=True, text=True, timeout=120)
    assert check.returncode == 0, check.stdout + check.stderr
    rows = Store_rows(tmp_path / "xdg" / "mcp-agent-gateway", "SELECT outcome, detail FROM audit WHERE action = 'admin:setup'")
    assert [r["outcome"] for r in rows] == ["ok"]
    assert set(rows[0]["detail"]["runtimes"]) == set(STAND_INS)
    checks = Store_rows(tmp_path / "xdg" / "mcp-agent-gateway", "SELECT runtime, contract_state, cli_version FROM runtime_checks")
    assert {r["runtime"]: (r["contract_state"], r["cli_version"]) for r in checks} == {
        name: ("ok", "2.6.4") for name in STAND_INS}
    assert not [p for p in a.iterdir() if p.name.startswith("gw-setup-")]


def stat_mode(path: Path) -> int:
    return os.stat(path).st_mode & 0o777


def Store_rows(data_dir: Path, sql: str) -> list[dict]:  # noqa: N802
    from gw_store import Store

    store = Store(data_dir, migrate=False, check=False)
    try:
        return store._q(sql)  # noqa: SLF001 - test inspection
    finally:
        store.close()


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_t0903_15_setup_failures_check_and_rewrite(tmp_path: Path) -> None:
    bin_dir = stand_ins(tmp_path / "bin", ("claude", "codex"))        # agy is missing
    env = setup_env(tmp_path, bin_dir, GW_FAKE_LOGGED_IN_CODEX="0", GW_FAKE_ASK_FIRST_CLAUDE="touch x")
    a, _ = roots(tmp_path.name)
    config = Path(env["GW_CONFIG"])
    config.parent.mkdir(mode=0o700)
    config.write_text(f'allowed_roots = ["{a}"]\nkeepalive_s = 10\n\n[limits]\ndepth = 2\nfanout = 4\n'
                      'concurrent_per_root = 8\nroot_budget_s = 7200\nmax_running = 3\n\n'
                      '[runtimes.claude]\napprovals = "cli"\n')
    proc = gw_admin(env, "setup")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    fails = {line.split()[1]: line for line in proc.stdout.splitlines() if line.startswith("fail ")}
    assert set(fails) == set(STAND_INS), proc.stdout
    assert "touch x" in fails["claude"] and "not logged in" in fails["codex"] and "agy" in fails["antigravity"]
    data = tomllib.loads(config.read_text())
    assert all(data["runtimes"][name]["enabled"] is False for name in STAND_INS)
    assert data["runtimes"]["claude"]["approvals"] == "cli"
    assert data["keepalive_s"] == 10 and data["limits"] == {"max_running": 3}
    before = config.read_bytes()
    proc = gw_admin(env, "setup", "--check")
    assert proc.returncode == 1 and config.read_bytes() == before
    fresh = setup_env(tmp_path / "second", bin_dir)
    assert gw_admin(fresh, "setup", "--root", "relative/path").returncode == 2 and not Path(fresh["GW_CONFIG"]).exists()
    # Layout v3 (ADR 0027): a first setup without --root writes no allowed root; the contract check and every session
    # work in the team folders of the data folder
    proc = gw_admin(fresh, "setup")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert tomllib.loads(Path(fresh["GW_CONFIG"]).read_text())["allowed_roots"] == []
    teams = tmp_path / "second" / "xdg" / "mcp-agent-gateway" / "teams"
    assert teams.is_dir() and stat_mode(teams) == 0o700 and not [p for p in teams.iterdir() if p.name.startswith("gw-")]


def launch_stand_ins(folder: Path) -> Path:
    """`launchctl` and `systemctl` stand-ins that record their argv and exit 0; `launchctl print` finds no service."""
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "service-argv.jsonl"
    for name in ("launchctl", "systemctl"):
        script = folder / name
        script.write_text(f"#!{os.path.realpath(sys.executable)}\nimport json, sys\n"
                          f"open({str(log)!r}, 'a').write(json.dumps([{name!r}, *sys.argv[1:]]) + '\\n')\n"
                          "sys.exit(113 if sys.argv[1] == 'print' else 0)\n")
        script.chmod(0o755)
    return log


def calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_t0903_16_service_install_and_uninstall(gateway: Gateway, tmp_path: Path) -> None:
    log = launch_stand_ins(tmp_path / "bin")
    home = gateway.root / "home"
    uid = os.getuid()
    base = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "GW_INSTALL_DIR": str(APP_DIR)}
    plist = home / "Library" / "LaunchAgents" / "local.mcp-agent-gateway.plist"
    unit = home / ".config" / "systemd" / "user" / "mcp-agent-gateway.service"
    code, out, errtext = gateway.admin("service", "install", env={**base, "GW_SERVICE_PLATFORM": "darwin"})
    assert code == 0, out + errtext
    parsed = plistlib.loads(plist.read_bytes())
    assert parsed["Label"] == "local.mcp-agent-gateway" and parsed["ExitTimeOut"] > 30
    assert parsed["EnvironmentVariables"]["HOME"] == str(home)
    assert FAKE_AGENT.rsplit("/", 1)[0] in parsed["EnvironmentVariables"]["PATH"].split(":")
    assert ["launchctl", "bootstrap", f"gui/{uid}", str(plist)] in calls(log)
    code, out, errtext = gateway.admin("service", "install", env={**base, "GW_SERVICE_PLATFORM": "linux"})
    assert code == 0, out + errtext
    parser = configparser.ConfigParser(strict=False, interpolation=None, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string(unit.read_text())
    assert parser["Service"]["ExecStart"].startswith(str(APP_DIR)) and parser["Service"]["KillMode"] == "control-group"
    linux = [c for c in calls(log) if c[0] == "systemctl"]
    assert linux[-2:] == [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", "mcp-agent-gateway"]]
    gateway.stop()
    start = time.monotonic()
    code, out, errtext = gateway.admin("service", "install", env={**base, "GW_SERVICE_PLATFORM": "linux"})
    assert code == 1 and 14 < time.monotonic() - start < 40 and "healthz" in errtext
    for platform, path in (("darwin", plist), ("linux", unit)):
        for _ in range(2):
            code, out, errtext = gateway.admin("service", "uninstall", env={**base, "GW_SERVICE_PLATFORM": platform})
            assert code == 0, out + errtext
        assert not path.exists()
    assert ["launchctl", "bootout", f"gui/{uid}/local.mcp-agent-gateway"] in calls(log)
    assert ["systemctl", "--user", "disable", "--now", "mcp-agent-gateway"] in calls(log)
    assert gateway.config_path.exists() and gateway.data_dir.exists()


INVALID_V4 = [
    ({"peers": {"enabled": "yes"}}, "peers.enabled"),
    ({"public": {"url": "https://gw.example.test/mcp"}}, "public"),
    ({"limits": {"peer_jobs_per_hour": 0}}, "limits.peer_jobs_per_hour"),
    *[({"public_path": value}, "public_path") for value in ("agents", "/", "/agents/", "/a b", "/a?b", "/healthz", 1)],
]


@pytest.mark.integration
def test_t0903_18_config_version_4(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    for change, key in INVALID_V4:
        gw = gateway_factory(config=change, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and f"configuration error in {key}" in proc.stderr, (key, proc.stderr)
    old = {"depth": 2, "fanout": 4, "concurrent_per_root": 8, "root_budget_s": 7200}
    gw = gateway_factory(config={"limits": old})
    logs = gw.logs()
    for name, new in (("depth", "peer_jobs_per_hour"), ("fanout", "peer_jobs_per_hour"),
                      ("concurrent_per_root", "concurrent_per_team"), ("root_budget_s", "chain_budget_s")):
        warnings = [line for line in logs.splitlines() if f"limits.{name} is no longer used" in line]
        assert len(warnings) == 1 and new in warnings[0], (name, logs[-2000:])
    gw = gateway_factory(config={"public_path": "/agents"})   # served beside /mcp, with the same key check
    for path, status in (("/agents", 401), ("/mcp", 401), ("/other", 404)):
        assert httpx.post(f"{gw.base}{path}", json={}, trust_env=False).status_code == status, path


@pytest.mark.live
def test_t0903_19_setup_and_service_live() -> None:
    """On the user's Mac: gw-admin setup, then service install with launchd; each signed-in runtime passes."""


# ---- install layout (T0903-20, MCP service layout v3) ---------------------------------------------------


def healthy(port: int) -> bool:
    try:
        return httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=2, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_t0903_20_install_layout(tmp_path: Path) -> None:
    home = tmp_path / "home"
    log = launch_stand_ins(tmp_path / "service-bin")
    setup_bin = stand_ins(tmp_path / "setup-bin")
    claude, claude_log = fake_client(tmp_path / "client-claude", "claude")
    codex, codex_log = fake_client(tmp_path / "client-codex", "codex")
    root = WORK / f"layout-{tmp_path.name}" / "a"
    root.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GW_", "XDG_", "MCP_", "AGENT_", "CODEX_"))}
    env.update({"HOME": str(home), "PATH": f"{setup_bin}:{tmp_path / 'service-bin'}:/usr/bin:/bin",
                "GW_SETUP_ADAPTER": "gw_testkit.fake_runtime:FakeRuntime", "GW_INSTALL_DIR": str(APP_DIR),
                "NO_PROXY": "*", "no_proxy": "*"})
    config_dir = home / ".config" / "mcp-agent-gateway"
    data_dir = home / ".local" / "share" / "mcp-agent-gateway"
    serve = None
    try:
        proc = gw_admin(env, "setup", "--root", str(root))
        assert proc.returncode == 0, proc.stdout + proc.stderr
        config = config_dir / "config.toml"      # seeded by setup, edited by the owner afterwards: config
        assert config.is_file() and stat_mode(config) == 0o600 and stat_mode(config_dir) == 0o700
        assert stat_mode(config_dir / "secrets") == 0o700 and not list((config_dir / "secrets").iterdir())
        serve_log = (tmp_path / "serve.log").open("wb")
        serve = subprocess.Popen([MCP_GATEWAY, "serve"], env=env, stdout=serve_log, stderr=serve_log)
        assert wait_for(lambda: healthy(8766), 30), (tmp_path / "serve.log").read_text()[-2000:]
        assert (data_dir / "gateway.db").is_file()
        uid = os.getuid()
        for platform in ("darwin", "linux"):
            proc = gw_admin({**env, "GW_SERVICE_PLATFORM": platform}, "service", "install", timeout=120)
            assert proc.returncode == 0, (platform, proc.stdout + proc.stderr)
        plist = home / "Library" / "LaunchAgents" / "local.mcp-agent-gateway.plist"
        unit = home / ".config" / "systemd" / "user" / "mcp-agent-gateway.service"
        parsed = plistlib.loads(plist.read_bytes())
        logs = home / "Library" / "Logs" / "mcp-agent-gateway"    # layout v3: one folder, made by install
        assert parsed["Label"] == "local.mcp-agent-gateway" and unit.is_file()
        assert parsed["StandardOutPath"] == str(logs / "out.log")
        assert parsed["StandardErrorPath"] == str(logs / "err.log")
        assert logs.is_dir() and stat_mode(logs) == 0o700
        assert ["launchctl", "bootstrap", f"gui/{uid}", str(plist)] in calls(log)
        assert ["systemctl", "--user", "enable", "--now", "mcp-agent-gateway"] in calls(log)
        proc = gw_admin(env, "connect", "claude-code", "--cli", str(claude))
        assert proc.returncode == 0, proc.stdout + proc.stderr
        proc = gw_admin(env, "connect", "codex", "--cli", str(codex))
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert [r["argv"][:3] for r in runs(claude_log)] == [["mcp", "get", "mcp-agent-gateway"],
                                                             ["mcp", "add-json", "--scope"]]
        (add,) = runs(codex_log)
        assert add["argv"][:3] == ["mcp", "add", "mcp-agent-gateway"]
        assert add["argv"][-2:] == ["--bearer-token-env-var", "MCP_AGENT_GATEWAY_API_KEY"]
        assert "127.0.0.1:8766" in json.dumps(add["argv"]) and "127.0.0.1:8766" in runs(claude_log)[1]["stdin"]
        # the layout's exception: a key the app writes for a client on the same host, in the config folder, mode 0600
        env_file = config_dir / "mcp-agent-gateway-codex.env"
        assert env_file.read_text().startswith("export MCP_AGENT_GATEWAY_API_KEY=gwk_") and stat_mode(env_file) == 0o600
        for folder, name in ((tmp_path / "client-claude", "claude"), (tmp_path / "client-codex", "codex")):
            assert json.loads((folder / f"{name}-servers.json").read_text()) == ["mcp-agent-gateway"]
        for platform in ("darwin", "linux"):
            proc = gw_admin({**env, "GW_SERVICE_PLATFORM": platform}, "service", "uninstall")
            assert proc.returncode == 0, (platform, proc.stdout + proc.stderr)
        assert not plist.exists() and not unit.exists() and (data_dir / "gateway.db").exists()
    finally:
        if serve is not None:
            serve.send_signal(signal.SIGTERM)
            serve.wait(40)


@pytest.mark.live
def test_t0903_21_install_layout_live() -> None:
    """On the user's Mac and on a Linux host: install as in deployment/README.md, connect both clients, and run a
    job; the unit or agent is named mcp-agent-gateway, and the four folders hold what the layout says."""


# ---- version 7: gw-admin runtimes check and update (ADR 0024) ------------------------------------------------


def _versioned(gateway_factory, tmp_path: Path, version: str = "0.6.0"):  # type: ignore[no-untyped-def]
    """A gateway whose fake-agent reads its version from a file, as a CLI that updates itself would change."""
    vf = tmp_path / "fake-version"
    vf.write_text(version + "\n")
    return gateway_factory(env={"FAKE_AGENT_VERSION_FILE": str(vf)}), vf


def _row(gw: Gateway, runtime: str = "fake") -> dict:
    return gw.query("SELECT * FROM runtime_checks WHERE runtime = ?", (runtime,))[0]


def _simple_run(client, workdir: Path, task: str, runtime: str = "fake") -> dict:  # type: ignore[no-untyped-def]
    return client.call(runtime, {"name": f"s-{os.urandom(3).hex()}", "cwd": str(workdir), "task": task})


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_t0903_22_runtimes_check(gateway_factory, tmp_path: Path, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw, vf = _versioned(gateway_factory, tmp_path)
    code, out, err = gw.admin("runtimes", "check", timeout=200)
    assert code == 0, out + err
    assert out.splitlines() == ["fake 0.6.0: contract ok", "fake-bare 0.6.0: contract ok"]
    code, out, err = gw.admin("runtimes", "check", "fake", "--json", timeout=200)
    assert code == 0, err
    data = json.loads(out)["runtimes"]
    assert [r["runtime"] for r in data] == ["fake"] and data[0]["passed"] is True
    assert [s["step"] for s in data[0]["steps"]] == ["version", "login", "models", "smoke", "interrupt", "isolation"]
    vf.write_text("0.6.1-broken\n")
    code, out, err = gw.admin("runtimes", "check", "fake", timeout=200)
    assert code == 1 and out.startswith("fake 0.6.1-broken: contract failed at smoke:"), out + err
    row = _row(gw)
    assert (row["contract_state"], row["cli_version"], row["activity"]) == ("failed", "0.6.1-broken", None)
    with gw.client(gw.key(tools="simple")) as client:
        res = _simple_run(client, workdir, "echo x")
        assert res["error"]["code"] == "disabled_runtime" and "0.6.1-broken" in res["error"]["reason"]
    audit = gw.query("SELECT outcome, target FROM audit WHERE action = 'admin:runtimes-check' ORDER BY id")
    assert [(r["target"], r["outcome"]) for r in audit] == [("fake", "ok"), ("fake-bare", "ok"), ("fake", "ok"),
                                                              ("fake", "failed")]
    assert gw.admin("runtimes", "check", "claude")[0] == 2      # not configured


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_t0903_23_runtimes_update(gateway_factory, tmp_path: Path, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw, vf = _versioned(gateway_factory, tmp_path)
    with gw.client(gw.key(tools="simple")) as client:
        busy = _simple_run(client, workdir, "sleep 6")
        wait_for(lambda: gw.query("SELECT state FROM jobs WHERE id = ?", (busy["job"],))[0]["state"] == "running")
        proc = subprocess.Popen([GW_ADMIN, "runtimes", "update", "fake", "--timeout", "60"],
                                env=gw.env(FAKE_AGENT_NEXT_VERSION="0.6.5"), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        wait_for(lambda: _row(gw)["activity"] == "updating")
        refused = _simple_run(client, workdir, "echo refused")
        assert refused["error"]["code"] == "runtime_updating"
        out, err = proc.communicate(timeout=300)
        assert proc.returncode == 0, out + err
        lines = out.splitlines()
        assert f"$ {FAKE_AGENT} update" in lines and "  updated 0.6.0 -> 0.6.5" in lines
        assert "fake: version 0.6.0 -> 0.6.5" in lines and lines[-1] == "fake 0.6.5: contract ok"
        assert client.wait_job(busy["job"])["state"] == "done"            # drained, not stopped
        row = _row(gw)
        assert (row["contract_state"], row["cli_version"], row["activity"]) == ("ok", "0.6.5", None)
        assert client.wait_job(_simple_run(client, workdir, "echo after")["job"])["state"] == "done"

        long = _simple_run(client, workdir, "sleep 120")
        wait_for(lambda: gw.query("SELECT state FROM jobs WHERE id = ?", (long["job"],))[0]["state"] == "running")
        code, out, err = gw.admin("runtimes", "update", "fake", "--timeout", "1", timeout=120)
        assert code == 1 and "still running" in out and "--force" in out and vf.read_text().strip() == "0.6.5"
        assert _row(gw)["activity"] is None
        code, out, err = gw.admin("runtimes", "update", "fake", "--timeout", "1", "--force", timeout=300)
        assert code == 0 and "stopping 1 running jobs" in out, out + err
        stopped = client.wait_job(long["job"])
        assert stopped["state"] == "interrupted" and "being updated" in stopped["error"]["message"]

        code, out, err = gw.admin("runtimes", "update", "fake", env={"FAKE_AGENT_UPDATE_FAIL": "1"}, timeout=300)
        assert code == 1 and "exited with status 1" in out and "contract ok" in out, out + err
        code, out, err = gw.admin("runtimes", "update", "fake", env={"FAKE_AGENT_NEXT_VERSION": "0.7.0-broken"},
                                  timeout=300)
        assert code == 1 and "fake 0.7.0-broken: contract failed at smoke:" in out, out + err
        res = _simple_run(client, workdir, "echo broken")
        assert res["error"]["code"] == "disabled_runtime" and "0.7.0-broken" in res["error"]["reason"]
    audit = gw.query("SELECT outcome, detail FROM audit WHERE action = 'admin:runtimes-update' ORDER BY id")
    assert [r["outcome"] for r in audit] == ["ok", "jobs_running", "ok", "failed", "failed"]
    assert (audit[0]["detail"]["version_before"], audit[0]["detail"]["version_after"]) == ("0.6.0", "0.6.5")
    assert audit[0]["detail"]["command"] == [FAKE_AGENT, "update"]


@pytest.mark.integration
def test_t0903_24_runtimes_update_refusals(gateway_factory, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    import argparse
    import asyncio
    import io

    from gw_store import Store
    from gw_testkit.fake_runtime import FakeRuntime
    from gw_tooling.runtime_api import RuntimeConfig, UpdatePlan
    from mcp_gateway import runtimes as rt
    from mcp_gateway.settings import load_settings

    gw = gateway_factory()
    code, out, err = gw.admin("runtimes", "update", "fake", "--method", "pip")
    assert code == 1 and "no install method pip" in out and "$ " not in out
    assert gw.admin("runtimes", "update", "fake", "--timeout", "-1")[0] == 2

    class Unknown(FakeRuntime):
        def update_plan(self, method: str | None = None) -> UpdatePlan:
            return UpdatePlan("unknown", None, "cannot tell how it was installed; run: vendor update")

    settings = load_settings(gw.config_path)
    store = Store(settings.data_dir)
    try:
        buf = io.StringIO()
        admin = rt.Admin(settings, store, buf, buf)
        unknown = Unknown(RuntimeConfig(cli=FAKE_AGENT), "fake")
        assert asyncio.run(rt.update_one(admin, "fake", unknown, None, False, 5)) is False
        assert "vendor update" in buf.getvalue() and "$ " not in buf.getvalue()
        assert store.runtime_check("fake")["activity"] is None  # type: ignore[index]
        monkeypatch.setattr(rt.os, "geteuid", lambda: 0)
        err_buf = io.StringIO()
        args = argparse.Namespace(runtimes_command="update", runtime="all", method=None, force=False, timeout=5)
        assert rt.runtimes_command(args, settings, store, io.StringIO(), err_buf) == 2
        assert "root" in err_buf.getvalue()
    finally:
        store.close()
    audit = gw.query("SELECT outcome FROM audit WHERE action = 'admin:runtimes-update' ORDER BY id")
    assert [r["outcome"] for r in audit] == ["invalid_argument", "skipped"]


@pytest.mark.integration
def test_t0903_25_workspaces_config(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    data_dir = WORK / f"gwdata-{secrets.token_hex(3)}"
    cases = [
        ({"workspaces": {"enabled": "yes"}}, "workspaces.enabled"),
        ({"workspaces": {"idle_days": -1}}, "workspaces.idle_days"),
        ({"workspaces": {"root": "teams"}}, "workspaces.root"),
        ({"workspaces": {"root": "/tmp/gw-teams"}}, "workspaces.root"),
        ({"workspaces": {"root": str(WORK)}}, "workspaces.root"),
        # a data folder inside an allowed root is refused before the workspaces are looked at (work-area rules)
        ({"data_dir": str(data_dir), "workspaces": {"root": str(data_dir / "teams")}}, "allowed_roots"),
        ({"workspaces": {"ttl": 3}}, "workspaces.ttl"),
    ]
    for change, key in cases:
        gw = gateway_factory(config=change, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and f"configuration error in {key}" in proc.stderr, (key, proc.stderr)
    # work areas (MCP service layout v2): an allowed root may not equal, contain, or lie inside the runtime,
    # configuration (with its secrets/), data, or state folder; $HOME and / are refused as roots
    for label in ("data", "config", "runtime", "state", "parent", "inside-config"):
        gw = gateway_factory(start=False)
        home = gw.root / "home"
        folder = {"data": gw.data_dir, "config": gw.config_dir, "runtime": home / ".mcp-agent-gateway",
                  "state": home / ".local" / "state" / "mcp-agent-gateway", "parent": gw.root,
                  "inside-config": gw.config_dir / "secrets"}[label]
        folder.mkdir(parents=True, exist_ok=True)
        gw.config["allowed_roots"] = [str(folder)]
        gw.write_config()
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "configuration error in allowed_roots" in proc.stderr, (label, proc.stderr)
        assert "overlaps the gateway's" in proc.stderr or label == "parent", (label, proc.stderr)
    for root in ("/", "$HOME"):
        gw = gateway_factory(start=False)
        gw.config["allowed_roots"] = [str(gw.root / "home") if root == "$HOME" else root]
        gw.write_config()
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "configuration error in allowed_roots" in proc.stderr, (root, proc.stderr)
    from mcp_gateway.settings import ConfigError, parse_workspaces
    for bad in ("/", str(Path.home())):   # defense in depth: parse_workspaces refuses them even inside a root list
        with pytest.raises(ConfigError, match="workspaces.root"):
            parse_workspaces({"root": bad}, [bad], Path("/data"), Path("/config"))
    with pytest.raises(ConfigError, match="overlaps the gateway's runtime folder"):
        parse_workspaces({"root": str(Path.home() / ".mcp-agent-gateway" / "w")}, [str(Path.home())], Path("/data"), Path("/config"))


@pytest.mark.integration
def test_t0903_26_files_config(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    cases = [
        ({"files": {"enabled": "yes"}}, "files.enabled"),
        ({"files": {"max_upload_mb": 0}}, "files.max_upload_mb"),
        ({"files": {"max_upload_mb": 100000}}, "files.max_upload_mb"),
        ({"files": {"max_upload_mb": "big"}}, "files.max_upload_mb"),
        ({"files": {"inline_max_kb": 0}}, "files.inline_max_kb"),
        ({"files": {"inline_max_kb": 4096}}, "files.inline_max_kb"),
        ({"files": {"ticket_ttl_s": 5}}, "files.ticket_ttl_s"),
        ({"files": {"ticket_ttl_s": 7200}}, "files.ticket_ttl_s"),
        ({"files": {"ttl": 3}}, "files.ttl"),
    ]
    for change, key in cases:
        gw = gateway_factory(config=change, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and f"configuration error in {key}" in proc.stderr, (key, proc.stderr)
    gateway_factory(config={"files": {"max_upload_mb": 1, "inline_max_kb": 1, "ticket_ttl_s": 10}})   # lowest values start
    gateway_factory(config={"files": {"max_upload_mb": 10240, "inline_max_kb": 2048, "ticket_ttl_s": 3600}})


@pytest.mark.integration
def test_t0903_28_listen_host_config(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    """`listen_host`: one of 127.0.0.1, ::1, 0.0.0.0, and ::; anything else exits 2 naming the key."""
    from mcp_gateway.settings import load_settings

    for bad in ("localhost", "10.0.0.5", "192.168.1.1", "", "0.0.0.0/0", "[::1]", 4, True, ["127.0.0.1"]):
        gw = gateway_factory(config={"listen_host": bad}, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "configuration error in listen_host: must be one of" in proc.stderr, (bad, proc.stderr)
    gw = gateway_factory(config={"host": "0.0.0.0"}, start=False)    # the old top-level keys stay unknown
    proc = subprocess.run([MCP_GATEWAY, "serve"], env=gw.env(), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2 and "configuration error in host: unknown key; use listen_host" in proc.stderr
    default = load_settings(gateway_factory(start=False).config_path)
    assert default.listen_host == "127.0.0.1" and default.loopback and not default.warnings
    for good, loopback in (("127.0.0.1", True), ("::1", True), ("0.0.0.0", False), ("::", False)):
        settings = load_settings(gateway_factory(config={"listen_host": good}, start=False).config_path)
        assert settings.listen_host == good and settings.loopback is loopback
        assert bool([w for w in settings.warnings if "not loopback" in w]) is (not loopback)
        assert settings.mcp_url == f"http://{'localhost' if good == '::1' else '127.0.0.1'}:{settings.port}/mcp"


def other_address() -> str | None:
    """An address of this container that is not loopback, or None."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))   # a route lookup; no packet is sent
            address = str(sock.getsockname()[0])
    except OSError:
        return None
    return None if address.startswith("127.") or address == "0.0.0.0" else address


@pytest.mark.integration
def test_t0903_29_listen_host_non_loopback(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    """A non-loopback `listen_host` binds all interfaces and warns; the Host and Origin checks stay as they are."""
    warning = "listen_host 0.0.0.0 is not loopback"
    loop = gateway_factory()
    assert warning not in loop.logs() and f"listening on http://127.0.0.1:{loop.port}/mcp" in loop.logs()
    gw = gateway_factory(config={"listen_host": "0.0.0.0"})
    assert gw.logs().count(warning) == 1 and "TLS-terminating proxy" in gw.logs()
    assert f"listening on http://0.0.0.0:{gw.port}/mcp" in gw.logs()
    check = subprocess.run([MCP_GATEWAY, "check"], env=gw.env(), capture_output=True, text=True, timeout=120)
    assert check.returncode == 0 and warning in check.stderr, check.stdout + check.stderr
    addresses = ["127.0.0.1"] + ([other_address()] if other_address() else [])
    for address in addresses:
        base = f"http://{address}:{gw.port}"
        # the request arrives on the published port with the Host of the host or of the public name: both pass
        for host in (f"127.0.0.1:{gw.port}", f"localhost:{gw.port}", PUBLIC):
            ok = httpx.get(f"{base}/healthz", headers={"Host": host}, trust_env=False, timeout=5)
            assert ok.status_code == 200, (address, host, ok.status_code)
        for host in (f"127.0.0.1:{gw.port + 1}", "evil.example", address):
            for path in ("/healthz", "/mcp"):
                bad = httpx.request("POST" if path == "/mcp" else "GET", f"{base}{path}", headers={"Host": host},
                                    trust_env=False, timeout=5)
                assert bad.status_code == 421, (address, host, path, bad.status_code)
        origin = httpx.post(f"{base}/mcp", headers={"Host": f"127.0.0.1:{gw.port}", "Origin": "https://evil.example"},
                            trust_env=False, timeout=5)
        assert origin.status_code == 403
        nokey = httpx.post(f"{base}/mcp", headers={"Host": f"127.0.0.1:{gw.port}"}, trust_env=False, timeout=5)
        assert nokey.status_code == 401
    if other_address():   # the default listener does not answer on the container's other address
        with pytest.raises(httpx.HTTPError):
            httpx.get(f"http://{other_address()}:{loop.port}/healthz", trust_env=False, timeout=3)


@pytest.mark.integration
def test_t0903_30_service_refused_in_container(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    """`GW_IN_CONTAINER=1` (set by the Docker image): `gw-admin service install|uninstall` exit 2 with a hint."""
    gw = gateway_factory(start=False)
    for sub in ("install", "uninstall"):
        proc = subprocess.run([GW_ADMIN, "service", sub], env=gw.env(GW_IN_CONTAINER="1"), capture_output=True,
                              text=True, timeout=60)
        assert proc.returncode == 2 and "docker compose" in proc.stderr and "native install" in proc.stderr, proc.stderr
    native = subprocess.run([GW_ADMIN, "service", "uninstall"], env=gw.env(HOME=str(gw.root / "home")),
                            capture_output=True, text=True, timeout=60)
    assert native.returncode == 0 and "nothing to remove" in native.stdout, native.stdout + native.stderr


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_t0903_31_setup_keeps_listen_host(tmp_path: Path) -> None:
    """The image seeds `listen_host`, `allowed_roots`, and four disabled runtimes; `setup` with no `--root` keeps
    the first two and enables the runtimes that pass."""
    bin_dir = stand_ins(tmp_path / "bin")
    env = setup_env(tmp_path, bin_dir)
    root = roots(tmp_path.name)[0]
    config = Path(env["GW_CONFIG"])
    config.parent.mkdir(parents=True)
    seed = f'port = 8766\nlisten_host = "0.0.0.0"\nallowed_roots = ["{root}"]\n'
    for name, cli in STAND_INS.items():
        seed += f'\n[runtimes.{name}]\nenabled = false\ncli = "{bin_dir / cli}"\napprovals = "auto"\n'
    config.write_text(seed)
    check = subprocess.run([MCP_GATEWAY, "check"], env=env, capture_output=True, text=True, timeout=120)
    assert "skip runtime claude: disabled in configuration" in check.stdout and "not loopback" in check.stderr
    proc = gw_admin(env, "setup")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = tomllib.loads(config.read_text())
    assert data["listen_host"] == "0.0.0.0" and data["allowed_roots"] == [str(root)] and data["port"] == 8766
    assert all(data["runtimes"][n]["enabled"] is True for n in STAND_INS)


# ---- MCP service layout v3 (T0903-32 to T0903-35, ADR 0027) ---------------------------------------------

LAYOUT_VARS = ("GW_CONFIG", "GW_DATA_DIR", "GW_SECRETS_DIR", "GW_STATE_DIR", "GW_CACHE_DIR", "GW_LOG_DIR", "GW_RUN_DIR",
               "GW_PLATFORM", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
               "CREDENTIALS_DIRECTORY", "TMPDIR")


def layout(monkeypatch: pytest.MonkeyPatch, home: Path, **env: str) -> dict[str, str | None]:
    """The folder of each data category as the settings resolve it, for `home` and the given variables."""
    from mcp_gateway import settings as s

    for name in LAYOUT_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    run_dir = s.run_dir()
    return {"config": str(s.config_path()), "secrets": str(s.secrets_dir()), "data": str(s.default_data_dir()),
            "state": str(s.state_dir()), "cache": str(s.cache_dir()), "logs": str(s.log_dir()),
            "run": str(run_dir) if run_dir else None, "runtime": str(s.runtime_dir()),
            "teams": str(s.teams_dir(s.default_data_dir()))}


@pytest.mark.unit
def test_t0903_32_folder_layout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The eight categories on Linux (XDG defaults and variables), macOS (~/Library), and in the container."""
    h = tmp_path / "home"
    n = "mcp-agent-gateway"
    assert layout(monkeypatch, h, GW_PLATFORM="linux") == {
        "config": f"{h}/.config/{n}/config.toml", "secrets": f"{h}/.config/{n}/secrets",
        "data": f"{h}/.local/share/{n}", "state": f"{h}/.local/state/{n}", "cache": f"{h}/.cache/{n}",
        "logs": f"{h}/.local/state/log/{n}", "run": None, "runtime": f"{h}/.{n}", "teams": f"{h}/.local/share/{n}/teams"}
    x = tmp_path / "xdg"
    linux = layout(monkeypatch, h, GW_PLATFORM="linux", XDG_CONFIG_HOME=f"{x}/c", XDG_DATA_HOME=f"{x}/d",
                   XDG_STATE_HOME=f"{x}/s", XDG_CACHE_HOME=f"{x}/k", XDG_RUNTIME_DIR="/run/user/1000")
    assert linux == {"config": f"{x}/c/{n}/config.toml", "secrets": f"{x}/c/{n}/secrets", "data": f"{x}/d/{n}",
                     "state": f"{x}/s/{n}", "cache": f"{x}/k/{n}", "logs": f"{x}/s/log/{n}", "run": f"/run/user/1000/{n}",
                     "runtime": f"{h}/.{n}", "teams": f"{x}/d/{n}/teams"}
    assert layout(monkeypatch, h, GW_PLATFORM="linux", XDG_CONFIG_HOME="relative")["config"] == f"{h}/.config/{n}/config.toml"
    support = f"{h}/Library/Application Support/{n}"
    assert layout(monkeypatch, h, GW_PLATFORM="darwin", TMPDIR="/var/folders/x/T", XDG_CONFIG_HOME=f"{x}/c") == {
        "config": f"{support}/config/config.toml", "secrets": f"{support}/secrets", "data": f"{support}/data",
        "state": f"{support}/state", "cache": f"{h}/Library/Caches/{n}", "logs": f"{h}/Library/Logs/{n}",
        "run": f"/var/folders/x/T/{n}", "runtime": f"{h}/.{n}", "teams": f"{support}/data/teams"}
    container = layout(monkeypatch, h, GW_CONFIG="/config/config.toml", GW_SECRETS_DIR="/run/secrets", GW_STATE_DIR="/state",
                       GW_CACHE_DIR="/cache", GW_RUN_DIR="/tmp/mcp-agent-gateway", GW_LOG_DIR="/logs")
    assert {k: container[k] for k in ("config", "secrets", "state", "cache", "run", "logs")} == {
        "config": "/config/config.toml", "secrets": "/run/secrets", "state": "/state", "cache": "/cache",
        "run": "/tmp/mcp-agent-gateway", "logs": "/logs"}
    # the image sets these variables, and compose.yaml repeats them, so the container runs the same code path
    dockerfile = (ROOT / "deployment" / "docker" / "Dockerfile").read_text()
    for name, value in (("GW_CONFIG", "/config/config.toml"), ("GW_DATA_DIR", "/data"), ("GW_SECRETS_DIR", "/run/secrets"),
                        ("GW_STATE_DIR", "/state"), ("GW_CACHE_DIR", "/cache")):
        assert f"{name}={value}" in dockerfile, name
    compose = (ROOT / "compose.yaml").read_text()
    assert re.search(r"(?m)^    logging:\n      driver: local$", compose), "the local logging driver"
    assert "driver: json-file" not in compose
    assert not [m for m in re.findall(r"(?m)^      - (\S+)$", compose) if m.endswith(":/cache")], "the cache has no volume"


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_t0903_33_secret_files(gateway_factory, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Secrets are files: `GW_<NAME>_FILE`, then `$CREDENTIALS_DIRECTORY`, then the secrets folder; 0600 or
    stricter; `check` names them without values; `service install` passes them with `LoadCredential=`."""
    from mcp_gateway import settings as s

    for name in LAYOUT_VARS:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    folder = home / ".config" / "mcp-agent-gateway" / "secrets"
    folder.mkdir(parents=True, mode=0o700)
    value = f"sv-{secrets.token_hex(8)}"
    (folder / "example-key").write_text(value + "\n")
    (folder / "example-key").chmod(0o600)
    assert s.read_secret("example-key") == value and s.secret_path("example-key") == (folder / "example-key", "folder")
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "example-key").write_text("from-systemd")
    (creds / "example-key").chmod(0o644)               # systemd's own copies are exempt from the mode check
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    assert s.read_secret("example-key") == "from-systemd"
    pointed = tmp_path / "pointed"
    pointed.write_text("from-variable")
    pointed.chmod(0o400)
    monkeypatch.setenv("GW_EXAMPLE_KEY_FILE", str(pointed))
    assert s.read_secret("example-key") == "from-variable" and s.read_secret("absent-key") is None
    pointed.chmod(0o644)
    with pytest.raises(s.ConfigError, match="0644"):
        s.read_secret("example-key")
    with pytest.raises(s.ConfigError):
        s.read_secret("../config.toml")
    monkeypatch.delenv("GW_EXAMPLE_KEY_FILE")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    # `mcp-gateway check`: one secrets line with names and sources, never a value; a loose mode fails the check
    gw = gateway_factory(start=False)
    env = gw.env(HOME=str(home))
    proc = subprocess.run([MCP_GATEWAY, "check"], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"ok secrets {folder}: example-key (folder)" in proc.stdout.splitlines() and value not in proc.stdout + proc.stderr
    docker = subprocess.run([MCP_GATEWAY, "check"], env={**env, "GW_SECRETS_DIR": str(creds)}, capture_output=True,
                            text=True, timeout=120)
    assert docker.returncode == 1 and "fail secrets" in docker.stdout and "0644" in docker.stdout, docker.stdout
    # `gw-admin service install` (Linux branch): one LoadCredential= line per secret file, never the value
    log = launch_stand_ins(tmp_path / "bin")
    gw.config["allowed_roots"] = [str(WORK)]
    gw.write_config()
    gw.start()
    code, out, errtext = gw.admin("service", "install", env={"HOME": str(home), "GW_SERVICE_PLATFORM": "linux",
                                                              "GW_INSTALL_DIR": str(APP_DIR),
                                                              "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"})
    assert code == 0, out + errtext
    unit = (home / ".config" / "systemd" / "user" / "mcp-agent-gateway.service").read_text()
    assert f"LoadCredential=example-key:{folder.resolve() / 'example-key'}" in unit.splitlines() and value not in unit
    assert ["systemctl", "--user", "daemon-reload"] in calls(log)


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_t0903_34_team_folders_are_data(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    """Without `[workspaces].root` team folders live in `<data folder>/teams`; a gateway without allowed roots runs
    sessions there, the file channel reaches them, and owner-chosen roots stay out of every gateway folder."""
    from mcp_gateway.settings import load_settings

    gw = gateway_factory(config={"allowed_roots": [], "workspaces": {"root": None}})
    teams = gw.data_dir / "teams"
    assert load_settings(gw.config_path).workspace_root == os.path.realpath(teams)
    with gw.client(gw.key(tools="simple")) as client:
        receipt = run(client, None, "echo in-data", name="t34")
        assert receipt["cwd"] == os.path.realpath(teams / "1.1"), receipt
        assert client.wait_job(receipt["job"])["state"] == "done"
        up = client.call("upload", {"team": "1.1", "path": "note.txt", "content": "aGk="})
        assert up["path"] == "note.txt" and up["size"] == 2, up
        assert (teams / "1.1" / "note.txt").read_text() == "hi"
        refused = err(run(client, gw.data_dir, "echo x", name="t34-data"))
        assert refused["code"] == "cwd_not_allowed", refused
    assert os.stat(teams).st_mode & 0o777 == 0o700
    # owner-chosen roots: a [workspaces].root inside the data folder, and allowed roots on the secrets, cache, and
    # logs folders, are refused; empty allowed_roots with team folders off is refused
    probe = gateway_factory(start=False)
    home = probe.root / "home"
    for change, key in (({"workspaces": {"root": str(probe.data_dir / "teams")}}, "workspaces.root"),
                        ({"allowed_roots": [str(home / ".config" / "mcp-agent-gateway" / "secrets")]}, "allowed_roots"),
                        ({"allowed_roots": [str(home / ".cache" / "mcp-agent-gateway")]}, "allowed_roots"),
                        ({"allowed_roots": [str(home / ".local" / "state" / "log" / "mcp-agent-gateway")]}, "allowed_roots"),
                        ({"allowed_roots": [], "workspaces": {"enabled": False}}, "allowed_roots")):
        for root in change.get("allowed_roots", []):
            Path(root).mkdir(parents=True, exist_ok=True)
        bad = gateway_factory(config=change, start=False)
        proc = subprocess.run([MCP_GATEWAY, "serve"], env=bad.env(HOME=str(home)), capture_output=True, text=True,
                              timeout=60)
        assert proc.returncode == 2 and f"configuration error in {key}" in proc.stderr, (key, proc.stderr)


@pytest.mark.integration
def test_t0903_35_state_folder(gateway: Gateway, tmp_path: Path) -> None:
    """`service install` makes the state folder before systemd starts the unit, and replaces only systemd's link."""
    log = launch_stand_ins(tmp_path / "bin")
    home = gateway.root / "home"
    config, state = (home / folder / "mcp-agent-gateway" for folder in (".config", ".local/state"))
    # this systemctl also records what the state path is when the unit starts
    (tmp_path / "bin" / "systemctl").write_text(
        f"#!{os.path.realpath(sys.executable)}\nimport json, os, sys\n"
        f"mode = oct(os.lstat({str(state)!r}).st_mode) if os.path.lexists({str(state)!r}) else None\n"
        f"open({str(log)!r}, 'a').write(json.dumps([*sys.argv[1:], mode]) + '\\n')\n")
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "GW_INSTALL_DIR": str(APP_DIR),
           "XDG_STATE_HOME": "", "XDG_CONFIG_HOME": ""}

    def install(platform: str = "linux") -> tuple[int, str, str]:
        log.unlink(missing_ok=True)
        return gateway.admin("service", "install", env={**env, "GW_SERVICE_PLATFORM": platform})

    started = ["--user", "enable", "--now", "mcp-agent-gateway", "0o40700"]
    (config / "secrets").mkdir(parents=True, mode=0o700)
    (config / "config.toml").write_text("kept")
    code, out, errtext = install("darwin")
    assert code == 0 and not os.path.lexists(state), out + errtext
    code, out, errtext = install()
    assert code == 0 and calls(log)[-1] == started, (out + errtext, calls(log))
    (state / "note").write_text("kept")
    code, out, errtext = install()
    assert code == 0 and (state / "note").read_text() == "kept" and "removed the link" not in out, out + errtext
    shutil.rmtree(state)
    state.symlink_to("../../.config/mcp-agent-gateway")       # the link systemd 254 and later make
    code, out, errtext = install()
    assert code == 0 and calls(log)[-1] == started and f"removed the link {state}" in out, (out + errtext, calls(log))
    assert list(state.iterdir()) == [] and (config / "config.toml").read_text() == "kept" and (config / "secrets").is_dir()
    state.rmdir()
    other = tmp_path / "other"
    other.mkdir()
    state.symlink_to(other)
    code, out, errtext = install()
    assert code == 0 and state.is_symlink() and state.resolve() == other.resolve(), out + errtext
    state.unlink()
    # one entry for both paths: ~/.local/state is a link to ~/.config, and the configuration folder is a link too
    real = tmp_path / "real"
    config.rename(real)
    config.symlink_to(real)
    state.parent.rmdir()
    state.parent.symlink_to(home / ".config")
    code, out, errtext = install()
    assert code == 0 and config.is_symlink() and (config / "config.toml").read_text() == "kept", out + errtext
    state.parent.unlink()
    state.parent.mkdir()
    state.write_text("a file")
    code, out, errtext = install()
    assert code == 1 and "cannot make the state folder" in errtext and calls(log) == [], out + errtext
    assert state.read_text() == "a file"


@pytest.mark.integration
def test_t0903_36_launchd_reload(gateway: Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`service install` and `service uninstall` wait until launchd has dropped the old service."""
    log = launch_stand_ins(tmp_path / "bin")
    polls = tmp_path / "polls"      # how many more times `print` finds the service that bootout is stopping
    (tmp_path / "bin" / "launchctl").write_text(
        f"#!{os.path.realpath(sys.executable)}\nimport json, pathlib, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"polls = pathlib.Path({str(polls)!r})\n"
        "if polls.read_text() == 'no session':\n"
        "    sys.exit(112)\n"
        "left = int(polls.read_text())\n"
        "if sys.argv[1] == 'print':\n"
        "    polls.write_text(str(max(0, left - 1)))\n"
        "    sys.exit(0 if left else 113)\n"
        "if sys.argv[1] == 'bootstrap' and left:\n"
        "    sys.exit(5)\n")
    home = gateway.root / "home"
    plist = home / "Library" / "LaunchAgents" / "local.mcp-agent-gateway.plist"
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "GW_INSTALL_DIR": str(APP_DIR),
           "GW_SERVICE_PLATFORM": "darwin"}
    polls.write_text("0")
    code, out, errtext = gateway.admin("service", "install", env=env)
    assert code == 0 and [c[0] for c in calls(log)] == ["bootout", "print", "bootstrap"], (out + errtext, calls(log))
    for command, last in (("install", ["bootstrap"]), ("uninstall", [])):
        log.unlink()
        polls.write_text("3")
        code, out, errtext = gateway.admin("service", command, env=env)
        assert code == 0, out + errtext
        assert [c[0] for c in calls(log)] == ["bootout", "print", "print", "print", "print", *last]
    assert not plist.exists()
    polls.write_text("no session")
    code, out, errtext = gateway.admin("service", "uninstall", env=env)
    assert code == 0, out + errtext
    # the old service never stops, or `print` fails for another reason: the file stays and nothing is loaded over it
    plist.write_text("old")
    for name, value in {**env, "HOME": str(home)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(service, "UNLOAD_WAIT_S", 1.0)
    for left in ("1000", "broken"):
        for command in ("install", "uninstall"):
            log.unlink()
            polls.write_text(left)
            stdout, stderr = io.StringIO(), io.StringIO()
            code = (service.install(argparse.Namespace(), None, stdout, stderr)  # type: ignore[arg-type]
                    if command == "install" else service.uninstall(stdout, stderr))
            assert code == 1 and "did not stop" in stderr.getvalue(), (left, command, stdout.getvalue())
            assert ("`launchctl print` exited with status 1" in stderr.getvalue()) == (left == "broken")
            probe = ["print", f"gui/{os.getuid()}/local.mcp-agent-gateway"]
            assert calls(log)[0][0] == "bootout" and calls(log)[1:] == [probe] * (len(calls(log)) - 1)
            assert plist.read_text() == "old" and len(calls(log)) > 2      # polled more than once
