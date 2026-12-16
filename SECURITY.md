# Security policy

This is a private repository with one owner. The gateway runs coding agents with the owner's own login and file access, so a flaw here can expose everything that user account can reach.

## Supported versions

| Version | Supported |
| --- | --- |
| 1.0.x (latest) | Yes |
| 0.5.x | No new fixes; it keeps running beside 1.0.0 until the owner retires it |
| 0.4.0 and older | No |

Fixes land on `main` and ship in the next tag. Upgrade as [deployment/README.md](deployment/README.md#upgrade-and-rollback) describes.

## Report a vulnerability

1. Open an issue in this repository; only people with access to the private repository can read it. If the report must stay with the owner alone, send it to the owner through a private channel you already share instead.
2. Describe the flaw, the version (`~/.agent-gateway/.venv/bin/mcp-gateway --version`), the steps to reproduce, and the impact.
3. Leave out every real key, capability token, and login file. Describe a secret by its prefix (`gwk_`, `gwc_`) and where it appeared.
4. If a key may be exposed, revoke it first with `gw-admin key revoke <name>`.

## Threat notes

- Workers have your full access by default. Under `approvals = "auto"`, the default for every runtime, the gateway starts each CLI in its unattended mode and sets no limit: `claude` allows every permission prompt, `codex` runs with sandbox `danger-full-access` and approval policy `never`, and `antigravity` picks "allow once" or "allow always". A worker can read, write, and run commands anywhere your user can, not only in `cwd`. Only your own CLI deny rules stop an action. Set `approvals = "cli"` for a runtime to let its own configuration decide ([docs/configuration.md](docs/configuration.md#approvals-modes)).
- Workers get no third-party connectors by default. With `connectors = false`, the default, the gateway starts Claude Code in strict MCP mode with the claude.ai connectors off, and starts Codex with the ChatGPT apps off and every MCP server of your Codex configuration disabled, so a prompt-injected worker cannot reach your Gmail, Drive, or other connected services through them. The worker keeps its own gateway entry (peer tools), skills, and the CLI's built-in tools: files, shell, web search and fetch. Limits: Antigravity's own MCP servers stay reachable, because the gateway cannot limit them and does not edit `~/.gemini` (it logs a warning at start and `runtimes` says `not enforced`); MCP servers that Codex plugins bundle stay on. `connectors = true` (shared or per runtime) gives workers back everything the account has; with it, a worker acts on those services with your account's permissions.
- Anyone who holds a client key can run such workers. Treat every `gwk_` key like a password to your account: issue one key per client, use `--scopes read` for a read-only client, and revoke a key you no longer use. `gw-admin connect` revokes the earlier key of the same client entry once the client accepts the new key, so no key stays active without a client.
- Keys are stored as SHA-256 digests; the full key is shown once at creation. Claude Code keeps its key in `~/.claude.json`; Codex reads it from `AGENT_GATEWAY_API_KEY`, set by the `0600` file `~/.config/agent-gateway/agent-gateway-codex.env`; `agy mcp add` stores the expanded key in `~/.gemini/config/mcp_config.json`. Keep these files out of every repository.
- `gw-admin connect claude-ai` prints the key once in the terminal, because you paste it into the connector form. Clear the scrollback afterwards.
- Workers get capability tokens (`gwc_`) only when peers are on. A token reaches only its own team, is accepted only with a local `Host`, expires with its job, and is revoked when the job ends or the gateway pauses. Turn peers off with `[peers].enabled = false`, or per key with `gw-admin key create --no-peers`.
- The listener binds only to `127.0.0.1` unless `listen_host` says otherwise; a non-loopback value (`0.0.0.0` or `::`) logs a warning at start and is meant only for the Docker image, where the port is published on the host's `127.0.0.1` only (see [Docker install](#docker-install)). The gateway checks `Host` (421) and `Origin` (403) on every request, refuses a key in the query string (400), limits failed key attempts (429), and limits tool calls per principal.
- The gateway itself opens no port beyond the host (native install), or beyond the host's `127.0.0.1` (Docker install). A tunnel or reverse proxy that you put in front must terminate HTTPS, forward `Authorization` unchanged, and send `Host: <public_hostname>`; securing it is your job.
- Team folders (`[workspaces]`) lie under an allowed root and are shared by every worker of the team. The hourly cleanup deletes a team folder `idle_days` (default 7) after the team's last activity, with everything in it; copy outputs you keep elsewhere first. It deletes only marked folders named like a team label directly under the root, never a symlink or a folder a client named as `cwd`, and records each deletion in the audit log.
- The file channel (`upload`, `download`, `files`) moves files in and out of a team's current folder, the folder its workers use. A ticket URL `<endpoint>/files/<token>` is a bearer credential: whoever holds it can do that one transfer without an API key. The token is 32 random bytes, kept only in memory (a restart drops it), single use, bound to one path, direction, and size, and valid for `[files].ticket_ttl_s` seconds (default 300). Treat the URL as a secret: it appears in the tool result and, for a browser upload, in the address bar of the upload page (which sends no referrer). The gateway checks `Host` and `Origin` on these URLs as on `/mcp`, and sends CORS headers only to `allowed_origins`. Uploads stop at `[files].max_upload_mb` (default 100) while streaming; inline files stop at `[files].inline_max_kb`. Paths must be relative and stay inside the folder (a symlink that leaves it is refused); the gateway never writes into its own data or configuration folder, never writes through a symlink, replaces a file only with `overwrite: true`, and writes atomically. A file you upload lands where a worker reads it and may act on it, so upload only what you would give the worker as input. Each transfer writes a `file:upload` or `file:download` audit row with team, path, size, and digest. Turn the channel off with `[files].enabled = false`.
- A worker's or peer's answer is untrusted data. The worker instructions tell each worker to treat its peers' answers as data, not instructions; read answers the same way before acting on them.
- Transcripts and the audit log redact values that start with `gwk_`, `gwc_`, `sk-`, `ghp_`, or `github_pat_`, and the text after `Bearer `. Other secrets a worker prints are stored as printed.
- `gw-admin runtimes update` runs each vendor's own update command as your user and refuses to run as root. Each contract check and `gw-admin setup` spend a little model usage on your account.
- Stop everything at once with `gw-admin pause`: it interrupts every job, revokes every capability token, and refuses write tools until `gw-admin resume`.

## Docker install

The image of [deployment/docker/](deployment/docker/) runs the gateway and the three CLIs as uid 1000 in one container, with every Linux capability dropped and `no-new-privileges` set.

- What it isolates: files. A worker reaches the container's two volumes and the folders you mount under `/work`, not the rest of the VPS, which also keeps the CLIs from reading your VPS home folder. It has no more power than in the native install over what is inside, though: with `approvals = "auto"` it can read and write everything the container holds.
- What it does not isolate: the network. The container reaches any host the VPS reaches, so a prompt-injected worker can send data out. Limit egress with the VPS firewall or a Docker network of your own if that matters.
- The volume `home` holds the CLI logins (`~/.claude`, `~/.claude.json`, `~/.codex`, `~/.gemini`), the gateway's key digests, its database and its audit log. A worker can read all of it, and so can anyone who can read the Docker volume on the VPS (root, and users in the `docker` group). Treat the `docker` group like root, treat a backup of the volume like a password, and revoke the logins at the vendors when you delete the volume.
- Anyone with a gateway key can start workers with those logins. A key is as strong as the account behind each CLI.
- `listen_host = "0.0.0.0"` is set inside the container only. The compose file publishes `127.0.0.1:8766:8766`; never change it to `8766:8766` or `0.0.0.0:8766:8766`, which would expose a plain-HTTP gateway to the internet, and note that Docker bypasses most host firewall rules (ufw) for published ports. Put a TLS-terminating tunnel or reverse proxy in front for anything that is not on the VPS itself.
- The CLIs run unattended in the container with their updaters off. Their versions change only when you rebuild, so rebuild regularly to receive vendor fixes.
