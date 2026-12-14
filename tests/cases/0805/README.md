# Contract tests for position 0805: reverse proxy and CDN

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0805/README.md` from the library repository `phamviet86/viets-programming` at stack 0.5.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0805_reverse_proxy_cdn.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0805` passes these cases before it `fits` this stack. The contract is [0805-reverse-proxy-cdn.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0805-reverse-proxy-cdn.md). Write the local cases later in `blueprints/bp-01-default/tests/contract/test_0805_reverse_proxy_cdn.py`; the VPS cases carry the `vps` marker and need `VPS_URL`.

## Levels

- `simulated`: runs in Docker in this container; requests sent to `127.0.0.1` with the headers `cloudflared` sends (`Host: gw.example.test`, `CF-Connecting-IP`) stand in for the tunnel.
- `not-tested-for-real`: needs a VPS, a domain on Cloudflare DNS, a Cloudflare account, and for C2 and C4 the claude.ai connector. Every case `T0805-05` and later is at this level in `bp-01`.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0805-01 | `Host: gw.example.test` with `public_hostname = "gw.example.test"`; the same `Host` with `public_hostname = ""` | Normal answer; 421 | simulated |
| T0805-02 | A request with a valid key and the tunnel's headers | Accepted; the audit row records `cf_connecting_ip` in `detail`; the request is treated as remote (`local_host` false) | simulated |
| T0805-03 | A plain tool call through the tunnel's headers; a 2025-11-25 `tasks/result` held for 40 s | The plain call answers in under 25 s; the held response carries a comment line at least every 15 s | simulated |
| T0805-04 | A capability token sent with `Host: gw.example.test` | 401 `invalid_token` | simulated |
| T0805-05 | Through `https://<domain>`: `POST /mcp` without a key, `GET /healthz`, `GET /other`, and a check for redirects | 401 from the gateway with `WWW-Authenticate`; 200 `{"status": "ok"}`; 404; no 3xx on any request | not-tested-for-real |
| T0805-06 | Check C1 streaming, as in the contract | With comments: result after about 180 s with status 200; without comments: status and time recorded | not-tested-for-real |
| T0805-07 | Check C2 bot protection, as in the contract | `catalog` and `assign` succeed from a claude.ai chat; Security events show no block for `<domain>/mcp` | not-tested-for-real |
| T0805-08 | Check C3 headers, and check C4 address, as in the contract | `Host` equals `<domain>`; the `Authorization` digest matches; the connector saves and lists the 12 tools | not-tested-for-real |
| T0805-09 | VPS configuration audit: credentials file mode, `cert.pem` absence, firewall, service state, Access applications | Credentials file `0600` and owned by the service user; no `cert.pem` on the VPS; an inbound connection to `<port>` from outside fails; `cloudflared` enabled and active; no Access application covers `<domain>` | not-tested-for-real |
