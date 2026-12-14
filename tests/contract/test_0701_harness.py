"""Contract tests for position 0701 (unit and integration test harness): tests/cases/0701/README.md.

These cases run pytest in a subprocess from inside the `tests` container. The host-side parts of T0701-01,
T0701-06, and T0701-08 (`docker compose run`, `docker compose up`, inspecting the host) are run by the
operator with the rerun commands in `test-report.md`; the in-container parts run here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest
from conftest import APP_DIR, ROOT, Gateway
from gw_testkit.mcp import REVISIONS

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker

MARKERS = ("unit", "integration", "live", "vps")
SAMPLES = ROOT / "tests" / "harness_samples"


def pytest_run(*args: str, env: dict[str, str] | None = None, timeout: float = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args], cwd=ROOT,
                          capture_output=True, text=True, timeout=timeout, env={**os.environ, **(env or {})})


def collect(marker: str | None = None) -> set[str]:
    args = ["--collect-only", "-q", "tests"] + (["-m", marker] if marker else [])
    proc = pytest_run(*args)
    assert proc.returncode in (0, 5), proc.stdout + proc.stderr
    return {line for line in proc.stdout.splitlines() if "::" in line}


def out_dir(tmp_path: Path) -> Path:
    out = Path(os.environ.get("GW_TEST_OUT", str(tmp_path)))
    return out if os.access(out, os.W_OK) else tmp_path


def test_t0701_01_collect() -> None:
    proc = pytest_run("--collect-only", "-q", "-m", "unit or integration", "tests")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "tests collected" in proc.stdout or "selected" in proc.stdout


def test_t0701_02_case_ids() -> None:
    proc = subprocess.run([sys.executable, str(ROOT / "tests" / "check_case_ids.py")], cwd=ROOT,
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_t0701_03_markers() -> None:
    every = collect()
    per_marker = {m: collect(m) for m in MARKERS}
    assert every and set().union(*per_marker.values()) == every
    for test in every:
        owners = [m for m, tests in per_marker.items() if test in tests]
        assert len(owners) == 1, f"{test} has markers {owners}"


def test_t0701_04_failing_sample(tmp_path: Path) -> None:
    junit = out_dir(tmp_path) / "harness-sample-junit.xml"
    proc = pytest_run(str(SAMPLES / "sample_failing.py"), f"--junitxml={junit}", "-q")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    failures = ET.parse(junit).getroot().findall(".//testcase/failure")
    assert len(failures) == 1 and "on purpose" in (failures[0].get("message") or "")
    hang = pytest_run(str(SAMPLES / "sample_hanging.py"), "--timeout", "3", "-q", timeout=60)
    assert hang.returncode == 1 and "Timeout" in hang.stdout


def test_t0701_05_revision_sample(tmp_path: Path) -> None:
    record = tmp_path / "revisions.txt"
    proc = pytest_run(str(SAMPLES / "sample_revision.py"), "-q", env={"GW_SAMPLE_OUT": str(record)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = sorted(record.read_text().split("\n")[:-1])
    assert [line.split()[0] for line in lines] == sorted(REVISIONS)
    for line in lines:
        url = line.split()[1]
        assert url.startswith("http://127.0.0.1:") and url.endswith("/mcp")


def listening(port: int) -> set[str]:
    """Local addresses with a LISTEN socket on `port`, from /proc/net/tcp and tcp6 of this network namespace."""
    found: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            address, hex_port = fields[1].rsplit(":", 1)
            if fields[3] == "0A" and int(hex_port, 16) == port:
                found.add(address)
    return found


def test_t0701_06_gateway_listens_on_loopback(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    shared = os.environ.get("GW_SHARED_GATEWAY")
    if shared:
        base, port = shared.rstrip("/"), int(shared.rsplit(":", 1)[1])
    else:
        gw: Gateway = gateway_factory()
        base, port = gw.base, gw.port
    assert httpx.get(f"{base}/healthz", timeout=5, trust_env=False).json() == {"status": "ok"}
    assert listening(port) == {"0100007F"}


def test_t0701_07_live_and_vps_skipped(tmp_path: Path) -> None:
    junit = tmp_path / "skipped.xml"
    env = {k: v for k, v in os.environ.items() if k not in ("LIVE_RUNTIME", "VPS_URL")}
    proc = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-m", "live or vps", "-q",
                           f"--junitxml={junit}", "tests"], cwd=ROOT, capture_output=True, text=True, timeout=300,
                          env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cases = ET.parse(junit).getroot().findall(".//testcase")
    assert cases
    for case in cases:
        skipped = case.find("skipped")
        assert skipped is not None and "not-tested-for-real" in (skipped.get("message") or ""), case.get("name")


def test_t0701_08_no_output_in_project() -> None:
    venv = Path(sys.prefix).resolve()
    assert ROOT.resolve() not in venv.parents, f"virtual environment {venv} is inside the project"
    for folder in (ROOT, APP_DIR):
        for name in (".venv", "out", "data", ".pytest_cache", "secrets"):
            assert not (folder / name).exists(), f"{name} exists in {folder}"
