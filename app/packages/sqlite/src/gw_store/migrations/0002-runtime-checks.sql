-- Contract 0301 version 7 (stack 0705-mcp-agent-gateway-py 1.0.0, ADR 0024): the runtime_checks table.
-- Forward-only: 0001-initial-schema.sql was already installed as version 1, so this table ships as its own file
-- and a 1.0.0 database at version 1 gets it on its next start (live run 9, finding F8). A shipped file is never
-- edited; add a new file instead (T0301-23 pins each file's sha256).
-- IF NOT EXISTS: a database made from the edited 0001 of commit dca1d6b, or one where the operator created the
-- table by hand as the F8 workaround, already has the table at version 1; this file then only records version 2.
-- Portable DDL, as in 0001: PostgreSQL also accepts CREATE TABLE IF NOT EXISTS and these CHECK constraints.

CREATE TABLE IF NOT EXISTS runtime_checks (
    runtime TEXT PRIMARY KEY,
    contract_state TEXT NOT NULL DEFAULT 'unchecked',
    checked_at REAL,
    cli_version TEXT,
    reason TEXT,
    steps TEXT NOT NULL DEFAULT '[]',
    activity TEXT,
    activity_by TEXT,
    activity_until REAL,
    updated_at REAL NOT NULL,
    CHECK (contract_state IN ('ok', 'failed', 'unchecked')),
    CHECK (activity IS NULL OR activity IN ('updating', 'stopping', 'checking')),
    CHECK (activity_by IS NULL OR activity_by IN ('gateway', 'operator'))
);
