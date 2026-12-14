"""Contract tests for position 0301 (relational db, SQLite store): tests/cases/0301/README.md."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest
from conftest import Gateway, assign, pid_alive, wait_for
from gw_store import MigrationError, Store, StoreBusy, current_boot_id, migration_files, split_statements

TABLES = {
    "schema_migrations": {"version", "name", "applied_at"},
    "principals": {"id", "label", "disabled", "created_at"},
    "api_keys": {"key_id", "name", "principal", "scopes", "sha256", "created_at", "last_used_at", "revoked_at",
                 "registration"},
    "sessions": {"id", "principal", "name", "runtime", "model", "effort", "cwd", "vendor_id", "root_job",
                 "caller_label", "archived", "last_activity", "created_at"},
    "jobs": {"id", "session", "principal", "text", "state", "answer", "error_message", "error_code", "questions",
             "root_job", "parent_job", "depth", "children_created", "timeout_s", "budget_s", "deadline_at", "pgid",
             "pgid_boot", "usage", "created_at", "started_at", "finished_at", "last_runtime_event_at"},
    "events": {"id", "job", "time", "kind", "data"},
    "tasks": {"id", "principal", "revision", "job", "status", "status_message", "result", "error", "input_requests",
              "answered_keys", "ttl_ms", "poll_interval_ms", "created_at", "updated_at"},
    "capabilities": {"token_id", "sha256", "job", "principal", "root_job", "depth", "expires_at", "revoked_at"},
    "audit": {"id", "time", "correlation_id", "actor", "principal", "key_id", "root_job", "job", "action", "target",
              "detail", "outcome"},
    "control": {"key", "value", "updated_at"},
}


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


def session_row(sid: str = "ses_0000000000000001", principal: str = "owner", name: str = "s1") -> dict:
    return {"id": sid, "principal": principal, "name": name, "runtime": "fake", "model": "fake-small",
            "effort": "low", "cwd": "/work/x", "vendor_id": "v-1", "root_job": None, "caller_label": None,
            "archived": 0, "last_activity": time.time(), "created_at": time.time()}


def job_row(jid: str, session: str, state: str = "queued", **extra) -> dict:
    row = {"id": jid, "session": session, "principal": "owner", "text": "echo", "state": state, "questions": [],
           "root_job": jid, "parent_job": None, "depth": 1, "children_created": 0, "timeout_s": 3600,
           "budget_s": 7200, "usage": {}, "created_at": time.time()}
    row.update(extra)
    return row


def task_row(tid: str, job: str, revision: str = "2026-07-28", updated: float | None = None) -> dict:
    now = updated if updated is not None else time.time()
    return {"id": tid, "principal": "owner", "revision": revision, "job": job, "status": "working",
            "answered_keys": [], "ttl_ms": 1000, "poll_interval_ms": 1000, "created_at": now, "updated_at": now}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "data")
    yield s
    s.close()


@pytest.mark.unit
def test_t0301_01_fresh_store(tmp_path: Path) -> None:
    data = tmp_path / "data"
    s = Store(data)
    names = [m["name"] for m in s.applied_migrations()]
    assert names == [f[1] for f in migration_files()] == ["0001-init.sql", "0002-audit-append-only.sql",
                                                       "0003-job-pgid-boot.sql",
                                                       "0004-api-key-registration.sql"]
    for table, columns in TABLES.items():
        assert set(s.columns(table)) == columns, table
    assert s.principal("owner") is not None
    assert stat.S_IMODE(os.stat(data).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(data / "gateway.db").st_mode) == 0o600
    s.close()


@pytest.mark.unit
def test_t0301_02_pragmas(store: Store) -> None:
    fresh = Store(store.data_dir)
    assert fresh.pragmas() == {"journal_mode": "wal", "synchronous": 2, "foreign_keys": 1, "busy_timeout": 5000}
    fresh.close()


@pytest.mark.unit
def test_t0301_03_reopen(store: Store) -> None:
    before = store.applied_migrations()
    again = Store(store.data_dir)
    assert again.applied_migrations() == before
    assert not list(store.data_dir.glob("backups/gateway-pre-migrate-*"))
    again.close()


@pytest.mark.integration
def test_t0301_04_newer_database(gateway_factory) -> None:
    gw = gateway_factory(start=False)
    s = Store(gw.data_dir)
    with s.transaction() as db:
        db.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (9, '0009-future.sql', 0)")
    s.close()
    db_file = gw.data_dir / "gateway.db"
    digest = hashlib.sha256(db_file.read_bytes()).hexdigest()
    proc = subprocess.run([str(Path(os.sys.executable).parent / "mcp-gateway"), "serve"], env=gw.env(),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1
    assert "9" in proc.stderr and "4" in proc.stderr and "newer" in proc.stderr
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == digest


@pytest.mark.unit
def test_t0301_05_broken_migration(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    for _, name, sql in migration_files():
        (folder / name).write_text(sql)
    s = Store(tmp_path / "data", migrations_dir=folder)
    s.close()
    (folder / "0005-broken.sql").write_text("CREATE TABLE ok_one (id TEXT PRIMARY KEY);\nCREATE TABLEX nope;\n")
    with pytest.raises(MigrationError) as info:
        Store(tmp_path / "data", migrations_dir=folder)
    assert "0005-broken.sql" in str(info.value)
    s = Store(tmp_path / "data", migrate=False)
    assert s.schema_version() == 4
    assert "ok_one" not in s.table_names()
    assert list((tmp_path / "data" / "backups").glob("gateway-pre-migrate-0004-*.db"))
    s.close()


@pytest.mark.unit
def test_t0301_06_audit_append_only(store: Store) -> None:
    store.audit(correlation_id="c1", actor="operator", action="test", outcome="ok")
    plain = sqlite3.connect(store.path)
    for sql in ("UPDATE audit SET outcome = 'x'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.DatabaseError):
            plain.execute(sql)
    plain.close()
    assert [r["outcome"] for r in store.audit_rows()] == ["ok"]


@pytest.mark.unit
def test_t0301_07_cascade(store: Store) -> None:
    store.create_job(job_row("job_0000000000000001", "ses_0000000000000001"), session=session_row())
    store.add_event("job_0000000000000001", "agent_message", {"text": "x"})
    store.create_capability(token_id="abcd1234", sha256="0" * 64, job="job_0000000000000001", principal="owner",
                            root_job="job_0000000000000001", depth=1, expires_at=time.time() + 60)
    store.audit(correlation_id="c", actor="client", action="tool:assign", outcome="ok",
                target="ses_0000000000000001")
    store.delete_session("ses_0000000000000001")
    assert store._q("SELECT * FROM jobs") == []
    assert store._q("SELECT * FROM events") == []
    assert store._q("SELECT * FROM capabilities") == []
    assert len(store.audit_rows()) == 1


@pytest.mark.unit
def test_t0301_08_foreign_key(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", job_row("job_0000000000000009", "ses_missing"))


@pytest.mark.unit
def test_t0301_09_unique_name(store: Store) -> None:
    store.ensure_principal("other")
    store.create_session(session_row("ses_0000000000000001", "owner", "same"))
    store.create_session(session_row("ses_0000000000000002", "other", "same"))
    with pytest.raises(sqlite3.IntegrityError):
        store.create_session(session_row("ses_0000000000000003", "owner", "same"))


@pytest.mark.unit
def test_t0301_10_recovery(tmp_path: Path) -> None:
    s = Store(tmp_path / "data")
    sleeper = subprocess.Popen(["sleep", "600"], start_new_session=True)
    s.create_job(job_row("job_000000000000000a", "ses_0000000000000001", "running", pgid=sleeper.pid,
                         pgid_boot=current_boot_id()),
                 session=session_row(), task=task_row("tsk_" + "a" * 32, "job_000000000000000a"))
    s.create_job(job_row("job_000000000000000b", "ses_0000000000000001", "queued"),
                 task=task_row("tsk_" + "b" * 32, "job_000000000000000b", "2025-11-25"))
    s.create_capability(token_id="cafe0001", sha256="0" * 64, job="job_000000000000000a", principal="owner",
                        root_job="job_000000000000000a", depth=1, expires_at=time.time() + 60)
    s.close()
    s = Store(tmp_path / "data")
    s.recover_after_restart(lambda revision, state: "completed" if revision == "2026-07-28" else "failed")
    for jid in ("job_000000000000000a", "job_000000000000000b"):
        job = s.job(jid)
        assert job["state"] == "failed" and job["error_code"] == "gateway_restart"
    assert s.task("tsk_" + "a" * 32)["status"] == "completed"
    assert s.task("tsk_" + "b" * 32)["status"] == "failed"
    assert s.capability("cafe0001")["revoked_at"] is not None
    assert s.session("ses_0000000000000001")["vendor_id"] == "v-1"
    assert sleeper.wait(10) == -signal.SIGTERM
    s.close()


@pytest.mark.integration
def test_t0301_11_busy(gateway: Gateway, workdir: Path) -> None:
    key = gateway.key()
    with gateway.client(key) as warm:          # writes last_used_at now, so the verifier does not write below
        warm.call("catalog")
    holder = sqlite3.connect(gateway.data_dir / "gateway.db", isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    release = threading.Timer(6.0, lambda: holder.execute("COMMIT"))
    try:
        with gateway.client(key) as client:
            release.start()
            start = time.monotonic()
            res = assign(client, workdir, "echo x")
            elapsed = time.monotonic() - start
            assert res["error"]["code"] == "conflict" and res["error"]["reason"] == "database busy"
            assert 4.0 <= elapsed <= 7.5
            release.join()
            assert gateway.proc is not None and gateway.proc.poll() is None
            assert "runtimes" in client.call("catalog")
    finally:
        release.cancel()
        holder.close()


@pytest.mark.unit
def test_t0301_12_retention(tmp_path: Path) -> None:
    clock = Clock()
    t0 = clock.now
    s = Store(tmp_path / "data", clock=clock)
    old = t0 - 10 * 86400
    s.create_job(job_row("job_00000000000000c1", "ses_0000000000000001", "done", finished_at=old, created_at=old),
                 session=session_row(), task=task_row("tsk_" + "c" * 32, "job_00000000000000c1", updated=old))
    s.create_job(job_row("job_00000000000000c2", "ses_0000000000000001", "done", finished_at=t0),
                 task=task_row("tsk_" + "d" * 32, "job_00000000000000c2", updated=t0))
    clock.now = t0 - 100 * 86400
    s.audit(correlation_id="old", actor="gateway", action="a", outcome="ok")
    clock.now = t0
    s.audit(correlation_id="new", actor="gateway", action="a", outcome="ok")
    result = s.cleanup(ttl_s=7 * 86400, audit_retention_days=90)
    assert result == {"tasks": 1, "jobs": 1, "audit": 1}
    assert [r["correlation_id"] for r in s.audit_rows()] == ["new"]
    assert s.job("job_00000000000000c1") is None and s.task("tsk_" + "c" * 32) is None
    assert s.job("job_00000000000000c2") is not None and s.task("tsk_" + "d" * 32) is not None
    assert s._q("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name = 'audit_no_delete'")
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(s.path).execute("DELETE FROM audit")
    s.close()


@pytest.mark.unit
def test_t0301_13_backup(tmp_path: Path) -> None:
    clock = Clock()
    s = Store(tmp_path / "data", clock=clock)
    s.create_session(session_row())
    stop = threading.Event()

    def writer() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            try:
                s.create_job(job_row(f"job_{n:016x}", "ses_0000000000000001", "done"))
            except StoreBusy:
                pass

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        for day in range(8):
            clock.now = time.mktime((2026, 12, 1 + day, 12, 0, 0, 0, 0, 0))
            path = s.backup()
            assert re.fullmatch(r"gateway-\d{8}\.db", path.name)
    finally:
        stop.set()
        thread.join()
    backups = sorted((tmp_path / "data" / "backups").glob("gateway-*.db"))
    assert len(backups) == 7
    assert not list((tmp_path / "data" / "backups").glob("*.tmp"))
    check = sqlite3.connect(backups[-1])
    assert check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    check.close()
    s.close()


@pytest.mark.unit
def test_t0301_14_portable_ddl() -> None:
    pglast = pytest.importorskip("pglast")
    for _, name, sql in migration_files():
        if sql.lstrip().startswith("-- dialect: sqlite"):
            continue
        for statement in split_statements(sql):
            pglast.parse_sql(statement)
            upper = statement.upper()
            assert "STRICT" not in upper and "WITHOUT ROWID" not in upper, name
            assert not re.search(r"\bJSON\w*\s*\(", upper), name


@pytest.mark.unit
def test_t0301_15_redaction(store: Store) -> None:
    store.create_job(job_row("job_00000000000000e1", "ses_0000000000000001"), session=session_row())
    payload = "gwk_1a2b3c4d_secret gwc_1a2b3c4d_tok sk-x Bearer y"
    store.add_event("job_00000000000000e1", "agent_message", {"text": payload})
    store.audit(correlation_id="c", actor="client", action="tool:x", outcome="ok", detail={"arguments": payload})
    dump = store.dump_all_text()
    for value in ("gwk_1a2b3c4d_secret", "gwc_1a2b3c4d_tok", "sk-x", "Bearer y"):
        assert value not in dump
    event = store._q("SELECT data FROM events")[0]["data"]
    assert event["text"].count("[redacted]") == 4


@pytest.mark.unit
def test_t0301_16_stale_pgid_boot(tmp_path: Path) -> None:
    s = Store(tmp_path / "data")
    assert s.boot_id == current_boot_id() and s.boot_id      # Linux in Docker: /proc/sys/kernel/random/boot_id
    sleepers = [subprocess.Popen(["sleep", "600"], start_new_session=True) for _ in range(2)]
    try:
        s.create_job(job_row("job_00000000000000f1", "ses_0000000000000001", "running", pgid=sleepers[0].pid,
                             pgid_boot="boot-before-the-reboot"), session=session_row())
        s.create_job(job_row("job_00000000000000f2", "ses_0000000000000001", "running", pgid=sleepers[1].pid))
        s.create_job(job_row("job_00000000000000f3", "ses_0000000000000001", "done", pgid=sleepers[0].pid,
                             pgid_boot="boot-before-the-reboot"))
        s.close()
        s = Store(tmp_path / "data")
        s.recover_after_restart()
        time.sleep(0.5)
        assert sleepers[0].poll() is None and sleepers[1].poll() is None   # neither group got a signal
        assert s.job("job_00000000000000f1")["pgid"] is None              # another boot: cleared
        assert s.job("job_00000000000000f3")["pgid"] is None
        assert s.job("job_00000000000000f2")["pgid"] == sleepers[1].pid   # unknown boot: kept, never signalled
        assert s.finished_jobs_with_pgid("owner") == []
        s.boot_id = None                                                  # a platform without a boot id
        s.update_job("job_00000000000000f2", pgid_boot=current_boot_id())
        assert s.recorded_group(s.job("job_00000000000000f2")) is None and s.finished_jobs_with_pgid("owner") == []
        s.close()
    finally:
        for p in sleepers:
            p.kill()
            p.wait(10)
