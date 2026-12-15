"""Unit tests of gw_store (contract 0301): migrations, pragmas, file modes, keys, audit, redaction, pgid boots."""

from __future__ import annotations

import hashlib
import signal
import sqlite3
import stat
import subprocess
import time
from importlib import resources
from pathlib import Path

import pytest
from gw_store import (
    LegacyDatabase,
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
    assert [f[1] for f in files] == ["0001-initial-schema.sql", "0002-runtime-checks.sql"]
    assert store.schema_version() == files[-1][0] == 2
    assert [m["version"] for m in store.applied_migrations()] == [f[0] for f in files]
    assert {"api_keys", "audit", "schema_migrations", "jobs", "sessions", "runtime_checks"} <= set(store.table_names())


# A shipped migration file is never edited: an installed database already records its version and never runs
# it again (live run 9, finding F8). Add a new file instead, and pin its sha256 here when it ships.
SHIPPED_MIGRATIONS = {
    "0001-initial-schema.sql": "b1bdb66b5a2857695b73be494641c6af19aeb4a52c0080093df3fac854a0a0a4",
    "0002-runtime-checks.sql": "c53dc7bf8d4cdbead5a58540a26d15ecb2fdcb53d231f7095e7319466235b655",
}


def test_shipped_migrations_pinned() -> None:
    folder = resources.files("gw_store") / "migrations"
    shipped = {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
               for f in folder.iterdir() if f.name.endswith(".sql")}
    assert shipped == SHIPPED_MIGRATIONS


def version_1_database(data: Path, tmp_path: Path) -> None:
    """A 1.0.0 database made before `0002-runtime-checks.sql` shipped: version 1 recorded, no `runtime_checks`."""
    folder = tmp_path / "migrations-1"
    folder.mkdir()
    (folder / "0001-initial-schema.sql").write_text(migration_files()[0][2])
    old = Store(data, migrations_dir=folder)
    old.create_api_key(key_id="0000aaaa", name="kept", principal="owner", scopes="read", sha256="a" * 64)
    old.close()


def test_upgrade_from_version_1(tmp_path: Path) -> None:
    data = tmp_path / "v1"
    version_1_database(data, tmp_path)
    probe = Store(data, migrate=False)
    assert probe.schema_version() == 1 and "runtime_checks" not in probe.table_names()
    probe.close()
    store = Store(data)
    try:
        assert [m["name"] for m in store.applied_migrations()] == ["0001-initial-schema.sql", "0002-runtime-checks.sql"]
        assert "runtime_checks" in store.table_names()
        assert store.claim_runtime("claude", "checking", "operator", time.time() + 60)   # F8 crashed here
        assert store.runtime_check("claude")["contract_state"] == "unchecked"  # type: ignore[index]
        assert store.api_key("0000aaaa") is not None
        (backup,) = (data / "backups").glob("gateway-pre-migrate-0001-*.db")
        old = sqlite3.connect(backup)
        assert old.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 1
        old.close()
    finally:
        store.close()


def test_upgrade_from_version_1_with_runtime_checks(tmp_path: Path) -> None:
    """Version 1 that already has the table (the edited 0001 of commit dca1d6b, or the F8 hand workaround)."""
    data = tmp_path / "v1"
    version_1_database(data, tmp_path)
    ddl = migration_files()[1][2]
    db = sqlite3.connect(data / "gateway.db")
    db.executescript(ddl + "INSERT INTO runtime_checks (runtime, contract_state, updated_at) VALUES ('codex', 'ok', 0);")
    db.close()
    store = Store(data)
    try:
        assert store.schema_version() == 2
        assert store.runtime_check("codex")["contract_state"] == "ok"  # type: ignore[index]
        assert store.claim_runtime("codex", "updating", "operator", time.time() + 60)
    finally:
        store.close()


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


def test_legacy_database_refused_unchanged(tmp_path: Path) -> None:
    data = tmp_path / "old"
    data.mkdir()
    db = sqlite3.connect(data / "gateway.db")
    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
               "applied_at REAL NOT NULL)")
    for version, name in enumerate(["0001-init.sql", "0002-audit-append-only.sql"], start=1):
        db.execute("INSERT INTO schema_migrations VALUES (?, ?, 0)", (version, name))
    db.commit()
    db.close()
    before = (data / "gateway.db").read_bytes()
    with pytest.raises(LegacyDatabase, match="does not open a 0.x database"):
        Store(data)
    assert (data / "gateway.db").read_bytes() == before
    assert not (data / "backups").exists() or not any((data / "backups").iterdir())


def test_not_null_columns_and_simple_default(store: Store) -> None:
    for table, column in (("api_keys", "number"), ("jobs", "team_id"), ("jobs", "number"),
                          ("teams", "last_job_number")):
        info = {r["name"]: r for r in store._q(f"PRAGMA table_info({table})")}
        assert info[column]["notnull"] == 1, (table, column)
    store.db.execute("INSERT INTO api_keys (key_id, name, principal, scopes, sha256, created_at, number) "
                     "VALUES ('0000eeee', 'e', 'owner', 'read', ?, 0, 9)", ("e" * 64,))
    assert store.api_key("0000eeee")["tool_set"] == "simple"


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


def test_key_numbers_tool_set_and_peers(store: Store) -> None:
    assert store.create_api_key(key_id="0000aaaa", name="a", principal="owner", scopes="read run",
                                sha256="a" * 64) == 1
    assert store.create_api_key(key_id="0000bbbb", name="b", principal="owner", scopes="read run",
                                sha256="b" * 64, tool_set="full", peers=False) == 2
    store.revoke_api_key("0000bbbb")
    assert store.create_api_key(key_id="0000cccc", name="c", principal="owner", scopes="read",
                                sha256="c" * 64) == 3
    rows = {r["key_id"]: r for r in store.list_api_keys(include_revoked=True)}
    assert (rows["0000aaaa"]["tool_set"], rows["0000aaaa"]["peers"]) == ("simple", 1)
    assert (rows["0000bbbb"]["tool_set"], rows["0000bbbb"]["peers"], rows["0000bbbb"]["number"]) == ("full", 0, 2)
    with pytest.raises(ValueError):
        store.create_api_key(key_id="0000dddd", name="d", principal="owner", scopes="read", sha256="d" * 64,
                             tool_set="wide")


def team_job(jid: str, now: float, team_id: int | None = None) -> dict:
    row = {"id": jid, "session": "ses_1", "principal": "owner", "text": "t", "state": "queued", "questions": [],
           "root_job": jid, "started_by": None, "timeout_s": 60, "budget_s": 60, "usage": {}, "created_at": now}
    if team_id is not None:
        row["team_id"] = team_id
    return row


def test_teams_and_job_numbers(store: Store) -> None:
    now = time.time()
    store.create_api_key(key_id="0000aaaa", name="a", principal="owner", scopes="read run", sha256="a" * 64)
    store.create_session({"id": "ses_1", "principal": "owner", "name": "s1", "runtime": "fake", "model": "m",
                          "effort": None, "cwd": "/work/x", "vendor_id": None, "root_job": None,
                          "caller_label": None, "archived": 0, "last_activity": now, "created_at": now})
    first = team_job("job_0000000000000001", now)
    store.create_job(first, new_team_key="0000aaaa")
    second = team_job("job_0000000000000002", now + 1)
    store.create_job(second, new_team_key="0000aaaa")
    assert (first["number"], second["number"]) == (1, 1)
    assert store.team(first["team_id"])["label"] == "1.1" and store.team(second["team_id"])["label"] == "1.2"
    third = team_job("job_0000000000000003", now + 2, first["team_id"])
    third["started_by"] = first["id"]
    store.create_job(third)
    assert third["number"] == 2
    assert [j["id"] for j in store.jobs_of_team(first["team_id"])] == [first["id"], third["id"]]
    assert store.active_in_team(first["team_id"]) == 2 and store.peers_since(first["team_id"], now) == 1
    assert store.team_by_label("0000aaaa", "1.2")["id"] == second["team_id"]
    assert store.team_by_label("0000aaaa", "2.1") is None and store.team_by_label("0000aaaa", "x") is None
    assert [t["label"] for t in store.teams_of_key("0000aaaa")] == ["1.2", "1.1"]
    assert [j["id"] for j in store.descendants(first["id"])] == [third["id"]]
    with pytest.raises(ValueError):
        store.create_job(team_job("job_0000000000000009", now + 3))       # every job needs a team


def test_job_numbers_never_reused(store: Store) -> None:
    now = time.time()
    store.create_api_key(key_id="0000aaaa", name="a", principal="owner", scopes="read run", sha256="a" * 64)
    for sid in ("ses_1", "ses_2"):
        store.create_session({"id": sid, "principal": "owner", "name": sid, "runtime": "fake", "model": "m",
                              "effort": None, "cwd": "/work/x", "vendor_id": None, "root_job": None,
                              "caller_label": None, "archived": 0, "last_activity": now, "created_at": now})
    first = team_job("job_0000000000000001", now)
    store.create_job(first, new_team_key="0000aaaa")
    second = team_job("job_0000000000000002", now, first["team_id"])
    second["session"] = "ses_2"
    store.create_job(second)
    assert second["number"] == 2
    store.delete_session("ses_2")                        # the newest job row is gone
    third = team_job("job_0000000000000003", now, first["team_id"])
    seen: list[int] = []
    store.create_job(third, hook=lambda db: seen.append(1))
    assert third["number"] == 3 and seen == [1]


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
    if store.api_key("0000ffff") is None:
        store.create_api_key(key_id="0000ffff", name="f", principal="owner", scopes="read run", sha256="f" * 64)
    if store.session("ses_1") is None:
        store.create_session({"id": "ses_1", "principal": "owner", "name": "s1", "runtime": "fake", "model": "m",
                              "effort": None, "cwd": "/work/x", "vendor_id": None, "root_job": None,
                              "caller_label": None, "archived": 0, "last_activity": now, "created_at": now})
    store.create_job({"id": jid, "session": "ses_1", "principal": "owner", "text": "t", "state": state,
                      "questions": [], "root_job": jid, "started_by": None,
                      "timeout_s": 60, "budget_s": 60, "usage": {}, "created_at": now, "pgid": pgid,
                      "pgid_boot": boot}, new_team_key="0000ffff")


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


def test_runtime_checks_claim_and_record(store: Store) -> None:
    """Contract 0301 version 7: one row per runtime; an activity is claimed only when free or expired."""
    now = time.time()
    assert store.claim_runtime("claude", "updating", "operator", now + 60)
    assert not store.claim_runtime("claude", "checking", "gateway", now + 60)
    store.set_runtime_activity("claude", "stopping", now + 60)
    assert store.runtime_check("claude")["activity"] == "stopping"  # type: ignore[index]
    store.set_runtime_activity("claude", None)
    assert store.claim_runtime("claude", "checking", "gateway", now - 1)          # an expired claim ...
    assert store.claim_runtime("claude", "updating", "operator", now + 60)        # ... is taken over
    store.record_runtime_check("claude", passed=False, cli_version="2.1.0", reason="isolation: x",
                               steps=[{"step": "isolation", "passed": False, "detail": "x"}])
    row = store.runtime_check("claude")
    assert row is not None and row["contract_state"] == "failed" and row["steps"][0]["step"] == "isolation"
    assert row["activity"] == "updating"                                          # recording keeps the claim
    assert store.running_jobs_of_runtime("claude") == []
