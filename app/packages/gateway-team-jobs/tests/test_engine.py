"""Unit tests of gw_jobs (contract 0203): the engine in-process with the store and the fake runtimes.

The fake runtime launches the real `fake-agent` program from gw-testkit, so these tests run in the blueprint's
test image, where that program is installed.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from gw_jobs import (
    Caller,
    EngineError,
    JobEngine,
    SubmitRequest,
    TeamJobEngine,
    summary,
    worker_instructions,
)
from gw_store import Store
from gw_testkit.fake_agent import VERSION as FAKE_VERSION
from gw_testkit.fake_runtime import FakeBareRuntime, FakeRuntime
from gw_tooling.runtime_api import RuntimeConfig

pytestmark = pytest.mark.unit
LIMITS = {"peer_jobs_per_hour": 12, "concurrent_per_team": 8, "job_timeout_s": 3600, "chain_budget_s": 7200,
          "max_running": 4}


@dataclass(frozen=True)
class Runtime:
    enabled: bool = True
    cli: str = ""
    missing: bool = False
    approvals: str = "auto"
    connectors: bool = False


@dataclass
class Settings:
    allowed_roots: tuple[str, ...]
    data_dir: Path
    config_dir: Path
    runtimes: dict[str, Runtime]
    limits: dict[str, int] = field(default_factory=lambda: dict(LIMITS))
    peers_enabled: bool = False
    mcp_url: str = "http://127.0.0.1:8766/mcp"
    results: dict[str, int] = field(default_factory=lambda: {"ttl_s": 604800, "audit_retention_days": 90})
    warnings: tuple[str, ...] = ()
    daily_check: bool = False

    def limit(self, name: str) -> int:
        return self.limits[name]


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.records: list[Mapping[str, Any]] = []
        self.fail = fail

    async def on_final(self, record: Mapping[str, Any]) -> None:
        self.records.append(record)
        if self.fail:
            raise RuntimeError("listener failed on purpose")


@pytest.fixture
def cli() -> str:
    found = shutil.which("fake-agent")
    if found is None:
        pytest.skip("fake-agent is not installed; run in the blueprint test image")
    return found


@pytest.fixture
def roots(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    return work


def make(tmp_path: Path, roots: Path, cli: str, checked: bool = True, **limits: int) -> tuple[TeamJobEngine, Store]:
    """`checked` stores a passing contract check of both fakes, as `gw-admin setup` does on a real host."""
    store = Store(tmp_path / "data")
    if checked:
        for name in ("fake", "fake-bare"):
            store.record_runtime_check(name, passed=True, cli_version=FAKE_VERSION, reason=None, steps=[])
    for key_id, name in (("0000aaaa", "a"), ("0000bbbb", "b")):
        store.create_api_key(key_id=key_id, name=name, principal="owner", scopes="read run", sha256="a" * 64)
    settings = Settings(allowed_roots=(str(roots.resolve()),), data_dir=tmp_path / "data",
                        config_dir=tmp_path / "config",
                        runtimes={"fake": Runtime(cli=cli), "fake-bare": Runtime(cli=cli, approvals="cli")})
    settings.limits.update(limits)
    runtimes = {"fake": FakeRuntime(RuntimeConfig(cli=cli), "fake"),
                "fake-bare": FakeBareRuntime(RuntimeConfig(cli=cli, approvals="cli"), "fake-bare")}
    return TeamJobEngine(settings, store, runtimes, time.time), store


@pytest.fixture
async def engine(tmp_path: Path, roots: Path, cli: str) -> AsyncIterator[TeamJobEngine]:
    eng, store = make(tmp_path, roots, cli)
    await eng.start()
    yield eng
    await eng.close()
    store.close()


def client(key_id: str = "0000aaaa", scope: str = "team") -> Caller:
    return Caller(principal="owner", kind="client", scope=scope, admin=False, key_id=key_id,  # type: ignore[arg-type]
                  job=None, team=None, correlation_id="t")


def folder(roots: Path, name: str) -> str:
    path = roots / name
    path.mkdir(exist_ok=True)
    return str(path)


async def test_engine_satisfies_the_interface(engine: TeamJobEngine) -> None:
    interface: JobEngine = engine
    assert interface.paused is False


async def test_submit_then_wait_done(engine: TeamJobEngine, roots: Path) -> None:
    receipt = await engine.submit(client(), SubmitRequest(text="echo ok", name="s1", cwd=folder(roots, "a"),
                                                          runtime="fake"))
    assert (receipt.label, receipt.team, receipt.team_opened, receipt.state) == ("1.1/1", "1.1", True, "queued")
    out = await engine.wait(client(), jobs=[receipt.job], timeout_s=20)
    assert out["timed_out"] is False and out["finished"][0]["answer"] == "echo: ok"
    assert out["finished"][0]["state"] == "done" and out["running"] == []


async def test_teams_labels_follow_ups_and_status(engine: TeamJobEngine, roots: Path) -> None:
    first = await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a")))
    second = await engine.submit(client(), SubmitRequest(text="echo b", name="s2", cwd=folder(roots, "b")))
    third = await engine.submit(client(), SubmitRequest(text="echo  c\n  more", name="s3", cwd=folder(roots, "c"),
                                                        team="1.1"))
    other = await engine.submit(client("0000bbbb"), SubmitRequest(text="echo d", name="s4",
                                                                  cwd=folder(roots, "d")))
    assert [r.label for r in (first, second, third, other)] == ["1.1/1", "1.2/1", "1.1/2", "2.1/1"]
    assert (third.team_opened, other.team_opened) == (False, True)
    await engine.wait(client(), team="1.1", timeout_s=20)
    follow = await engine.submit(client(), SubmitRequest(text="echo e", session="s1"))
    assert follow.label == "1.1/3" and follow.team_opened is False
    await engine.wait(client(), jobs=[follow.job], timeout_s=20)
    form = await engine.status(client(), team="1.1")
    assert [j["label"] for j in form["jobs"]] == ["1.1/1", "1.1/2", "1.1/3"]
    assert form["jobs"][1]["summary"] == "echo c more" and form["jobs"][1]["updated_at"]
    with pytest.raises(EngineError) as caught:
        await engine.status(client("0000bbbb"), job=first.job)
    assert caught.value.code == "not_found"
    overview = await engine.status(client())
    assert [t["team"] for t in overview["teams"]] == ["1.2", "1.1"]


async def test_follow_up_field_checks(engine: TeamJobEngine, roots: Path) -> None:
    await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a"), runtime="fake"))
    with pytest.raises(EngineError) as caught:
        await engine.submit(client(), SubmitRequest(text="echo b", session="s1", runtime="fake-bare"))
    assert (caught.value.code, caught.value.fields["field"]) == ("invalid_argument", "runtime")
    with pytest.raises(EngineError) as caught:
        await engine.submit(client(), SubmitRequest(text="echo b", name="s1", cwd=folder(roots, "a")))
    assert caught.value.code == "conflict"


async def test_cwd_rules(engine: TeamJobEngine, roots: Path, tmp_path: Path) -> None:
    cases = [("relative", "invalid_argument"), (str(tmp_path), "cwd_not_allowed"),
             (str(roots / "missing"), "cwd_not_allowed")]
    for cwd, code in cases:
        with pytest.raises(EngineError) as caught:
            await engine.submit(client(), SubmitRequest(text="echo a", name="x", cwd=cwd))
        assert caught.value.code == code, cwd
    assert engine.check_cwd(folder(roots, "ok")) == str((roots / "ok").resolve())


async def test_wait_arguments(engine: TeamJobEngine) -> None:
    for kwargs in ({}, {"jobs": ["job_0000000000000001"], "team": "1.1"}, {"team": "1.1", "timeout_s": 111},
                   {"jobs": [f"job_{n:016x}" for n in range(9)]}):
        with pytest.raises(EngineError) as caught:
            await engine.wait(client(), **kwargs)  # type: ignore[arg-type]
        assert caught.value.code == "invalid_argument", kwargs


async def test_catalog_reports_connectors(engine: TeamJobEngine) -> None:
    """`connectors` is `off` when the runtime enforces it, `not enforced` when it cannot, `on` when allowed."""
    runtimes = (await engine.catalog())["runtimes"]
    assert (runtimes["fake"]["connectors"], runtimes["fake-bare"]["connectors"]) == ("off", "not enforced")
    engine.settings.runtimes["fake"] = Runtime(cli=engine.settings.runtimes["fake"].cli, connectors=True)  # type: ignore[attr-defined]
    engine.settings.runtimes["fake-bare"] = Runtime(cli=engine.settings.runtimes["fake-bare"].cli,  # type: ignore[attr-defined]
                                                    approvals="cli", connectors=True)
    runtimes = (await engine.catalog())["runtimes"]
    assert (runtimes["fake"]["connectors"], runtimes["fake-bare"]["connectors"]) == ("on", "on")


async def test_pause_refuses_writes_and_keeps_reads(engine: TeamJobEngine, roots: Path) -> None:
    receipt = await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a")))
    await engine.wait(client(), jobs=[receipt.job], timeout_s=20)
    await engine.pause()
    with pytest.raises(EngineError) as caught:
        await engine.submit(client(), SubmitRequest(text="echo b", session="s1"))
    assert caught.value.code == "paused"
    assert (await engine.status(client(), job=receipt.job))["state"] == "done"
    assert (await engine.catalog())["paused"] is True
    await engine.resume()
    assert engine.paused is False


async def test_stop_drops_queued_and_interrupts_running(engine: TeamJobEngine, roots: Path) -> None:
    running = await engine.submit(client(), SubmitRequest(text="wait", name="s1", cwd=folder(roots, "a")))
    queued = await engine.submit(client(), SubmitRequest(text="echo b", session="s1"))
    for _ in range(100):
        if (await engine.status(client(), job=running.job))["state"] == "running":
            break
        await asyncio.sleep(0.1)
    out = await engine.stop(client(), team="1.1")
    assert out == {"method": "stop", "interrupted": [running.job], "dropped": [queued.job]}
    states = {(await engine.status(client(), job=j))["state"] for j in (running.job, queued.job)}
    assert states == {"interrupted"}


async def test_max_running_queues_the_rest(tmp_path: Path, roots: Path, cli: str) -> None:
    engine, store = make(tmp_path, roots, cli, max_running=2)
    await engine.start()
    try:
        jobs = [(await engine.submit(client(), SubmitRequest(text="wait", name=f"s{n}",
                                                            cwd=folder(roots, f"m{n}")))).job for n in range(5)]
        await asyncio.sleep(3)
        states = [(await engine.status(client(), job=j))["state"] for j in jobs]
        assert sorted(states) == ["queued"] * 3 + ["running"] * 2
    finally:
        await engine.close()
        store.close()


async def test_restart_recovery_calls_listeners_before_start_returns(tmp_path: Path, roots: Path,
                                                                     cli: str) -> None:
    engine, store = make(tmp_path, roots, cli)
    await engine.start()
    receipt = await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a")))
    for task in engine.background:          # a crash: the scheduler never ran the job
        task.cancel()
    store.update_job(receipt.job, state="queued")
    store.close()
    again, store2 = make(tmp_path, roots, cli)
    failing, recorder = Recorder(fail=True), Recorder()
    again.subscribe(failing)
    again.subscribe(recorder)
    await again.start()
    try:
        assert [r["job"] for r in recorder.records] == [receipt.job]
        assert [r["job"] for r in failing.records] == [receipt.job]
        assert recorder.records[0]["error"]["code"] == "gateway_restart"
        follow = await again.submit(client(), SubmitRequest(text="echo b", session="s1"))
        done = await again.wait(client(), jobs=[follow.job], timeout_s=20)
        assert done["finished"][0]["state"] == "done"
        assert len(recorder.records) == 2 and len(failing.records) == 2
    finally:
        await again.close()
        store2.close()


async def test_job_numbers_never_reused(engine: TeamJobEngine, roots: Path) -> None:
    first = await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a")))
    second = await engine.submit(client(), SubmitRequest(text="echo b", name="s2", cwd=folder(roots, "b"),
                                                         team="1.1"))
    await engine.wait(client(), team="1.1", timeout_s=20)
    await engine.delete(client(scope="principal"), "s2")
    third = await engine.submit(client(), SubmitRequest(text="echo c", session="s1"))
    assert (first.label, second.label, third.label) == ("1.1/1", "1.1/2", "1.1/3")


async def test_disabled_runtime_refused(tmp_path: Path, roots: Path, cli: str) -> None:
    engine, store = make(tmp_path, roots, cli)
    engine.settings.runtimes["fake-bare"] = Runtime(enabled=False, cli=cli)  # type: ignore[attr-defined]
    await engine.start()
    try:
        with pytest.raises(EngineError) as caught:
            await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a"),
                                                        runtime="fake-bare"))
        assert caught.value.code == "disabled_runtime" and caught.value.fields["runtime"] == "fake-bare"
    finally:
        await engine.close()
        store.close()


async def test_smoke_run_passes_outside_every_session(engine: TeamJobEngine, roots: Path) -> None:
    out = await engine.smoke_run("fake", str(roots))
    assert out == {"runtime": "fake", "passed": True, "reason": ""}
    assert await engine.sessions(client(scope="principal")) == []
    assert list(roots.iterdir()) == []


def test_summary_and_instructions() -> None:
    assert summary("a\n b  " + "x" * 100) == ("a b " + "x" * 76)
    text = worker_instructions(True, True, label="1.1/2", team="1.1", runtimes=["claude", "codex"])
    assert "1.1/2" in text and "claude" in text


# ---- runtime contract state (contract 0203 version 2) ------------------------------------------------------


async def test_check_before_the_first_job_on_a_new_version(tmp_path: Path, roots: Path, cli: str,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    version = tmp_path / "version"
    version.write_text("0.6.0\n")
    monkeypatch.setenv("FAKE_AGENT_VERSION_FILE", str(version))
    engine, store = make(tmp_path, roots, cli)
    await engine.start()
    try:
        first = await engine.submit(client(), SubmitRequest(text="echo a", name="s1", cwd=folder(roots, "a")))
        assert (await engine.wait(client(), jobs=[first.job], timeout_s=30))["finished"][0]["state"] == "done"
        assert store.runtime_check("fake")["steps"] == []  # type: ignore[index]   # the seeded row, no new check
        version.write_text("0.7.0-broken\n")
        engine.probes.clear()                                # the cached probe expired
        second = await engine.submit(client(), SubmitRequest(text="echo b", session="s1"))
        record = (await engine.wait(client(), jobs=[second.job], timeout_s=60))["finished"][0]
        assert record["state"] == "failed" and record["error"]["code"] == "contract_failed"
        row = store.runtime_check("fake")
        assert row is not None and (row["contract_state"], row["cli_version"]) == ("failed", "0.7.0-broken")
        assert row["activity"] is None and row["reason"].startswith("smoke:")
        with pytest.raises(EngineError) as caught:
            await engine.submit(client(), SubmitRequest(text="echo c", session="s1"))
        assert caught.value.code == "disabled_runtime"
        version.write_text("0.7.1\n")
        engine.probes.clear()
        out = await engine.check_runtime("fake")
        assert out["contract_state"] == "ok" and out["cli_version"] == "0.7.1"
        third = await engine.submit(client(), SubmitRequest(text="echo d", session="s1"))
        assert (await engine.wait(client(), jobs=[third.job], timeout_s=30))["finished"][0]["state"] == "done"
    finally:
        await engine.close()
        store.close()


async def test_updating_runtime_refuses_and_holds(engine: TeamJobEngine, roots: Path) -> None:
    store = engine.store
    running = await engine.submit(client(), SubmitRequest(text="sleep 60", name="s1", cwd=folder(roots, "a")))
    for _ in range(100):
        if running.job in engine.runs and engine.runs[running.job].started.is_set():
            break
        await asyncio.sleep(0.1)
    assert store.claim_runtime("fake", "updating", "operator", time.time() + 60)
    with pytest.raises(EngineError) as caught:
        await engine.submit(client(), SubmitRequest(text="echo b", name="s2", cwd=folder(roots, "b")))
    assert caught.value.code == "runtime_updating"
    entry, warnings = await engine.runtime_entry("fake")
    assert entry["activity"] == "updating" and any("being updated" in w for w in warnings)
    store.set_runtime_activity("fake", "stopping", time.time() + 60)
    record = (await engine.wait(client(), jobs=[running.job], timeout_s=30))["finished"][0]
    assert record["state"] == "interrupted" and "being updated" in record["error"]["message"]
    store.set_runtime_activity("fake", None)
    later = await engine.submit(client(), SubmitRequest(text="echo c", name="s3", cwd=folder(roots, "c")))
    assert (await engine.wait(client(), jobs=[later.job], timeout_s=30))["finished"][0]["state"] == "done"


async def test_concurrent_usage_cache(engine: TeamJobEngine, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    read = AsyncMock(side_effect=ValueError("sensitive CLI output"))
    monkeypatch.setattr(engine.runtimes["fake"], "usage", read)
    first, second = await asyncio.gather(engine.catalog(), engine.catalog())
    assert read.await_count == 1
    for entry in (first, second):
        assert entry["runtimes"]["fake"]["usage"] is None
        assert "fake: usage unavailable (ValueError)" in entry["warnings"]
        assert "sensitive" not in str(entry)
