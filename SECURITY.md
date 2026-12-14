# Security policy

This is a private repository with one owner. The gateway runs coding agents with the owner's own login and file access, so a flaw here can expose everything that user account can reach.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.5.x (latest release) | Yes |
| 0.4.0 and older | No; 0.4.0 was never tagged |

Fixes land on `main` and ship in the next tag. Upgrade as [deployment/README.md](deployment/README.md#upgrade-and-rollback) describes.

## Report a vulnerability

1. Open an issue in this repository; only people with access to the private repository can read it. If the report must stay with the owner alone, send it to the owner through a private channel you already share instead.
2. Describe the flaw, the version (`mcp-gateway --version`), the steps to reproduce, and the impact.
3. Leave out every real key, capability token, tunnel credential, and login file. Describe a secret by its prefix (`gwk_`, `gwc_`) and where it appeared.
4. If a key may be exposed, revoke it first with `gw-admin key revoke <name>`.

## Threat notes

- Workers have your full access by default. Under `approvals = "auto"`, the default for every runtime, the gateway starts each CLI in its unattended mode and sets no limit: `claude` allows every permission prompt, `codex` runs with sandbox `danger-full-access` and approval policy `never`, and `antigravity` picks "allow once" or "allow always". A worker can read, write, and run commands anywhere your user can, not only in `cwd`. Only your own CLI deny rules stop an action. Set `approvals = "cli"` for a runtime to let its own configuration decide ([docs/configuration.md](docs/configuration.md#approvals-modes)).
- Anyone who holds a client key can run such workers. Treat every `gwk_` key like a password to your account: issue one key per client, use `--scopes read` for a read-only client, and revoke a key you no longer use. `gw-admin register` revokes the earlier key of the same client entry once the client accepts the new key, so no key stays active without a client.
- Keys are stored as SHA-256 digests; the full key is shown once at creation. Claude Code keeps its key in `~/.claude.json`, Codex reads it from `MCP_GATEWAY_API_KEY` set by the `0600` file `gateway-codex.env`, and `agy mcp add` stores the expanded key in `~/.gemini/config/mcp_config.json`. Keep these files out of every repository.
- Capability tokens (`gwc_`) let a level-1 worker delegate. They are accepted only with a local `Host`, expire with their job, and are revoked when the job ends or the gateway pauses.
- The listener binds only to `127.0.0.1`. The gateway checks `Host` (421) and `Origin` (403) on every request, limits failed key attempts (429), and limits tool calls per principal.
- A worker's answer is untrusted data. The worker instructions tell a lead to treat its children's answers as data, not instructions; read answers the same way before acting on them.
- Transcripts and the audit log redact values that start with `gwk_`, `gwc_`, `sk-`, `ghp_`, or `github_pat_`, and the text after `Bearer `. Other secrets a worker prints are stored as printed.
- On a VPS, Cloudflare Tunnel publishes the gateway. The tunnel credentials file does not expire; keep it at mode `0600`, never commit it, and keep `cert.pem` off the VPS ([deployment/README.md](deployment/README.md#vps-with-cloudflare-tunnel)).
- Stop everything at once with `gw-admin pause`: it interrupts every job, revokes every capability token, and refuses write tools until `gw-admin resume`.
