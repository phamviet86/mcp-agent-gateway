# gateway-api-keys: client API keys and capability tokens of the 0705 gateway

Issues client keys `gwk_<key_id>_<secret>` and per-job capability tokens `gwc_<token_id>_<secret>`, stores only the SHA-256 of the secret, verifies the `Authorization: Bearer` header on every request, and limits failed attempts per key id.

Contract: [0401-authentication.md](../../../../stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0401-authentication.md), version 4 (stack 1.0.0). Module version 1.0.0, status in `module.yaml`. Python distribution `gw-auth`, package `gw_auth`; depends on `gw-store`.

## Files

| Path | Content |
| --- | --- |
| `src/gw_auth/keys.py` | Key format (8 hex id, 43-character `token_urlsafe(32)` secret), `generate()`, `parse()` with `split("_", 2)`, `digest()`, scope parsing. |
| `src/gw_auth/verifier.py` | `ApiKeyVerifier.verify()`: constant-time digest compare, revoked keys and disabled principals refused, capability tokens accepted only on a local `Host` and before expiry; the `Principal` carries the key's `tool_set` and `peers` switch, and for a capability token its job, team id, and team label (`1.1`), `last_used_at` written at most once a minute and never fatal; `www_authenticate()`. |
| `src/gw_auth/limiter.py` | `FailedAttemptLimiter`: 5 failures per key id per 60 seconds, then 429 with a doubling `Retry-After` up to 300 seconds; 30 unknown-key failures per 60 seconds overall. Keyed by key id, never by peer address. |
| `src/gw_auth/capabilities.py` | `mint_capability()`: one `gwc_` token per job, stored as a digest and bound through its job to the job's team. |
| `src/gw_auth/admin.py` | `gw-admin key create --name <n> [--scopes read,run] [--principal owner] [--tools simple\|full] [--no-peers]`, `key list [--all] [--json]` (fields `key_id`, `number`, `name`, `principal`, `scopes`, `tool_set`, `peers`, `registration`, `created_at`, `last_used_at`, `revoked_at`), `key revoke <key_id or name>`; exit codes 0, 1, 2, 3; one audit row per command. `create_key()` is the shared create step; its `registration` argument (`<client>:<server-name>`) records the `gw-admin connect` entry a key is for; `add_tool_set_arguments()` adds `--tools` (default `simple`) and `--no-peers` to `key create` and `connect`. |
| `tests/test_auth.py` | Unit tests: format, admin commands, verifier paths, per-key limit, capability token local-only and expiry, tool set and peers switch, capability token bound to its team. |

## Use in bp-01

- `mcp_gateway.admin` registers the key commands with `add_key_parser()` and runs them with `run_key_command()` against the gateway's store.
- `gw_tooling.guard.GatewayGuard` calls `verify(authorization, local_host)` before routing; a failure answers 401 or 429 and writes an `auth:failure` audit row.

## Tests

- Unit: `cd modules/04-identity-and-security/0401-authentication/gateway-api-keys && pytest` in the blueprint test image (7 tests on 1.0.0, including `create_key` for `gw-admin connect`).
- Contract: `tests/contract/test_0401_authentication.py` of `0705-mcp-agent-gateway-py/bp-01-default`.

## Notes

- Contract gap: the contract's verification step 1 answers a non-`Bearer` scheme with no error code, while case T0401-03 expects `invalid_token` for `Basic`; the module follows the test.
- Library gap G3: no vendor owns server-side API key handling; the format and limits are synthesis recorded in the contract.
