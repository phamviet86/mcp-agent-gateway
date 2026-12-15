"""Store layer: the only code that issues SQL against the gateway database.

Contract: stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0301-relational-db.md

The class is synchronous and thread-safe (one connection guarded by a lock). The gateway calls it
through `asyncio.to_thread`, so a busy database blocks a worker thread, never the event loop.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import cache
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from gw_store.redact import redact

FINAL_STATES = ("done", "needs_input", "failed", "interrupted")
ACTIVE_STATES = ("queued", "running")
RESTART_CODE = "gateway_restart"
RESTART_MESSAGE = "the gateway stopped before the job finished"
PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = FULL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA busy_timeout = 5000",
)
MIGRATION_NAME = re.compile(r"^(\d{4})-([a-z0-9]+(?:-[a-z0-9]+)*)\.sql$")
AUDIT_DELETE_TRIGGER = (
    "CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit "
    "BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END"
)
JSON_COLUMNS = {"questions", "usage", "data", "result", "error", "input_requests", "answered_keys", "detail",
                "steps"}
TABLE_KEYS = {"principals": "id", "api_keys": "key_id", "sessions": "id", "jobs": "id", "tasks": "id",
              "capabilities": "token_id", "control": "key", "runtime_checks": "runtime"}
RUNTIME_ACTIVITIES = ("updating", "stopping", "checking")
MIN_SQLITE = (3, 38, 0)
BACKUP_KEEP = 7


class StoreBusy(Exception):
    """SQLITE_BUSY after the busy timeout; tools answer `conflict` with reason `database busy`."""


class MigrationError(Exception):
    """A migration failed or the database is newer than the code; the gateway exits with code 1."""


class LegacyDatabase(MigrationError):
    """The database was made by a 0.x gateway; 1.0.0 refuses it before anything else (contract 0301 v5)."""


class IntegrityFailure(Exception):
    """`PRAGMA quick_check` did not return `ok`; the gateway exits with code 1."""


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def split_statements(sql: str) -> list[str]:
    """Split a migration file into statements, keeping trigger bodies whole."""
    statements: list[str] = []
    buffer = ""
    for line in sql.splitlines(keepends=True):
        if not buffer and line.strip().startswith("--"):
            continue
        buffer += line
        if sqlite3.complete_statement(buffer):
            text = buffer.strip()
            if text and text != ";":
                statements.append(text)
            buffer = ""
    if buffer.strip():
        statements.append(buffer.strip())
    return statements


def migration_files(directory: Path | None = None) -> list[tuple[int, str, str]]:
    """Return (version, file name, sql) per migration file, in order; raise on a gap or a bad name."""
    if directory is None:
        root = resources.files("gw_store") / "migrations"
        files = [(f.name, f.read_text(encoding="utf-8")) for f in root.iterdir() if f.name.endswith(".sql")]
    else:
        files = [(p.name, p.read_text(encoding="utf-8")) for p in Path(directory).glob("*.sql")]
    out: list[tuple[int, str, str]] = []
    for filename, sql in files:
        match = MIGRATION_NAME.match(filename)
        if not match:
            raise MigrationError(f"bad migration file name: {filename}")
        out.append((int(match[1]), filename, sql))
    out.sort()
    for index, (version, filename, _) in enumerate(out, start=1):
        if version != index:
            raise MigrationError(f"migration numbering gap at {filename}")
    return out


def _like_prefix(path: str) -> str:
    """A LIKE pattern for every path below `path`, with `%`, `_`, and the escape character escaped."""
    escaped = path.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "/%"


def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in JSON_COLUMNS & out.keys():
        if isinstance(out[key], str):
            try:
                out[key] = json.loads(out[key])
            except ValueError:
                pass
    return out


def _encode(key: str, value: Any) -> Any:
    if key in JSON_COLUMNS and value is not None and not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return value


@cache
def current_boot_id() -> str | None:
    """An id of the current host boot, or None when this platform gives none.

    Linux: `/proc/sys/kernel/random/boot_id`. macOS: the output of `sysctl -n kern.boottime`. A recorded
    `pgid` is trusted only when its `pgid_boot` equals this value, because a reboot reuses process ids.
    """
    if sys.platform.startswith("linux"):
        try:
            value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        except OSError:
            return None
        return value or None
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                                  timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        value = proc.stdout.strip()
        return value if proc.returncode == 0 and value else None
    return None


def pgid_alive(pgid: int | None) -> bool:
    if not pgid or pgid <= 1:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Store:
    """Synchronous repository over one SQLite file at `<data_dir>/gateway.db`."""

    def __init__(self, data_dir: str | os.PathLike[str], *, clock: Callable[[], float] = time.time,
                 migrations_dir: Path | None = None, migrate: bool = True, check: bool = True) -> None:
        if sqlite3.sqlite_version_info < MIN_SQLITE:
            raise MigrationError(f"SQLite {sqlite3.sqlite_version} is older than 3.38")
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
        self.path = self.data_dir / "gateway.db"
        self.backup_dir = self.data_dir / "backups"
        self.clock = clock
        self.boot_id = current_boot_id()
        self.lock = threading.RLock()
        existed = self.path.exists()
        if existed and migrate:
            self.refuse_legacy(migration_files(migrations_dir))   # before any pragma or write touches the file
        old_umask = os.umask(0o077)
        try:
            self.db = self._connect()
        finally:
            os.umask(old_umask)
        if not existed or self.path.stat().st_mode & 0o077:
            os.chmod(self.path, 0o600)
        if check and existed:
            result = self.quick_check()
            if result != "ok":
                self.db.close()
                raise IntegrityFailure(f"PRAGMA quick_check returned {result}")
        if migrate:
            self.migrate(migrations_dir)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, autocommit=True, timeout=5.0, check_same_thread=False)
        db.row_factory = sqlite3.Row
        for pragma in PRAGMAS:
            value = db.execute(pragma).fetchone()
            if pragma.startswith("PRAGMA journal_mode") and (value is None or str(value[0]).lower() != "wal"):
                raise MigrationError(f"journal_mode is {value[0] if value else None}, not wal")
        return db

    # ---- connection, transactions, health -------------------------------------------------

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def pragmas(self) -> dict[str, Any]:
        with self.lock:
            return {name: self.db.execute(f"PRAGMA {name}").fetchone()[0]
                    for name in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout")}

    def quick_check(self) -> str:
        with self.lock:
            return str(self.db.execute("PRAGMA quick_check").fetchone()[0])

    def ping(self) -> bool:
        """`SELECT 1` on the open connection, and the file still readable and writable by this user."""
        if not os.access(self.path, os.R_OK | os.W_OK):
            return False
        with self.lock:
            return bool(self.db.execute("SELECT 1").fetchone()[0] == 1)

    @staticmethod
    def _busy(exc: sqlite3.OperationalError) -> bool:
        text = str(exc).lower()
        return "locked" in text or "busy" in text

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            try:
                self.db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if self._busy(exc):
                    raise StoreBusy("database busy") from exc
                raise
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            else:
                try:
                    self.db.execute("COMMIT")
                except sqlite3.OperationalError as exc:
                    self.db.execute("ROLLBACK")
                    if self._busy(exc):
                        raise StoreBusy("database busy") from exc
                    raise

    def _q(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.lock:
            try:
                rows = self.db.execute(sql, params).fetchall()
            except sqlite3.OperationalError as exc:
                if self._busy(exc):
                    raise StoreBusy("database busy") from exc
                raise
        return [d for d in (_decode(r) for r in rows) if d is not None]

    def _one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        rows = self._q(sql, params)
        return rows[0] if rows else None

    # ---- migrations -----------------------------------------------------------------------

    def schema_version(self) -> int:
        with self.lock:
            exists = self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'").fetchone()
            if not exists:
                return 0
            return int(self.db.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0])

    def applied_migrations(self) -> list[dict[str, Any]]:
        return self._q("SELECT version, name, applied_at FROM schema_migrations ORDER BY version")

    def refuse_legacy(self, files: list[tuple[int, str, str]]) -> None:
        """Raise `LegacyDatabase` when an applied version names a file other than the shipped one (a 0.x database).

        Reads through a separate read-only connection before the store's own connection sets any pragma, so a
        refused file stays byte-identical: no backup, no migration (contract 0301, Migration rule).
        """
        if not self.path.exists():
            return
        probe = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            exists = probe.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'").fetchone()
            if not exists:
                return
            applied = {int(r[0]): str(r[1]) for r in
                       probe.execute("SELECT version, name FROM schema_migrations").fetchall()}
        finally:
            probe.close()
        shipped = {version: name for version, name, _ in files}
        if any(version in shipped and shipped[version] != name for version, name in applied.items()):
            raise LegacyDatabase(f"{self.path} was made by a 0.x gateway and 1.0.0 does not open a 0.x database; "
                                 "leave data_dir at its default or name a new empty folder")

    def migrate(self, directory: Path | None = None) -> list[str]:
        """Apply pending files in order, each in its own BEGIN IMMEDIATE transaction."""
        files = migration_files(directory)
        newest = files[-1][0] if files else 0
        current = self.schema_version()
        if current > newest:
            raise MigrationError(f"database schema version {current} is newer than the newest migration "
                                 f"file version {newest}")
        pending = [f for f in files if f[0] > current]
        if pending and current > 0:
            self.backup(f"gateway-pre-migrate-{current:04d}-{int(time.time())}.db", rotate=False)
        applied: list[str] = []
        for version, filename, sql in pending:
            with self.lock:
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    for statement in split_statements(sql):
                        self.db.execute(statement)
                    self.db.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                                    (version, filename, self.clock()))
                except sqlite3.Error as exc:
                    self.db.execute("ROLLBACK")
                    raise MigrationError(f"migration {filename} failed: {exc}") from exc
                self.db.execute("COMMIT")
            applied.append(filename)
        return applied

    # ---- generic helpers ----------------------------------------------------------------------

    def get(self, table: str, key: str) -> dict[str, Any] | None:
        return self._one(f"SELECT * FROM {table} WHERE {TABLE_KEYS[table]} = ?", (key,))

    def update(self, table: str, key: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        values = [_encode(k, v) for k, v in fields.items()]
        with self.transaction() as db:
            db.execute(f"UPDATE {table} SET {cols} WHERE {TABLE_KEYS[table]} = ?", (*values, key))

    def _insert(self, db: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        db.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", [_encode(k, v) for k, v in row.items()])

    def insert_in(self, db: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
        """Insert a row on a connection inside an open transaction, such as the `create_job` hook."""
        self._insert(db, table, row)

    def insert(self, table: str, row: dict[str, Any]) -> None:
        with self.transaction() as db:
            self._insert(db, table, row)

    def table_names(self) -> list[str]:
        return [r["name"] for r in self._q("SELECT name FROM sqlite_master WHERE type = 'table' "
                                           "AND name NOT LIKE 'sqlite_%' ORDER BY name")]

    def columns(self, table: str) -> list[str]:
        return [r["name"] for r in self._q(f"PRAGMA table_info({table})")]

    def dump_all_text(self) -> str:
        """Every value of every table as one string, for secret scans in tests."""
        parts: list[str] = []
        for table in self.table_names():
            for row in self._q(f"SELECT * FROM {table}"):
                parts.append(json.dumps(row, default=str))
        return "\n".join(parts)

    # ---- principals ---------------------------------------------------------------------------

    def ensure_principal(self, principal: str, label: str | None = None) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO principals (id, label, disabled, created_at) VALUES (?, ?, 0, ?)",
                       (principal, label, self.clock()))

    def principal(self, principal: str) -> dict[str, Any] | None:
        return self.get("principals", principal)

    def set_principal_disabled(self, principal: str, disabled: bool) -> bool:
        with self.transaction() as db:
            cur = db.execute("UPDATE principals SET disabled = ? WHERE id = ?", (1 if disabled else 0, principal))
            if disabled and cur.rowcount:
                db.execute("UPDATE capabilities SET revoked_at = ? WHERE principal = ? AND revoked_at IS NULL",
                           (self.clock(), principal))
            return cur.rowcount > 0

    # ---- api keys -----------------------------------------------------------------------------

    def create_api_key(self, *, key_id: str, name: str, principal: str, scopes: str, sha256: str,
                       registration: str | None = None, tool_set: str = "simple", peers: bool = True) -> int | None:
        """Insert a key and give it the next client number; None when an active key already has that name.

        `registration` is `<client>:<server-name>` for a key that `gw-admin connect` created.
        `tool_set` is `simple` or `full` and `peers` the key's peers switch. The client number is
        the gateway's next number from 1, taken in the same transaction and never reused, also after a revoke.
        """
        if tool_set not in ("simple", "full"):
            raise ValueError(f"unknown tool set {tool_set!r}")
        with self.transaction() as db:
            taken = db.execute("SELECT 1 FROM api_keys WHERE name = ? AND revoked_at IS NULL", (name,)).fetchone()
            if taken:
                return None
            number = int(db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM api_keys").fetchone()[0])
            db.execute("INSERT OR IGNORE INTO principals (id, label, disabled, created_at) VALUES (?, NULL, 0, ?)",
                       (principal, self.clock()))
            self._insert(db, "api_keys", {"key_id": key_id, "name": name, "principal": principal, "scopes": scopes,
                                          "sha256": sha256, "created_at": self.clock(), "last_used_at": None,
                                          "revoked_at": None, "registration": registration, "tool_set": tool_set,
                                          "peers": 1 if peers else 0, "number": number})
        return number

    def api_key(self, key_id: str) -> dict[str, Any] | None:
        return self._one("SELECT k.*, p.disabled AS principal_disabled FROM api_keys k "
                         "JOIN principals p ON p.id = k.principal WHERE k.key_id = ?", (key_id,))

    def list_api_keys(self, include_revoked: bool = False) -> list[dict[str, Any]]:
        where = "" if include_revoked else "WHERE revoked_at IS NULL"
        return self._q(f"SELECT key_id, name, principal, scopes, number, tool_set, peers, registration, created_at, "
                       f"last_used_at, revoked_at FROM api_keys {where} ORDER BY number, created_at, key_id")

    def find_active_key(self, ref: str) -> dict[str, Any] | None:
        key_id = ref[4:] if ref.startswith("gwk_") else ref
        return self._one("SELECT * FROM api_keys WHERE revoked_at IS NULL AND (key_id = ? OR name = ?) "
                         "ORDER BY created_at LIMIT 1", (key_id, ref))

    def registered_keys(self, registration: str) -> list[dict[str, Any]]:
        """Active keys recorded for one `gw-admin connect` entry (`<client>:<server-name>`), oldest first."""
        return self._q("SELECT * FROM api_keys WHERE revoked_at IS NULL AND registration = ? "
                       "ORDER BY created_at, key_id", (registration,))

    def registration_names(self, client: str) -> list[str]:
        """Server names recorded for one client (`<client>:<server-name>`), revoked keys included, sorted."""
        rows = self._q("SELECT DISTINCT registration FROM api_keys WHERE registration LIKE ?", (f"{client}:%",))
        return sorted(str(r["registration"]).split(":", 1)[1] for r in rows)

    def revoke_api_key(self, key_id: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL",
                       (self.clock(), key_id))

    def touch_api_key(self, key_id: str, ts: float) -> None:
        with self.transaction() as db:
            db.execute("UPDATE api_keys SET last_used_at = ? WHERE key_id = ?", (ts, key_id))

    # ---- capabilities -------------------------------------------------------------------------

    def create_capability(self, *, token_id: str, sha256: str, job: str, principal: str, root_job: str,
                          expires_at: float) -> None:
        """Store a capability token's digest, bound to its job; the team comes from the job row."""
        self.insert("capabilities", {"token_id": token_id, "sha256": sha256, "job": job, "principal": principal,
                                     "root_job": root_job, "expires_at": expires_at, "revoked_at": None})

    def capability(self, token_id: str) -> dict[str, Any] | None:
        """The token row with `principal_disabled`, and its job's `team_id` and `team_label` (null outside a team)."""
        row = self._one("SELECT c.*, p.disabled AS principal_disabled, j.team_id AS team_id, "
                        "t.number AS team_number, k.number AS client_number FROM capabilities c "
                        "LEFT JOIN principals p ON p.id = c.principal LEFT JOIN jobs j ON j.id = c.job "
                        "LEFT JOIN teams t ON t.id = j.team_id LEFT JOIN api_keys k ON k.key_id = t.key_id "
                        "WHERE c.token_id = ?", (token_id,))
        if row is not None:
            ok = row["team_number"] is not None and row["client_number"] is not None
            row["team_label"] = f"{row['client_number']}.{row['team_number']}" if ok else None
        return row

    def revoke_capabilities(self, *, job: str | None = None, principal: str | None = None) -> int:
        sql = "UPDATE capabilities SET revoked_at = ? WHERE revoked_at IS NULL"
        params: list[Any] = [self.clock()]
        if job is not None:
            sql += " AND job = ?"
            params.append(job)
        if principal is not None:
            sql += " AND principal = ?"
            params.append(principal)
        with self.transaction() as db:
            return db.execute(sql, params).rowcount

    def set_capability_expiry(self, job: str, expires_at: float) -> None:
        with self.transaction() as db:
            db.execute("UPDATE capabilities SET expires_at = ? WHERE job = ?", (expires_at, job))

    # ---- sessions -----------------------------------------------------------------------------

    def create_session(self, row: dict[str, Any]) -> None:
        self.insert("sessions", row)

    def session(self, session_id: str) -> dict[str, Any] | None:
        return self.get("sessions", session_id)

    def session_by_name(self, principal: str, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM sessions WHERE principal = ? AND name = ?", (principal, name))

    def sessions(self, principal: str | None, archived: bool | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sessions WHERE 1 = 1"
        params: list[Any] = []
        if principal is not None:
            sql += " AND principal = ?"
            params.append(principal)
        if archived is not None:
            sql += " AND archived = ?"
            params.append(1 if archived else 0)
        return self._q(sql + " ORDER BY last_activity DESC, created_at DESC", params)

    def sessions_using_cwd(self, cwd: str, exclude_session: str | None = None) -> list[dict[str, Any]]:
        return self._q("SELECT DISTINCT s.* FROM sessions s JOIN jobs j ON j.session = s.id "
                       "WHERE s.cwd = ? AND j.state IN ('queued', 'running') AND s.id IS NOT ?",
                       (cwd, exclude_session))

    def delete_session(self, session_id: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE jobs SET started_by = NULL WHERE started_by IN "
                       "(SELECT id FROM jobs WHERE session = ?)", (session_id,))
            db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    # ---- jobs ---------------------------------------------------------------------------------

    def create_job(self, job: dict[str, Any], *, session: dict[str, Any] | None = None,
                   task: dict[str, Any] | None = None, new_team_key: str | None = None,
                   hook: Callable[[sqlite3.Connection], None] | None = None) -> None:
        """Insert a job with its team and job number, optionally its new session and task, in one transaction.

        `new_team_key` opens a new team for that client key: the team row and its number (the key's next, from 1)
        are created here, so two calls cannot take one number. Otherwise `job["team_id"]` names the team; every
        job belongs to one. The job takes the next value of the team's counter `teams.last_job_number`, so a
        number is never reused, also after a job row is deleted. Both values are written back into `job`.
        `hook` runs last inside the same transaction with its connection (the engine's `in_transaction`).
        """
        with self.transaction() as db:
            if new_team_key is not None:
                job["team_id"] = self._open_team(db, job["principal"], new_team_key, job["created_at"])
            if job.get("team_id") is None:
                raise ValueError("every job belongs to a team: give team_id or new_team_key")
            row = db.execute("UPDATE teams SET last_job_number = last_job_number + 1 WHERE id = ? "
                             "RETURNING last_job_number", (job["team_id"],)).fetchone()
            if row is None:
                raise ValueError(f"no team {job['team_id']}")
            job["number"] = int(row[0])
            if session is not None:
                self._insert(db, "sessions", session)
            self._insert(db, "jobs", job)
            if task is not None:
                self._insert(db, "tasks", task)
            if hook is not None:
                hook(db)
            db.execute("UPDATE sessions SET last_activity = ?, archived = 0 WHERE id = ?",
                       (job["created_at"], job["session"]))

    def job(self, job_id: str) -> dict[str, Any] | None:
        return self.get("jobs", job_id)

    def jobs_of_session(self, session_id: str) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM jobs WHERE session = ? ORDER BY created_at, rowid", (session_id,))

    def jobs_in_state(self, *states: str) -> list[dict[str, Any]]:
        marks = ", ".join("?" for _ in states)
        return self._q(f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created_at, rowid", states)

    def tree_jobs(self, root_job: str) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM jobs WHERE root_job = ? ORDER BY created_at, rowid", (root_job,))

    def descendants(self, job_id: str) -> list[dict[str, Any]]:
        """Peers the job started, directly or through other peers (`started_by`, recursively)."""
        return self._q("WITH RECURSIVE d(id) AS (SELECT id FROM jobs WHERE started_by = ? "
                       "UNION SELECT j.id FROM jobs j JOIN d ON j.started_by = d.id) "
                       "SELECT jobs.* FROM jobs JOIN d ON jobs.id = d.id ORDER BY jobs.created_at", (job_id,))

    def started_by(self, job_id: str) -> list[dict[str, Any]]:
        """Peers the job started directly, oldest first."""
        return self._q("SELECT * FROM jobs WHERE started_by = ? ORDER BY created_at, rowid", (job_id,))

    # ---- teams --------------------------------------------------------------------------------

    @staticmethod
    def _open_team(db: sqlite3.Connection, principal: str, key_id: str, created_at: float) -> int:
        """Insert a team of `key_id` with the key's next number, from 1; return its id."""
        team_number = int(db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM teams WHERE key_id = ?",
                                     (key_id,)).fetchone()[0])
        cur = db.execute("INSERT INTO teams (principal, key_id, number, created_at) VALUES (?, ?, ?, ?)",
                         (principal, key_id, team_number, created_at))
        return int(cur.lastrowid or 0)

    def open_team(self, principal: str, key_id: str, created_at: float) -> int:
        """Open a team before its first job, so the engine knows its label (the team folder) first."""
        with self.transaction() as db:
            return self._open_team(db, principal, key_id, created_at)

    def team_by_numbers(self, client_number: int, team_number: int) -> dict[str, Any] | None:
        """The team labelled `<client_number>.<team_number>`, whichever key opened it."""
        row = self._one("SELECT t.*, k.number AS client_number FROM teams t JOIN api_keys k ON k.key_id = t.key_id "
                        "WHERE k.number = ? AND t.number = ?", (client_number, team_number))
        if row is not None:
            row["label"] = f"{client_number}.{team_number}"
        return row

    def team_activity(self, team_id: int, cwd: str) -> tuple[int, float]:
        """(queued plus running jobs, newest activity) of a team and of the sessions working in `cwd`.

        The newest activity is the latest of the team's creation, its jobs' timestamps, and the `last_activity`
        of every session whose cwd is `cwd` or a folder below it.
        """
        team = self._one("SELECT created_at FROM teams WHERE id = ?", (team_id,))
        jobs = self._one("SELECT COUNT(CASE WHEN state IN ('queued', 'running') THEN 1 END) AS active, "
                         "MAX(MAX(created_at, COALESCE(started_at, 0), COALESCE(finished_at, 0), "
                         "COALESCE(last_runtime_event_at, 0))) AS last FROM jobs WHERE team_id = ?", (team_id,))
        sessions = self._one("SELECT MAX(last_activity) AS last FROM sessions WHERE cwd = ? OR cwd LIKE ? ESCAPE '\\'",
                             (cwd, _like_prefix(cwd)))
        stamps = [float(v) for v in ((team or {}).get("created_at"), (jobs or {}).get("last"),
                                     (sessions or {}).get("last")) if v is not None]
        return int((jobs or {}).get("active") or 0), max(stamps, default=0.0)

    def team_current_cwd(self, team_id: int) -> str | None:
        """The team's current folder: the cwd of the newest session that the team's client opened.

        Sessions count by their creation, through their client jobs (no `started_by`); peers' sessions do not
        count. None for a team without such a session.
        """
        row = self._one("SELECT s.cwd FROM sessions s JOIN jobs j ON j.session = s.id WHERE j.team_id = ? "
                        "AND j.started_by IS NULL ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1", (team_id,))
        return str(row["cwd"]) if row else None

    def archive_sessions_under(self, cwd: str) -> list[str]:
        """Archive every session whose cwd is `cwd` or a folder below it; return their ids."""
        with self.transaction() as db:
            rows = db.execute("UPDATE sessions SET archived = 1 WHERE archived = 0 AND (cwd = ? OR cwd LIKE ? "
                              "ESCAPE '\\') RETURNING id", (cwd, _like_prefix(cwd))).fetchall()
        return [str(r[0]) for r in rows]

    def team(self, team_id: int) -> dict[str, Any] | None:
        """The team row with its client number and its label `<client>.<team>`."""
        row = self._one("SELECT t.*, k.number AS client_number, k.peers AS key_peers FROM teams t "
                        "JOIN api_keys k ON k.key_id = t.key_id WHERE t.id = ?", (team_id,))
        if row is not None:
            row["label"] = f"{row['client_number']}.{row['number']}"
        return row

    def team_by_label(self, key_id: str, label: str) -> dict[str, Any] | None:
        """The team of this key whose label is `label`; None when the label is malformed or names another key."""
        match = re.fullmatch(r"([1-9]\d*)\.([1-9]\d*)", label)
        if not match:
            return None
        row = self._one("SELECT t.*, k.number AS client_number FROM teams t JOIN api_keys k ON k.key_id = t.key_id "
                        "WHERE t.key_id = ? AND k.number = ? AND t.number = ?",
                        (key_id, int(match[1]), int(match[2])))
        if row is not None:
            row["label"] = label
        return row

    def teams_of_key(self, key_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Teams the key opened, newest first, each with its label."""
        rows = self._q("SELECT t.*, k.number AS client_number FROM teams t JOIN api_keys k ON k.key_id = t.key_id "
                       "WHERE t.key_id = ? ORDER BY t.number DESC LIMIT ?", (key_id, limit))
        for row in rows:
            row["label"] = f"{row['client_number']}.{row['number']}"
        return rows

    def session_team(self, session_id: str) -> int | None:
        """The team of the session's newest job that has one; None for a session with no team job."""
        rows = self._q("SELECT team_id FROM jobs WHERE session = ? AND team_id IS NOT NULL "
                       "ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,))
        return int(rows[0]["team_id"]) if rows else None

    def jobs_of_team(self, team_id: int) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM jobs WHERE team_id = ? ORDER BY number", (team_id,))

    def active_in_team(self, team_id: int) -> int:
        """Queued and running jobs of the team, client jobs included (`concurrent_per_team`)."""
        rows = self._q("SELECT COUNT(*) AS n FROM jobs WHERE team_id = ? AND state IN ('queued', 'running')",
                       (team_id,))
        return int(rows[0]["n"])

    def peers_since(self, team_id: int, since: float) -> int:
        """Peer jobs created in the team since `since` (`peer_jobs_per_hour`); client jobs do not count."""
        rows = self._q("SELECT COUNT(*) AS n FROM jobs WHERE team_id = ? AND started_by IS NOT NULL "
                       "AND created_at > ?", (team_id, since))
        return int(rows[0]["n"])

    def update_job(self, job_id: str, **fields: Any) -> None:
        self.update("jobs", job_id, **fields)

    # ---- recorded process groups ---------------------------------------------------------------

    def record_pgid(self, job_id: str, pgid: int | None) -> None:
        """Store the job's process group id with the current boot id (None when the platform gives none)."""
        self.update("jobs", job_id, pgid=pgid or None, pgid_boot=self.boot_id if pgid else None)

    def clear_pgid(self, job_id: str) -> None:
        """Forget the job's process group once it is confirmed gone."""
        self.update("jobs", job_id, pgid=None, pgid_boot=None)

    def recorded_group(self, job: dict[str, Any]) -> int | None:
        """The job's pgid when it was recorded during this boot; None when absent, stale, or of unknown boot."""
        pgid = job.get("pgid")
        if not pgid or self.boot_id is None or job.get("pgid_boot") != self.boot_id:
            return None
        return int(pgid)

    def recorded_group_alive(self, job: dict[str, Any]) -> bool:
        """True when the job's group was recorded during this boot and still exists."""
        return pgid_alive(self.recorded_group(job))

    def finished_jobs_with_pgid(self, principal: str) -> list[dict[str, Any]]:
        """Jobs of the principal, not running, whose process group was recorded during this boot."""
        if self.boot_id is None:
            return []
        return self._q("SELECT * FROM jobs WHERE principal = ? AND state != 'running' AND pgid IS NOT NULL "
                       "AND pgid_boot = ?", (principal, self.boot_id))

    # ---- events -------------------------------------------------------------------------------

    def add_event(self, job: str, kind: str, data: dict[str, Any] | None = None, ts: float | None = None) -> int:
        with self.transaction() as db:
            cur = db.execute("INSERT INTO events (job, time, kind, data) VALUES (?, ?, ?, ?)",
                             (job, ts if ts is not None else self.clock(), kind,
                              json.dumps(redact(data or {}), ensure_ascii=False)))
            return int(cur.lastrowid or 0)

    def events(self, session_id: str, *, since: int | None, limit: int, job: str | None = None
               ) -> tuple[list[dict[str, Any]], bool]:
        params: list[Any] = [session_id]
        where = "j.session = ?"
        if job is not None:
            where += " AND e.job = ?"
            params.append(job)
        if since is not None:
            rows = self._q(f"SELECT e.* FROM events e JOIN jobs j ON j.id = e.job WHERE {where} AND e.id > ? "
                           f"ORDER BY e.id LIMIT ?", (*params, since, limit + 1))
            more = len(rows) > limit
            return rows[:limit], more
        rows = self._q(f"SELECT e.* FROM events e JOIN jobs j ON j.id = e.job WHERE {where} "
                       f"ORDER BY e.id DESC LIMIT ?", (*params, limit))
        rows.reverse()
        return rows, False

    # ---- tasks --------------------------------------------------------------------------------

    def task(self, task_id: str) -> dict[str, Any] | None:
        return self.get("tasks", task_id)

    def tasks_of_job(self, job_id: str) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM tasks WHERE job = ?", (job_id,))

    def tasks_of_principal(self, principal: str, revision: str | None = None) -> list[dict[str, Any]]:
        if revision:
            return self._q("SELECT * FROM tasks WHERE principal = ? AND revision = ? ORDER BY created_at",
                           (principal, revision))
        return self._q("SELECT * FROM tasks WHERE principal = ? ORDER BY created_at", (principal,))

    def update_task(self, task_id: str, **fields: Any) -> None:
        fields.setdefault("updated_at", self.clock())
        self.update("tasks", task_id, **fields)

    # ---- audit --------------------------------------------------------------------------------

    def audit(self, *, correlation_id: str, actor: str, action: str, outcome: str, principal: str | None = None,
              key_id: str | None = None, root_job: str | None = None, job: str | None = None,
              target: str | None = None, detail: dict[str, Any] | None = None) -> None:
        self.insert("audit", {"time": self.clock(), "correlation_id": correlation_id, "actor": actor,
                              "principal": principal, "key_id": key_id, "root_job": root_job, "job": job,
                              "action": action, "target": target, "detail": redact(detail or {}),
                              "outcome": outcome})

    def audit_rows(self) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM audit ORDER BY id")

    # ---- control ------------------------------------------------------------------------------

    def control(self, key: str) -> str | None:
        row = self.get("control", key)
        return None if row is None else str(row["value"])

    def set_control(self, key: str, value: str) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO control (key, value, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                       (key, value, self.clock()))

    # ---- runtime checks (contract 0301 version 7) ----------------------------------------------

    def runtime_check(self, runtime: str) -> dict[str, Any] | None:
        return self.get("runtime_checks", runtime)

    def runtime_checks(self) -> list[dict[str, Any]]:
        return self._q("SELECT * FROM runtime_checks ORDER BY runtime")

    def _ensure_runtime_row(self, db: sqlite3.Connection, runtime: str, now: float) -> None:
        db.execute("INSERT INTO runtime_checks (runtime, updated_at) VALUES (?, ?) ON CONFLICT (runtime) DO NOTHING",
                   (runtime, now))

    def record_runtime_check(self, runtime: str, *, passed: bool, cli_version: str | None, reason: str | None,
                             steps: list[dict[str, Any]]) -> None:
        """Store one contract check result; the activity columns stay as they are."""
        now = self.clock()
        with self.transaction() as db:
            self._ensure_runtime_row(db, runtime, now)
            db.execute("UPDATE runtime_checks SET contract_state = ?, checked_at = ?, cli_version = ?, reason = ?, "
                       "steps = ?, updated_at = ? WHERE runtime = ?",
                       ("ok" if passed else "failed", now, cli_version, reason or None, _encode("steps", steps),
                        now, runtime))

    def claim_runtime(self, runtime: str, activity: str, by: str, until: float) -> bool:
        """Set the runtime's activity when it has none or the last one expired; False when another holds it."""
        if activity not in RUNTIME_ACTIVITIES:
            raise ValueError(f"activity must be one of {', '.join(RUNTIME_ACTIVITIES)}")
        now = self.clock()
        with self.transaction() as db:
            self._ensure_runtime_row(db, runtime, now)
            cur = db.execute("UPDATE runtime_checks SET activity = ?, activity_by = ?, activity_until = ?, "
                             "updated_at = ? WHERE runtime = ? AND (activity IS NULL OR activity_until < ?)",
                             (activity, by, until, now, runtime, now))
            return cur.rowcount == 1

    def set_runtime_activity(self, runtime: str, activity: str | None, until: float | None = None) -> None:
        """Change or clear the activity of a runtime whose activity this process already holds."""
        if activity is not None and activity not in RUNTIME_ACTIVITIES:
            raise ValueError(f"activity must be one of {', '.join(RUNTIME_ACTIVITIES)}")
        now = self.clock()
        with self.transaction() as db:
            self._ensure_runtime_row(db, runtime, now)
            if activity is None:
                db.execute("UPDATE runtime_checks SET activity = NULL, activity_by = NULL, activity_until = NULL, "
                           "updated_at = ? WHERE runtime = ?", (now, runtime))
            else:
                db.execute("UPDATE runtime_checks SET activity = ?, activity_until = ?, updated_at = ? "
                           "WHERE runtime = ?", (activity, until, now, runtime))

    def running_jobs_of_runtime(self, runtime: str) -> list[dict[str, Any]]:
        return self._q("SELECT jobs.* FROM jobs JOIN sessions ON sessions.id = jobs.session "
                       "WHERE jobs.state = 'running' AND sessions.runtime = ? ORDER BY jobs.created_at", (runtime,))

    # ---- restart, retention, backup -----------------------------------------------------------

    def recover_after_restart(self, task_status: Callable[[str, str], str] | None = None) -> list[dict[str, Any]]:
        """Fail queued and running jobs, finalize their tasks, revoke idle capabilities, SIGTERM live groups.

        Only a group recorded during this boot is signalled. A pgid from another known boot is cleared, since
        that group ended with the reboot; a pgid of unknown boot is kept but never signalled.
        """
        ts = self.clock()
        with self.transaction() as db:
            if self.boot_id is not None:
                db.execute("UPDATE jobs SET pgid = NULL, pgid_boot = NULL WHERE pgid IS NOT NULL "
                           "AND pgid_boot IS NOT NULL AND pgid_boot != ?", (self.boot_id,))
            rows = [dict(r) for r in db.execute(
                "SELECT id, pgid, pgid_boot, state FROM jobs WHERE state IN ('queued', 'running')").fetchall()]
            for row in rows:
                db.execute("UPDATE jobs SET state = 'failed', error_code = ?, error_message = ?, finished_at = ? "
                           "WHERE id = ?", (RESTART_CODE, RESTART_MESSAGE, ts, row["id"]))
                for task in db.execute("SELECT id, revision FROM tasks WHERE job = ? AND status IN "
                                       "('working', 'input_required')", (row["id"],)).fetchall():
                    status = task_status(task["revision"], "failed") if task_status else "failed"
                    db.execute("UPDATE tasks SET status = ?, status_message = ?, updated_at = ? WHERE id = ?",
                               (status, RESTART_MESSAGE, ts, task["id"]))
            db.execute("UPDATE capabilities SET revoked_at = ? WHERE revoked_at IS NULL AND job NOT IN "
                       "(SELECT id FROM jobs WHERE state = 'running')", (ts,))
        for row in rows:
            pgid = self.recorded_group(row)
            if pgid is None:
                continue
            if not pgid_alive(pgid):
                self.clear_pgid(row["id"])
                continue
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                self.clear_pgid(row["id"])
            except PermissionError:
                pass
        return rows

    def cleanup(self, ttl_s: int, audit_retention_days: int) -> dict[str, int]:
        """Hourly retention: old tasks and finished jobs past `ttl_s`, audit rows past the retention."""
        ts = self.clock()
        job_cut = ts - ttl_s
        audit_cut = ts - audit_retention_days * 86400
        with self.transaction() as db:
            tasks = db.execute("DELETE FROM tasks WHERE updated_at < ?", (job_cut,)).rowcount
            db.execute("DELETE FROM capabilities WHERE job IN (SELECT id FROM jobs WHERE finished_at < ? "
                       "AND state IN ('done', 'needs_input', 'failed', 'interrupted'))", (job_cut,))
            db.execute("UPDATE jobs SET started_by = NULL WHERE started_by IN (SELECT id FROM jobs "
                       "WHERE finished_at < ? AND state IN ('done', 'needs_input', 'failed', 'interrupted'))",
                       (job_cut,))
            jobs = db.execute("DELETE FROM jobs WHERE finished_at < ? AND state IN "
                              "('done', 'needs_input', 'failed', 'interrupted')", (job_cut,)).rowcount
            db.execute("DROP TRIGGER IF EXISTS audit_no_delete")
            audits = db.execute("DELETE FROM audit WHERE time < ?", (audit_cut,)).rowcount
            db.execute(AUDIT_DELETE_TRIGGER)
        return {"tasks": tasks, "jobs": jobs, "audit": audits}

    def backup(self, name: str | None = None, *, rotate: bool = True) -> Path:
        """`VACUUM INTO` a `.tmp` file, rename it, and keep the newest 7 daily copies."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.backup_dir, 0o700)
        name = name or f"gateway-{datetime.fromtimestamp(self.clock(), UTC).strftime('%Y%m%d')}.db"
        final = self.backup_dir / name
        tmp = self.backup_dir / (name + ".tmp")
        tmp.unlink(missing_ok=True)
        with self.lock:
            self.db.execute("VACUUM INTO ?", (str(tmp),))
        os.chmod(tmp, 0o600)
        os.replace(tmp, final)
        if rotate:
            daily = sorted(p for p in self.backup_dir.glob("gateway-*.db") if re.fullmatch(r"gateway-\d{8}\.db", p.name))
            for old in daily[:-BACKUP_KEEP]:
                old.unlink(missing_ok=True)
        return final
