-- Schema of contract 0301 version 5 (stack 0705-mcp-agent-gateway-py 1.0.0): the one migration of 1.0.0.
-- 1.0.0 starts from a new database; a 0.x database is refused before this file runs (ADR 0023).
-- Portable DDL: only types and constraints that PostgreSQL also accepts; no STRICT, no WITHOUT ROWID, no JSON
-- functions, no AUTOINCREMENT: an INTEGER PRIMARY KEY is SQLite's rowid alias. Timestamps are REAL Unix
-- seconds, booleans INTEGER 0 or 1, JSON TEXT. The two audit triggers at the end use SQLite trigger syntax; a
-- PostgreSQL module replaces them with trigger functions, and the portability check (T0301-14) skips them.

CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at REAL NOT NULL
);

CREATE TABLE principals (
    id TEXT PRIMARY KEY,
    label TEXT,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE api_keys (
    key_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    principal TEXT NOT NULL REFERENCES principals (id),
    scopes TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL,
    registration TEXT,
    tool_set TEXT NOT NULL DEFAULT 'simple',
    peers INTEGER NOT NULL DEFAULT 1,
    number INTEGER NOT NULL,
    CHECK (tool_set IN ('simple', 'full'))
);

CREATE INDEX api_keys_name ON api_keys (name);
CREATE UNIQUE INDEX api_keys_number ON api_keys (number);

-- One row per client session. The label `<api_keys.number>.<teams.number>` is built by the store layer.
-- `last_job_number` is the team's job counter: each new job takes the next value, so a number is never
-- reused, also after a job row is deleted with its session.
CREATE TABLE teams (
    id INTEGER PRIMARY KEY,
    principal TEXT NOT NULL REFERENCES principals (id),
    key_id TEXT NOT NULL REFERENCES api_keys (key_id),
    number INTEGER NOT NULL,
    last_job_number INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    UNIQUE (key_id, number)
);

CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    principal TEXT NOT NULL REFERENCES principals (id),
    name TEXT NOT NULL,
    runtime TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT,
    cwd TEXT NOT NULL,
    vendor_id TEXT,
    root_job TEXT,
    caller_label TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    last_activity REAL NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (principal, name)
);

CREATE INDEX sessions_cwd ON sessions (cwd);

CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    session TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    principal TEXT NOT NULL,
    text TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    answer TEXT,
    error_message TEXT,
    error_code TEXT,
    questions TEXT NOT NULL DEFAULT '[]',
    root_job TEXT NOT NULL,
    started_by TEXT REFERENCES jobs (id),
    team_id INTEGER NOT NULL REFERENCES teams (id),
    number INTEGER NOT NULL,
    timeout_s INTEGER NOT NULL,
    budget_s INTEGER,
    deadline_at REAL,
    pgid INTEGER,
    pgid_boot TEXT,
    usage TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    last_runtime_event_at REAL,
    CHECK (state IN ('queued', 'running', 'done', 'needs_input', 'failed', 'interrupted'))
);

CREATE INDEX jobs_session ON jobs (session);
CREATE INDEX jobs_root_job ON jobs (root_job);
CREATE INDEX jobs_started_by ON jobs (started_by);
CREATE INDEX jobs_state ON jobs (state);
CREATE INDEX jobs_team_id ON jobs (team_id);
CREATE UNIQUE INDEX jobs_team_number ON jobs (team_id, number);

CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    job TEXT NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    time REAL NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX events_job ON events (job);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    principal TEXT NOT NULL,
    revision TEXT NOT NULL,
    job TEXT NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    status_message TEXT,
    result TEXT,
    error TEXT,
    input_requests TEXT,
    answered_keys TEXT NOT NULL DEFAULT '[]',
    ttl_ms INTEGER NOT NULL,
    poll_interval_ms INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    CHECK (revision IN ('2026-07-28', '2025-11-25')),
    CHECK (status IN ('working', 'input_required', 'completed', 'failed', 'cancelled'))
);

CREATE INDEX tasks_job ON tasks (job);
CREATE INDEX tasks_principal ON tasks (principal);

CREATE TABLE capabilities (
    token_id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    job TEXT NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    principal TEXT NOT NULL,
    root_job TEXT NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL
);

CREATE INDEX capabilities_job ON capabilities (job);

CREATE TABLE audit (
    id INTEGER PRIMARY KEY,
    time REAL NOT NULL,
    correlation_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    principal TEXT,
    key_id TEXT,
    root_job TEXT,
    job TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    outcome TEXT NOT NULL,
    CHECK (actor IN ('client', 'worker', 'operator', 'gateway'))
);

CREATE INDEX audit_time ON audit (time);

CREATE TABLE control (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL
);

INSERT INTO principals (id, label, disabled, created_at) VALUES ('owner', 'Owner', 0, 0);

INSERT INTO control (key, value, updated_at) VALUES ('paused', '0', 0);

CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END;

CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END;
