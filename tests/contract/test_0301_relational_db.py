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
from importlib import resources
from pathlib import Path

import pytest
from conftest import MCP_GATEWAY, Gateway, assign, pid_alive, wait_for
from gw_store import MigrationError, Store, StoreBusy, current_boot_id, migration_files, split_statements

TABLES = {
    "schema_migrations": {"version", "name", "applied_at"},
    "principals": {"id", "label", "disabled", "created_at"},
    "api_keys": {"key_id", "name", "principal", "scopes", "sha256", "created_at", "last_used_at", "revoked_at",
                 "registration", "tool_set", "peers", "number"},
    "teams": {"id", "principal", "key_id", "number", "last_job_number", "created_at"},
    "sessions": {"id", "principal", "name", "runtime", "model", "effort", "cwd", "vendor_id", "root_job",
                 "caller_label", "archived", "last_activity", "created_at"},
    "jobs": {"id", "session", "principal", "text", "state", "answer", "error_message", "error_code", "questions",
             "root_job", "started_by", "team_id", "number", "timeout_s", "budget_s", "deadline_at", "pgid",
             "pgid_boot", "usage", "created_at", "started_at", "finished_at", "last_runtime_event_at"},
    "events": {"id", "job", "time", "kind", "data"},
    "tasks": {"id", "principal", "revision", "job", "status", "status_message", "result", "error", "input_requests",
              "answered_keys", "ttl_ms", "poll_interval_ms", "created_at", "updated_at"},
    "capabilities": {"token_id", "sha256", "job", "principal", "root_job", "expires_at", "revoked_at"},
    "audit": {"id", "time", "correlation_id", "actor", "principal", "key_id", "root_job", "job", "action", "target",
              "detail", "outcome"},
    "control": {"key", "value", "updated_at"},
    "runtime_checks": {"runtime", "contract_state", "checked_at", "cli_version", "reason", "steps", "activity",
                       "activity_by", "activity_until", "updated_at"},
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
           "root_job": jid, "started_by": None, "timeout_s": 3600,
           "budget_s": 7200, "usage": {}, "created_at": time.time()}
    row.update(extra)
    return row


KEY = "0000ffff"   # the client key that opens a team for each job (contract 0301 v5: every job has a team)


def add_job(s: Store, row: dict, **kw) -> None:  # type: ignore[no-untyped-def]
    """`create_job` with a new team of key `0000ffff` unless the row names its team."""
    if s.api_key(KEY) is None:
        s.create_api_key(key_id=KEY, name="f", principal="owner", scopes="read run", sha256="f" * 64)
    if row.get("team_id") is None:
        kw.setdefault("new_team_key", KEY)
    s.create_job(row, **kw)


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
    assert names == [f[1] for f in migration_files()] == ["0001-initial-schema.sql", "0002-runtime-checks.sql"]
    assert [m["version"] for m in s.applied_migrations()] == [1, 2]
    for table, columns in TABLES.items():
        assert set(s.columns(table)) == columns, table
    assert s.principal("owner") is not None
    not_null = {("api_keys", "number"), ("api_keys", "tool_set"), ("jobs", "team_id"), ("jobs", "number"),
                ("teams", "last_job_number")}
    for table, column in not_null:
        (info,) = [c for c in s._q(f"PRAGMA table_info({table})") if c["name"] == column]
        assert info["notnull"] == 1, (table, column)
    with s.transaction() as db:
        db.execute("INSERT INTO api_keys (key_id, name, principal, scopes, sha256, created_at, number) "
                   "VALUES ('0000abcd', 'k', 'owner', 'read,run', ?, 0, 1)", ("0" * 64,))
    assert s._q("SELECT tool_set FROM api_keys WHERE key_id = '0000abcd'")[0]["tool_set"] == "simple"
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
    assert "9" in proc.stderr and f"version {len(migration_files())}" in proc.stderr and "newer" in proc.stderr
    assert hashlib.sha256(db_file.read_bytes()).hexdigest() == digest


@pytest.mark.unit
def test_t0301_05_broken_migration(tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    for _, name, sql in migration_files():
        (folder / name).write_text(sql)
    s = Store(tmp_path / "data", migrations_dir=folder)
    s.close()
    shipped = len(migration_files())
    broken = f"{shipped + 1:04d}-broken.sql"               # the next number after the shipped files
    (folder / broken).write_text("CREATE TABLE ok_one (id TEXT PRIMARY KEY);\nCREATE TABLEX nope;\n")
    with pytest.raises(MigrationError) as info:
        Store(tmp_path / "data", migrations_dir=folder)
    assert broken in str(info.value)
    s = Store(tmp_path / "data", migrate=False)
    assert s.schema_version() == shipped
    assert "ok_one" not in s.table_names()
    assert list((tmp_path / "data" / "backups").glob(f"gateway-pre-migrate-{shipped:04d}-*.db"))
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
    add_job(store, job_row("job_0000000000000001", "ses_0000000000000001"), session=session_row())
    store.add_event("job_0000000000000001", "agent_message", {"text": "x"})
    store.create_capability(token_id="abcd1234", sha256="0" * 64, job="job_0000000000000001", principal="owner",
                            root_job="job_0000000000000001", expires_at=time.time() + 60)
    store.audit(correlation_id="c", actor="client", action="tool:assign", outcome="ok",
                target="ses_0000000000000001")
    store.delete_session("ses_0000000000000001")
    assert store._q("SELECT * FROM jobs") == []
    assert store._q("SELECT * FROM events") == []
    assert store._q("SELECT * FROM capabilities") == []
    assert len(store.audit_rows()) == 1


@pytest.mark.unit
def test_t0301_08_foreign_key(store: Store) -> None:
    add_job(store, job_row("job_0000000000000001", "ses_0000000000000001"), session=session_row())
    team = store._q("SELECT id FROM teams")[0]["id"]
    with pytest.raises(sqlite3.IntegrityError):
        store.insert("jobs", job_row("job_0000000000000009", "ses_missing", team_id=team, number=99))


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
    add_job(s, job_row("job_000000000000000a", "ses_0000000000000001", "running", pgid=sleeper.pid,
                         pgid_boot=current_boot_id()),
                 session=session_row(), task=task_row("tsk_" + "a" * 32, "job_000000000000000a"))
    add_job(s, job_row("job_000000000000000b", "ses_0000000000000001", "queued"),
                 task=task_row("tsk_" + "b" * 32, "job_000000000000000b", "2025-11-25"))
    s.create_capability(token_id="cafe0001", sha256="0" * 64, job="job_000000000000000a", principal="owner",
                        root_job="job_000000000000000a", expires_at=time.time() + 60)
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
    add_job(s, job_row("job_00000000000000c1", "ses_0000000000000001", "done", finished_at=old, created_at=old),
                 session=session_row(), task=task_row("tsk_" + "c" * 32, "job_00000000000000c1", updated=old))
    add_job(s, job_row("job_00000000000000c2", "ses_0000000000000001", "done", finished_at=t0),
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
                add_job(s, job_row(f"job_{n:016x}", "ses_0000000000000001", "done"))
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
    checked = 0
    for _, name, sql in migration_files():
        for statement in split_statements(sql):
            if statement.lstrip().upper().startswith("CREATE TRIGGER"):
                continue   # SQLite trigger syntax; a PostgreSQL module brings its own trigger functions
            pglast.parse_sql(statement)
            checked += 1
            upper = statement.upper()
            assert "STRICT" not in upper and "WITHOUT ROWID" not in upper, name
            assert not re.search(r"\bJSON\w*\s*\(", upper), name
    assert checked > 10


@pytest.mark.unit
def test_t0301_15_redaction(store: Store) -> None:
    add_job(store, job_row("job_00000000000000e1", "ses_0000000000000001"), session=session_row())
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
        add_job(s, job_row("job_00000000000000f1", "ses_0000000000000001", "running", pgid=sleepers[0].pid,
                             pgid_boot="boot-before-the-reboot"), session=session_row())
        add_job(s, job_row("job_00000000000000f2", "ses_0000000000000001", "running", pgid=sleepers[1].pid))
        add_job(s, job_row("job_00000000000000f3", "ses_0000000000000001", "done", pgid=sleepers[0].pid,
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


# ---- version 3 (stack 0.6.0): migration 0005, client numbers, teams ----------------------------------------


def _team_job(n: int, key_id: str | None, team_id: int | None, session: str) -> dict:
    job = job_row(f"job_{n:016x}", session, "done")
    if team_id is not None:
        job["team_id"] = team_id
    return job


@pytest.mark.unit
def test_t0301_18_concurrent_numbers(tmp_path: Path) -> None:
    data = tmp_path / "data"
    s = Store(data)
    keys = []
    for name in ("one", "two"):
        key_id = f"{name}0000"[:8]
        s.create_api_key(key_id=key_id, name=name, principal="owner", scopes="read,run", sha256="0" * 64)
        keys.append(key_id)
    s.create_session(session_row())
    errors: list[BaseException] = []

    def run(jobs: list[tuple[int, str | None, int | None]]) -> None:
        def one(n: int, key_id: str | None, team_id: int | None) -> None:
            own = Store(data, migrate=False, check=False)
            try:
                own.create_job(_team_job(n, key_id, team_id, "ses_0000000000000001"), new_team_key=key_id)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                own.close()
        threads = [threading.Thread(target=one, args=job) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    run([(n, keys[n % 2], None) for n in range(1, 21)])
    assert not errors, errors
    for key_id in keys:
        numbers = sorted(r["number"] for r in s._q("SELECT number FROM teams WHERE key_id = ?", (key_id,)))
        assert numbers == list(range(1, 11)), (key_id, numbers)
    with s.transaction() as db:                # an empty team of its own for the second round
        team = int(db.execute("INSERT INTO teams (principal, key_id, number, created_at) VALUES ('owner', ?, 11, 0)",
                              (keys[0],)).lastrowid or 0)
    run([(n, None, team) for n in range(101, 121)])
    assert not errors, errors
    numbers = sorted(r["number"] for r in s._q("SELECT number FROM jobs WHERE team_id = ?", (team,)))
    assert numbers == list(range(1, 21))
    with pytest.raises(sqlite3.IntegrityError):
        with s.transaction() as db:
            db.execute("INSERT INTO teams (principal, key_id, number, created_at) VALUES ('owner', ?, 1, 0)",
                       (keys[0],))
    with pytest.raises(sqlite3.IntegrityError):
        with s.transaction() as db:
            db.execute("UPDATE jobs SET number = 1 WHERE team_id = ? AND number = 2", (team,))
    s.close()


@pytest.mark.unit
def test_t0301_19_numbers_never_reused(store: Store) -> None:
    assert store.create_api_key(key_id="key00001", name="k1", principal="owner", scopes="read", sha256="0" * 64) == 1
    assert store.create_api_key(key_id="key00002", name="k2", principal="owner", scopes="read", sha256="0" * 64) == 2
    store.revoke_api_key("key00002")
    assert store.create_api_key(key_id="key00003", name="k3", principal="owner", scopes="read", sha256="0" * 64) == 3
    rows = {r["key_id"]: r["number"] for r in store.list_api_keys(include_revoked=True)}
    assert rows == {"key00001": 1, "key00002": 2, "key00003": 3}


V050_MIGRATIONS = ["0001-init.sql", "0002-audit-append-only.sql", "0003-job-pgid-boot.sql",
                   "0004-api-key-registration.sql", "0005-api-key-tool-set.sql"]


def v050_database(data_dir: Path) -> Path:
    """A database as a 0.5.0 gateway leaves it: `schema_migrations` holds versions 1 to 5 with the 0.x names."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "gateway.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at REAL NOT NULL)")
    db.executemany("INSERT INTO schema_migrations VALUES (?, ?, ?)",
                   [(n, name, 1_700_000_000.0 + n) for n, name in enumerate(V050_MIGRATIONS, 1)])
    db.execute("CREATE TABLE api_keys (key_id TEXT PRIMARY KEY, name TEXT NOT NULL)")
    db.commit()
    db.close()
    return path


@pytest.mark.integration
def test_t0301_20_refuses_a_0x_database(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(start=False)
    path = v050_database(gw.data_dir)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    files_before = sorted(p.name for p in gw.data_dir.iterdir())
    for command in ("serve", "check"):
        proc = subprocess.run([MCP_GATEWAY, command], env=gw.env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 1, (command, proc.stdout, proc.stderr)
        lines = [line for line in (proc.stdout + proc.stderr).splitlines() if "0.x" in line]
        assert len(lines) == 1, (command, proc.stdout, proc.stderr)
        assert str(path) in lines[0] and "1.0.0 does not open a 0.x database" in lines[0]
        assert "default" in lines[0] and "new empty" in lines[0]
        assert "listening on" not in proc.stdout + proc.stderr
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.name for p in gw.data_dir.iterdir()) == files_before == ["gateway.db"]


# ---- version 6: runtime_checks (ADR 0024) -------------------------------------------------------------------


@pytest.mark.unit
def test_t0301_21_runtime_checks(tmp_path: Path) -> None:
    clock = Clock()
    store = Store(tmp_path / "data", clock=clock)
    try:
        assert store.runtime_check("fake") is None
        steps = [{"step": "version", "passed": True, "detail": "0.6.0"}]
        store.record_runtime_check("fake", passed=True, cli_version="0.6.0", reason=None, steps=steps)
        row = store.runtime_check("fake")
        assert row is not None and (row["contract_state"], row["cli_version"], row["steps"]) == ("ok", "0.6.0", steps)
        assert row["checked_at"] == clock.now and row["activity"] is None
        assert store.claim_runtime("fake", "updating", "operator", clock.now + 60)
        assert not store.claim_runtime("fake", "checking", "gateway", clock.now + 60)   # held
        store.record_runtime_check("fake", passed=False, cli_version="0.7.0", reason="smoke: boom", steps=[])
        row = store.runtime_check("fake")
        assert (row["contract_state"], row["reason"], row["activity"]) == ("failed", "smoke: boom", "updating")
        clock.now += 61
        assert store.claim_runtime("fake", "checking", "gateway", clock.now + 60)       # the old claim expired
        assert store.runtime_check("fake")["activity_by"] == "gateway"  # type: ignore[index]
        store.set_runtime_activity("fake", None)
        row = store.runtime_check("fake")
        assert (row["activity"], row["activity_by"], row["activity_until"]) == (None, None, None)
        assert store.claim_runtime("codex", "checking", "operator", clock.now + 60)     # creates the row
        assert store.runtime_check("codex")["contract_state"] == "unchecked"  # type: ignore[index]
        with pytest.raises(ValueError):
            store.claim_runtime("fake", "installing", "operator", clock.now)
        with pytest.raises(sqlite3.IntegrityError):
            store.update("runtime_checks", "fake", contract_state="broken")
        assert [r["runtime"] for r in store.runtime_checks()] == ["codex", "fake"]
    finally:
        store.close()


# ---- version 7: runtime_checks ships as migration 0002 (live run 9, finding F8) ----------------------------


def version_1_database(data_dir: Path, folder: Path) -> Path:
    """A database as 1.0.0 left it before `0002-runtime-checks.sql` shipped: version 1 only, no `runtime_checks`."""
    folder.mkdir()
    (folder / "0001-initial-schema.sql").write_text(migration_files()[0][2])
    s = Store(data_dir, migrations_dir=folder)
    s.create_api_key(key_id="0000aaaa", name="kept", principal="owner", scopes="read", sha256="a" * 64)
    s.close()
    return data_dir / "gateway.db"


@pytest.mark.integration
@pytest.mark.timeout(300)
def test_t0301_22_upgrade_from_version_1(gateway_factory, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(start=False, checked=False)
    path = version_1_database(gw.data_dir, tmp_path / "migrations-1")
    old = sqlite3.connect(path)
    assert old.execute("SELECT version, name FROM schema_migrations").fetchall() == [(1, "0001-initial-schema.sql")]
    assert not old.execute("SELECT 1 FROM sqlite_master WHERE name = 'runtime_checks'").fetchall()
    old.close()
    code, out, err = gw.admin("runtimes", "check", "fake", timeout=200)   # F8: no such table: runtime_checks
    assert code == 0, out + err
    assert out.splitlines()[0].startswith("fake ") and out.splitlines()[0].endswith(": contract ok"), out
    rows = gw.query("SELECT version, name FROM schema_migrations ORDER BY version")
    assert [(r["version"], r["name"]) for r in rows] == [(1, "0001-initial-schema.sql"), (2, "0002-runtime-checks.sql")]
    assert gw.query("SELECT contract_state FROM runtime_checks WHERE runtime = 'fake'")[0]["contract_state"] == "ok"
    assert gw.query("SELECT name FROM api_keys WHERE key_id = '0000aaaa'")[0]["name"] == "kept"
    (backup,) = (gw.data_dir / "backups").glob("gateway-pre-migrate-0001-*.db")
    copy = sqlite3.connect(backup)
    assert copy.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
    copy.close()
    # Version 1 that already holds the table (the edited 0001 of dca1d6b, or the hand-made F8 workaround).
    data = tmp_path / "with-table"
    path = version_1_database(data, tmp_path / "migrations-2")
    db = sqlite3.connect(path)
    db.executescript(migration_files()[1][2] + "INSERT INTO runtime_checks (runtime, contract_state, updated_at) "
                     "VALUES ('codex', 'ok', 0);")
    db.close()
    s = Store(data)
    try:
        assert s.schema_version() == 2 and s.runtime_check("codex")["contract_state"] == "ok"  # type: ignore[index]
        assert s.claim_runtime("codex", "checking", "operator", time.time() + 60)
    finally:
        s.close()


# A shipped migration file is never edited: an installed database already records its version and never runs
# it again (F8). Add a new file instead, and pin its sha256 here when it ships.
SHIPPED_MIGRATIONS = {
    "0001-initial-schema.sql": "b1bdb66b5a2857695b73be494641c6af19aeb4a52c0080093df3fac854a0a0a4",
    "0002-runtime-checks.sql": "c53dc7bf8d4cdbead5a58540a26d15ecb2fdcb53d231f7095e7319466235b655",
}


@pytest.mark.unit
def test_t0301_23_shipped_migrations_pinned() -> None:
    folder = resources.files("gw_store") / "migrations"
    shipped = {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
               for f in folder.iterdir() if f.name.endswith(".sql")}
    assert shipped == SHIPPED_MIGRATIONS
