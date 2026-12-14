-- Record the `gw-admin register` entry each client key was created for (contract 0301, table api_keys,
-- column registration). The value is `<client>:<server-name>`, such as `codex:gateway`; keys made by
-- `gw-admin key create`, and keys made before this migration, keep registration NULL. A later registration
-- of the same client and server name revokes the active key recorded here once the client accepts the new key.

ALTER TABLE api_keys ADD COLUMN registration TEXT;
