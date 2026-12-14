# gateway-api-keys: client API keys and capability tokens of the 0705 gateway

> Vendored copy of the library module `modules/04-identity-and-security/0401-authentication/gateway-api-keys` from `phamviet86/viets-programming` (pyproject.toml, src/, tests/, README.md, module.yaml), with its `[tool.uv.sources]` paths pointed at sibling folders under `app/packages/`. `module.yaml` is kept unchanged as the record of the library version and status. Where this file says "the blueprint", read "this project".

Issues client keys `gwk_<key_id>_<secret>` and per-job capability tokens `gwc_<token_id>_<secret>`, stores only the SHA-256 of the secret, verifies the `Authorization: Bearer` header on every request, and limits failed attempts per key id.

Contract: [0401-authentication.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0401-authentication.md), version 2. Module version 0.5.0, status in `module.yaml`. Python distribution `gw-auth`, package `gw_auth`; depends on `gw-store`.

## Files

| Path | Content |
| --- | --- |
| `src/gw_auth/keys.py` | Key format (8 hex id, 43-character `token_urlsafe(32)` secret), `generate()`, `parse()` with `split("_", 2)`, `digest()`, scope parsing. |
| `src/gw_auth/verifier.py` | `ApiKeyVerifier.verify()`: constant-time digest compare, revoked keys and disabled principals refused, capability tokens accepted only on a local `Host` and before expiry, `last_used_at` written at most once a minute and never fatal; `www_authenticate()`. |
| `src/gw_auth/limiter.py` | `FailedAttemptLimiter`: 5 failures per key id per 60 seconds, then 429 with a doubling `Retry-After` up to 300 seconds; 30 unknown-key failures per 60 seconds overall. Keyed by key id, never by peer address. |
| `src/gw_auth/capabilities.py` | `mint_capability()`: one `gwc_` token per job, stored as a digest. |
| `src/gw_auth/admin.py` | `gw-admin key create --name <n> [--scopes read,run] [--principal owner]`, `key list [--all] [--json]`, `key revoke <key_id or name>`; exit codes 0, 1, 2, 3; one audit row per command. `create_key()` is the shared create step; its `registration` argument (`<client>:<server-name>`) records the `gw-admin register` entry a key is for. |
| `tests/test_auth.py` | Unit tests: format, admin commands, verifier paths, per-key limit, capability token local-only and expiry. |

## Use in bp-01

- `mcp_gateway.admin` registers the key commands with `add_key_parser()` and runs them with `run_key_command()` against the gateway's store.
- `gw_tooling.guard.GatewayGuard` calls `verify(authorization, local_host)` before routing; a failure answers 401 or 429 and writes an `auth:failure` audit row.

## Tests

- Unit: `cd app/packages/gateway-api-keys && pytest` in the project test image (see the root `README.md`) (6 tests, including `create_key` for `gw-admin register`).
- Contract: `tests/contract/test_0401_authentication.py` of `0705-mcp-agent-gateway-py/bp-01-default`.

## Notes

- Contract gap: the contract's verification step 1 answers a non-`Bearer` scheme with no error code, while case T0401-03 expects `invalid_token` for `Basic`; the module follows the test.
- Library gap G3: no vendor owns server-side API key handling; the format and limits are synthesis recorded in the contract.
