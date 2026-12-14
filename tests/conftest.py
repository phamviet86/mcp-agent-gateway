"""Fixtures of contract 0701 for the mcp-agent-gateway contract tests.

Every integration test starts its own `mcp-gateway serve` subprocess on 127.0.0.1 with a fresh
configuration, data directory, clock offset file, and free port, and talks to it over real HTTP. Test keys
are created at run time with `gw-admin key create`; nothing secret is stored in the repository.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from gw_store import Store
from gw_testkit.mcp import REVISIONS, McpClient

ROOT = Path(__file__).resolve().parent.parent  # project root: pytest.ini, app/, tests/
APP_DIR = ROOT / "app"  # the uv project: pyproject.toml, uv.lock, src/, packages/, service/
CASES_DIR = ROOT / "tests" / "cases"  # copies of the stack's contract-test tables, read by check_case_ids.py
BIN = Path(sys.executable).parent
FAKE_AGENT = str(BIN / "fake-agent")
MCP_GATEWAY = str(BIN / "mcp-gateway")
GW_ADMIN = str(BIN / "gw-admin")
WORK = Path(os.environ.get("GW_WORK_ROOT", "/work"))
PUBLIC = "gw.example.test"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(value)


def render_config(config: dict[str, Any]) -> str:
    lines: list[str] = []
    tables: list[tuple[str, dict[str, Any]]] = []
    for key, value in config.items():
        if isinstance(value, dict):
            tables.append((key, value))
        else:
            lines.append(f"{key} = {toml_value(value)}")
    for name, table in tables:
        if name == "runtimes":
            for runtime, entry in table.items():
                lines.append(f"\n[runtimes.{runtime}]")
                lines += [f"{k} = {toml_value(v)}" for k, v in entry.items()]
        else:
            lines.append(f"\n[{name}]")
            lines += [f"{k} = {toml_value(v)}" for k, v in table.items()]
    return "\n".join(lines) + "\n"


def default_config(port: int, data_dir: Path) -> dict[str, Any]:
    return {
        "port": port, "public_hostname": PUBLIC, "allowed_origins": ["https://client.example.test"],
        "allowed_roots": [str(WORK)], "data_dir": str(data_dir), "keepalive_s": 15,
        "limits": {"calls_per_min": 100000, "assign_per_min": 100000},
        "runtimes": {"fake": {"cli": FAKE_AGENT}, "fake-bare": {"cli": FAKE_AGENT, "approvals": "cli"}},  # fake: default "auto"
    }


def merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if value is None:
            out.pop(key, None)
        elif isinstance(value, dict) and isinstance(out.get(key), dict) and key != "runtimes":
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


class Gateway:
    """One `mcp-gateway serve` subprocess and its files."""

    def __init__(self, root: Path, config: dict[str, Any] | None = None, env: dict[str, str] | None = None) -> None:
        self.root = root
        self.port = free_port()
        self.data_dir = root / "data"
        self.config_dir = root / "config"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.config_dir / "config.toml"
        self.clock_file = root / "clock"
        self.clock_file.write_text("0")
        self.log_path = root / "gateway.log"
        self.config = merge(default_config(self.port, self.data_dir), config or {})
        self.extra_env = dict(env or {})
        self.proc: subprocess.Popen[bytes] | None = None
        self.write_config()

    # ---- files and environment ----------------------------------------------------------------

    def write_config(self) -> None:
        self.config_path.write_text(render_config(self.config))

    def env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GW_FAKE") and k not in ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION")}
        env.update({"GW_CONFIG": str(self.config_path), "GW_TEST_CLOCK_FILE": str(self.clock_file),
                    "HOME": str(self.root / "home"), "NO_PROXY": "*", "no_proxy": "*"})
        (self.root / "home").mkdir(exist_ok=True)
        env.update(self.extra_env)
        env.update(extra)
        return env

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.base}/mcp"

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.port}"

    # ---- process ------------------------------------------------------------------------------

    def start(self, wait: bool = True) -> Gateway:
        self.log = self.log_path.open("ab")
        self.proc = subprocess.Popen([MCP_GATEWAY, "serve"], env=self.env(), stdout=self.log, stderr=self.log)
        if wait:
            self.wait_healthy()
        return self

    def wait_healthy(self, timeout: float = 20) -> None:
        end = time.time() + timeout
        while time.time() < end:
            assert self.proc is not None
            if self.proc.poll() is not None:
                raise AssertionError(f"gateway exited {self.proc.returncode}: {self.logs()[-3000:]}")
            try:
                if httpx.get(f"{self.base}/healthz", timeout=1, trust_env=False).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise AssertionError("gateway did not become healthy: " + self.logs()[-3000:])

    def stop(self, sig: int = signal.SIGTERM, timeout: float = 40) -> int | None:
        if self.proc is None:
            return None
        if self.proc.poll() is None:
            self.proc.send_signal(sig)
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        code = self.proc.returncode
        self.proc = None
        self.log.close()
        return code

    def restart(self, sig: int = signal.SIGKILL) -> None:
        self.stop(sig)
        self.start()

    def logs(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    # ---- helpers ------------------------------------------------------------------------------

    def admin(self, *args: str, timeout: float = 60, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        proc = subprocess.run([GW_ADMIN, *args], env=self.env(**(env or {})), capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr

    def key(self, scopes: str = "read run", principal: str = "owner", name: str | None = None) -> str:
        name = name or f"k-{secrets.token_hex(4)}"
        code, out, err = self.admin("key", "create", "--name", name, "--scopes", scopes.replace(" ", ","),
                                    "--principal", principal)
        assert code == 0, err
        return out.strip()

    def client(self, key: str | None, revision: str = REVISIONS[0], **kw: Any) -> McpClient:
        return McpClient(self.url, key, revision, **kw)

    def advance(self, seconds: float) -> None:
        current = float(self.clock_file.read_text() or 0)
        self.clock_file.write_text(str(current + seconds))

    def store(self) -> Store:
        return Store(self.data_dir, migrate=False, check=False)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        store = self.store()
        try:
            return store._q(sql, params)  # noqa: SLF001 - test inspection
        finally:
            store.close()


@pytest.fixture
def gateway_factory(tmp_path: Path) -> Iterator[Callable[..., Gateway]]:
    made: list[Gateway] = []

    def make(config: dict[str, Any] | None = None, env: dict[str, str] | None = None, start: bool = True) -> Gateway:
        gw = Gateway(tmp_path / f"gw{len(made)}", config, env)
        made.append(gw)
        if start:
            gw.start()
        return gw

    yield make
    for gw in made:
        with contextlib.suppress(Exception):
            gw.stop(signal.SIGKILL)


@pytest.fixture
def gateway(gateway_factory: Callable[..., Gateway]) -> Gateway:
    return gateway_factory()


@pytest.fixture
def gateway_config(gateway: Gateway) -> Path:
    return gateway.config_path


@pytest.fixture
def admin(gateway: Gateway) -> Callable[..., tuple[int, str, str]]:
    return gateway.admin


@pytest.fixture
def key(gateway: Gateway) -> Callable[..., str]:
    return gateway.key


@pytest.fixture(params=REVISIONS)
def revision(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def mcp_client(gateway: Gateway, revision: str) -> Iterator[McpClient]:
    with gateway.client(gateway.key(), revision) as client:
        yield client


@pytest.fixture
def http(gateway: Gateway) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=gateway.base, timeout=30, trust_env=False) as client:
        yield client


@pytest.fixture
def workdir() -> Iterator[Path]:
    path = WORK / f"w-{secrets.token_hex(6)}"
    path.mkdir(parents=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def clock(gateway: Gateway) -> Callable[[float], None]:
    return gateway.advance


def wait_for(predicate: Callable[[], Any], timeout: float = 30, interval: float = 0.2) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def assign(client: McpClient, cwd: Path, text: str, name: str | None = None, **extra: Any) -> dict[str, Any]:
    args = {"name": name or f"s-{secrets.token_hex(3)}", "cwd": str(cwd), "text": text, **extra}
    return client.call("assign", args)


def wait_running(client: McpClient, job: str, timeout: float = 20) -> dict[str, Any]:
    return wait_for(lambda: (r := client.call("result", {"job": job})).get("state") == "running"
                    and r.get("started_at") and r, timeout)


def group_alive(pgid: int | None) -> bool:
    if not pgid:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().split()[2] != "Z"
    except OSError:
        return False


LEVEL_MARKERS = ("unit", "integration", "live", "vps")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Give each test its module's DEFAULT_MARKER unless it has a level marker of its own, so every test has
    exactly one of unit, integration, live, vps (contract 0701); then skip `live` without LIVE_RUNTIME and
    `vps` without VPS_URL, with reason not-tested-for-real. Runs before `-m` deselection."""
    for item in items:
        default = getattr(getattr(item, "module", None), "DEFAULT_MARKER", None)
        if default and not any(item.get_closest_marker(m) for m in LEVEL_MARKERS):
            item.add_marker(getattr(pytest.mark, default))
        if item.get_closest_marker("live") and not os.environ.get("LIVE_RUNTIME"):
            item.add_marker(pytest.mark.skip(reason="not-tested-for-real"))
        if item.get_closest_marker("vps") and not os.environ.get("VPS_URL"):
            item.add_marker(pytest.mark.skip(reason="not-tested-for-real"))
