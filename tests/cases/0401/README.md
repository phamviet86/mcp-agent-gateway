# Contract tests for position 0401: authentication

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0401/README.md` from the library repository `phamviet86/viets-programming` at stack 0.5.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0401_authentication.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0401` passes these cases before it `fits` this stack. The contract is [0401-authentication.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0401-authentication.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0401_authentication.py`.

## Levels

- `real-local`: runs in Docker in this container with the real `gw-admin`, the real verifier, real SQLite, and real HTTP to the gateway.
- `simulated`: the same, with a request carrying the tunnel's headers standing in for `cloudflared`.
- `not-tested-for-real`: needs the claude.ai connector and the VPS deployment.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0401-01 | `gw-admin key create --name t1` | Exit 0; one stdout line matching `^gwk_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$`; the `api_keys` row holds the key id, `read run`, `owner`, and the SHA-256 of the secret; no table contains the secret or the full key | real-local |
| T0401-02 | Call `catalog` with the key twice within a minute, then once more after the clock moves 61 s | Normal answers; `last_used_at` set on the first call, unchanged on the second, updated on the third | real-local |
| T0401-03 | Wrong secret with a known id; unknown id; malformed value `gwk_x`; wrong prefix `abc_1a2b3c4d_x`; scheme `Basic` | Every case: 401 with `WWW-Authenticate: Bearer realm="mcp", error="invalid_token"` and an identical body | real-local |
| T0401-04 | `gw-admin key revoke t1`, then the next request with that key | 401 `invalid_token` on the very next request; the row keeps `revoked_at` | real-local |
| T0401-05 | Unit test with a spy on `hmac.compare_digest` for a known id and an unknown id | `compare_digest` is called once on equal-length hex digests in both paths | real-local |
| T0401-06 | A key with `--scopes read` calls `tools/list` and `assign` | `tools/list` lacks the 7 `run` tools; `assign` answers `insufficient_scope` with `scope: run` | real-local |
| T0401-07 | `list all: true` with a `read run` key; with a key that adds `admin` | `insufficient_scope` with `scope: admin`; then sessions of every principal | real-local |
| T0401-08 | Two keys of `owner` and one of `--principal other`; assign with one owner key, read with the other owner key and with the `other` key | The second owner key sees the session and its result; the `other` key gets `not_found` | real-local |
| T0401-09 | Six wrong secrets in 60 s for a known key id, then a seventh, then the correct secret | Failures 1 to 5: 401; failures 6 and 7: 429 with `Retry-After` 1 then 2; the correct secret passes and resets the bucket | real-local |
| T0401-10 | 31 requests in 60 s with unknown key ids, then a request with a valid key | Request 31 gets 429 with `Retry-After: 60`; the valid key passes | real-local |
| T0401-11 | Failures for key id A and key id B, all sent from `127.0.0.1` with `Host: gw.example.test` and differing `CF-Connecting-IP` and `X-Forwarded-For` values | A's bucket fills without affecting B; the forwarded addresses change no bucket; `cf_connecting_ip` appears only in the audit `detail` | simulated |
| T0401-12 | After cases 01 to 11, scan the gateway's log output and every database table | No full key, secret, or `Authorization` value appears; key ids do | real-local |
| T0401-13 | `gw-admin key create` with a name already active; with `--name Bad_Name`; with `--scopes write` | Exit 1; exit 2; exit 2; no row written in any case | real-local |
| T0401-14 | `gw-admin key list`; `--json`; `--all` after a revoke | Text table and JSON array with the contract's fields and no secret; `--all` adds the revoked key with `revoked_at` | real-local |
| T0401-15 | `gw-admin key revoke <key_id>`; `revoke <name>`; `revoke nosuch` | Exit 0 with `revoked gwk_<key_id> (<name>)` twice; exit 3 | real-local |
| T0401-16 | Run 20 `gw-admin key create` commands while the gateway serves 50 concurrent `catalog` calls | Every command exits 0; every call answers; no `database busy` error | real-local |
| T0401-17 | claude.ai custom connector on the VPS with a fixed request header `Authorization: Bearer <key>`; then revoke its key | Tools listed and `catalog` answers; after revoke the connector's next call fails | not-tested-for-real |
| T0401-18 | Capability token checks: valid token of a running job; the same after the job ends; a token past `expires_at` (clock moved); a token of a disabled principal | Accepted; then 401 for each of the three | real-local |

Decision 17 of 2026-12-14 ([ADR 0016](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0016-gw-admin-register.md)) added `gw-admin register claude|codex`. These cases pass `--cli` a stand-in `claude` or `codex` program that records its argv, stdin, and environment of every run; on a failure it echoes its stdin to stderr. It keeps the server names it added: `mcp get <name>` exits 0 for a known name and 1 otherwise, `mcp remove` drops a name, Claude's `mcp add-json` refuses a known name as Claude Code does, and Codex's `mcp add` replaces it as Codex did in live run 6. The amendment after live run 6 added `T0401-24` and `T0401-25` and the `mcp get` check to `T0401-19`, `T0401-21`, and `T0401-22`.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0401-19 | `gw-admin register claude --cli <stand-in>` | Exit 0; the stand-in ran `mcp get gateway`, then once with `mcp add-json --scope user gateway -` and stdin `{"type": "http", "url": "http://127.0.0.1:<port>/mcp", "headers": {"Authorization": "Bearer <key>"}}`; the key works; its secret is not in stdout, stderr, argv, the environment, or the gateway log; one active key named `claude` with scopes `read run` for `owner`; audit row `admin:register` `ok` with no secret | real-local |
| T0401-20 | `gw-admin register codex --cli <stand-in> --name laptop-codex --principal alice --server-name gw2 --url https://<public>/mcp` | Exit 0; the stand-in ran once with `mcp add gw2 --url <url> --bearer-token-env-var MCP_GATEWAY_API_KEY`; `<config folder>/gw2-codex.env` has mode `0600` and the single line `export MCP_GATEWAY_API_KEY=<key>`; the key works; its secret is not in stdout, stderr, stdin, argv, the environment, or the log; stdout shows the profile line that sources the file; the key is named `laptop-codex` for `alice` | real-local |
| T0401-21 | `--dry-run` for both clients; `--env-var GW_KEY` | Exit 0; stdout shows the commands with `gwk_<redacted>` and no key, and for Claude Code the `mcp get gateway` check; the stand-ins never ran; no key and no env file exist; `GW_KEY` exits 2 | real-local |
| T0401-22 | The stand-in exits 1 for each client; then two runs of `register claude` with a working stand-in; then a third with `--replace` | Exit 1 with `revoked` and the stand-in's output redacted (`Bearer gwk_<redacted>`); no active key and no env file remain; audit `ok` then `client_failed` per client; the second working run exits 1 naming the existing entry, `claude mcp remove --scope user gateway`, and `--replace`, creates no key, and does not run `add-json`; the `--replace` run exits 1 naming `--name` (an active key is named `claude`) and runs neither `remove` nor `add-json` | real-local |
| T0401-23 | `gw-admin register claude` and `register codex` against the real CLIs on the user's computer | `claude mcp get gateway` and the Codex `config.toml` list the gateway; each client connects with the key and calls `catalog` | not-tested-for-real |
| T0401-24 | A key from `key create`; `register codex --name codex-a`, then `--name codex-b`; then `--name codex-c` with a stand-in that exits 1; `register claude --name claude-a`, then `--name claude-b --replace` | The second Codex run prints `revoked the earlier key gwk_<a>`; key `a` gets 401 and `b` works; the failed run restores the env file with key `b` (mode `0600`) and `b` still works; the Claude stand-in ran `get`, `add-json`, `get`, `remove --scope user gateway`, `add-json`; the output says the entry was replaced and names the revoked key; active keys are `claude-b`, `codex-b`, and the `key create` key, with `registration` `claude:gateway`, `codex:gateway`, and null | real-local |
| T0401-25 | `register claude` with `CLAUDECODE=1`; the same with `--dry-run`; `register codex` with `CLAUDECODE=1` | Exit 2 naming the Claude Code session and the user's own terminal; no key, no stand-in run, audit `admin:register` `refused`; the dry run exits 0 with the same advice; Codex registers (exit 0) | real-local |
