"""Unit tests of gw_store (contract 0301): migrations, pragmas, file modes, keys, audit, redaction, pgid boots."""

from __future__ import annotations

import signal
import sqlite3
import stat
import subprocess
import time
from pathlib import Path

import pytest
from gw_store import (
    MigrationError,
    Store,
    current_boot_id,
    migration_files,
    redact,
    redact_text,
    split_statements,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "data")
    yield s
    s.close()


def test_migrations_applied_in_order(store: Store) -> None:
    files = migration_files()
    assert [f[0] for f in files] == sorted(f[0] for f in files) and files[0][0] == 1
    assert store.schema_version() == files[-1][0]
    assert [m["version"] for m in store.applied_migrations()] == [f[0] for f in files]
    assert {"api_keys", "audit", "schema_migrations", "jobs", "sessions"} <= set(store.table_names())


def test_reopen_is_idempotent(tmp_path: Path) -> None:
    Store(tmp_path / "d").close()
    again = Store(tmp_path / "d")
    assert again.migrate() == []
    again.close()


def test_newer_schema_refused(tmp_path: Path) -> None:
    s = Store(tmp_path / "d")
    s.db.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (99, 'future', 0)")
    s.close()
    with pytest.raises(MigrationError):
        Store(tmp_path / "d")


def test_pragmas_and_modes(store: Store) -> None:
    p = store.pragmas()
    assert p["journal_mode"] == "wal" and p["foreign_keys"] == 1 and p["busy_timeout"] == 5000
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.data_dir.stat().st_mode) == 0o700
    assert store.ping() is True


def test_api_key_lifecycle(store: Store) -> None:
    assert store.create_api_key(key_id="0123abcd", name="laptop", principal="owner", scopes="read run",
                                sha256="a" * 64)
    assert not store.create_api_key(key_id="0123abce", name="laptop", principal="owner", scopes="read",
                                    sha256="b" * 64)
    assert store.find_active_key("laptop")["key_id"] == "0123abcd"
    assert store.find_active_key("gwk_0123abcd")["name"] == "laptop"
    store.revoke_api_key("0123abcd")
    assert store.find_active_key("laptop") is None
    assert "sha256" not in store.list_api_keys(include_revoked=True)[0]


def test_registered_keys(store: Store) -> None:
    assert store.create_api_key(key_id="0000aaaa", name="codex", principal="owner", scopes="read run",
                                sha256="a" * 64, registration="codex:gateway")
    assert store.create_api_key(key_id="0000bbbb", name="codex-2", principal="owner", scopes="read run",
                                sha256="b" * 64, registration="codex:gateway")
    assert store.create_api_key(key_id="0000cccc", name="manual", principal="owner", scopes="read",
                                sha256="c" * 64)
    assert [r["key_id"] for r in store.registered_keys("codex:gateway")] == ["0000aaaa", "0000bbbb"]
    assert store.registered_keys("claude:gateway") == []
    store.revoke_api_key("0000aaaa")
    assert [r["key_id"] for r in store.registered_keys("codex:gateway")] == ["0000bbbb"]
    assert store.api_key("0000cccc")["registration"] is None


def test_audit_append_only_and_redacted(store: Store) -> None:
    store.audit(correlation_id="c1", actor="client", action="tool:catalog", outcome="ok",
                detail={"text": "use Bearer abc.def and gwk_0123abcd_secret"})
    row = store.audit_rows()[0]
    assert "abc.def" not in str(row["detail"]) and "secret" not in str(row["detail"])
    with pytest.raises(sqlite3.DatabaseError):
        store.db.execute("DELETE FROM audit")


def test_control_upsert(store: Store) -> None:
    assert store.control("paused") == "0" and store.control("missing") is None
    store.set_control("paused", "1")
    store.set_control("paused", "0")
    assert store.control("paused") == "0"


def test_redaction_patterns() -> None:
    assert redact_text("token ghp_ABCdef123 and sk-XYZ_1") == "token [redacted] and [redacted]"
    assert redact({"a": ["Bearer x.y.z"]}) == {"a": ["Bearer [redacted]"]}


def test_split_statements_keeps_trigger_bodies() -> None:
    sql = "CREATE TABLE t (a INTEGER);\nCREATE TRIGGER x BEFORE DELETE ON t BEGIN SELECT RAISE(ABORT, 'no'); END;\n"
    parts = split_statements(sql)
    assert len(parts) == 2 and parts[1].rstrip(";").endswith("END")


# ---- recorded process groups and boot ids ----------------------------------------------------------------


def add_job(store: Store, jid: str, state: str, pgid: int | None, boot: str | None) -> None:
    now = time.time()
    if store.session("ses_1") is None:
        store.create_session({"id": "ses_1", "principal": "owner", "name": "s1", "runtime": "fake", "model": "m",
                              "effort": None, "cwd": "/work/x", "vendor_id": None, "root_job": None,
                              "caller_label": None, "archived": 0, "last_activity": now, "created_at": now})
    store.create_job({"id": jid, "session": "ses_1", "principal": "owner", "text": "t", "state": state,
                      "questions": [], "root_job": jid, "parent_job": None, "depth": 1, "children_created": 0,
                      "timeout_s": 60, "budget_s": 60, "usage": {}, "created_at": now, "pgid": pgid,
                      "pgid_boot": boot})


def test_boot_id_and_record_pgid(store: Store) -> None:
    assert store.boot_id == current_boot_id()
    if Path("/proc/sys/kernel/random/boot_id").exists():
        assert store.boot_id
    store.boot_id = "boot-a"
    add_job(store, "job_1", "done", None, None)
    store.record_pgid("job_1", 4242)
    row = store.job("job_1")
    assert (row["pgid"], row["pgid_boot"]) == (4242, "boot-a")
    assert store.recorded_group(row) == 4242
    assert [j["id"] for j in store.finished_jobs_with_pgid("owner")] == ["job_1"]
    store.boot_id = "boot-b"                      # after a reboot the same number names nothing of ours
    assert store.recorded_group(row) is None and store.finished_jobs_with_pgid("owner") == []
    store.boot_id = None                          # unknown boot: never trust a recorded group
    assert store.recorded_group(row) is None and store.finished_jobs_with_pgid("owner") == []
    store.clear_pgid("job_1")
    assert store.job("job_1")["pgid"] is None and store.job("job_1")["pgid_boot"] is None


def test_recovery_skips_groups_of_another_or_unknown_boot(tmp_path: Path) -> None:
    sleepers = [subprocess.Popen(["sleep", "600"], start_new_session=True) for _ in range(3)]
    gone = subprocess.Popen(["true"], start_new_session=True)
    gone.wait(10)
    try:
        s = Store(tmp_path / "data")
        s.boot_id = "boot-now"
        add_job(s, "job_old", "running", sleepers[0].pid, "boot-before")   # stale: cleared, not signalled
        add_job(s, "job_unk", "running", sleepers[1].pid, None)            # unknown boot: kept, not signalled
        add_job(s, "job_fin", "done", sleepers[0].pid, "boot-before")      # stale finished row: cleared
        add_job(s, "job_now", "running", sleepers[2].pid, "boot-now")      # this boot: SIGTERM
        add_job(s, "job_gone", "running", gone.pid, "boot-now")            # this boot, group gone: cleared
        s.recover_after_restart()
        assert sleepers[2].wait(10) == -signal.SIGTERM
        assert sleepers[0].poll() is None and sleepers[1].poll() is None
        assert s.job("job_old")["pgid"] is None and s.job("job_fin")["pgid"] is None
        assert s.job("job_gone")["pgid"] is None
        assert s.job("job_unk")["pgid"] == sleepers[1].pid
        assert s.job("job_now")["pgid"] == sleepers[2].pid   # signalled, not yet confirmed gone
        s.boot_id = None                                      # a store whose boot is unknown kills nothing
        s.update_job("job_unk", state="running")
        s.recover_after_restart()
        assert sleepers[1].poll() is None and s.job("job_unk")["pgid"] == sleepers[1].pid
        s.close()
    finally:
        for p in sleepers:
            p.kill()
            p.wait(10)
