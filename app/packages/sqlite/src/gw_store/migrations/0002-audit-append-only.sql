-- dialect: sqlite
-- Make the audit table append-only (contract 0301, table audit). Trigger bodies are
-- dialect-specific, so a PostgreSQL module replaces this file with its own trigger
-- functions; the portability check (T0301-14) skips files with this header.

CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END;

CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit is append-only');
END;
