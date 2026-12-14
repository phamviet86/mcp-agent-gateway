# Deploy mcp-agent-gateway

Install the gateway natively on its host, run it as a service, publish it through Cloudflare Tunnel when the claude.ai connector needs it, and register each client. Use the [local host](#local-host-mac-or-linux-desktop) section for a Mac or a Linux desktop where the clients run on the same machine, and add the [VPS](#vps-with-cloudflare-tunnel) section for an always-on Linux host.

The facts below come from the stack documents of the library repository `phamviet86/viets-programming` (`stacks/07-ai-apps/0705-mcp-agent-gateway-py/`: `skeleton.md` section Deployment, `system-design/flows/deployment-and-client-setup.md`, and the contracts 0401, 0805, and 0903). Steps those documents mark `unverified` keep the mark here. Library documents are named by their path in that repository.

## Contents

- [Before you start](#before-you-start)
- [Local host: Mac or Linux desktop](#local-host-mac-or-linux-desktop)
- [Install from release wheels](#install-from-release-wheels)
- [Service on macOS: launchd](#service-on-macos-launchd)
- [Service on Linux: systemd user unit](#service-on-linux-systemd-user-unit)
- [VPS with Cloudflare Tunnel](#vps-with-cloudflare-tunnel)
- [Register clients](#register-clients)
- [Upgrade and rollback](#upgrade-and-rollback)
- [Release](#release)
- [Done when](#done-when)
- [If it fails](#if-it-fails)

## Before you start

- Run every step as the user who owns the runtime CLI logins. All uv paths follow the home directory of the user that runs uv, so install and run the service as the same user. Source: library `13-developer-tools-and-workflow/1304-package-and-tool-management/installing-python-services-with-uv.md`, <https://docs.astral.sh/uv/reference/storage/>.
- Expect `uv --version` to print 0.13.15 or newer. Install uv with its standalone installer, pinned: `curl -LsSf https://astral.sh/uv/0.13.15/install.sh | sh`, or `brew install uv` on a Mac that uses Homebrew. <https://docs.astral.sh/uv/getting-started/installation/>
- Expect `python3 --version` to be 3.13 or newer, or let uv provide Python 3.13 (`app/.python-version` pins it).
- The gateway always runs natively, never in a container: a Mac login in the macOS Keychain leaves no file to mount (stack decision 2).

## Local host: Mac or Linux desktop

1. Install each runtime CLI natively and sign in with its normal login: `claude`, then `/login`; `codex login`; `agy`, then sign in.
2. Check each login: `claude auth status` exits 0; `codex login status` exits 0.
3. Record each CLI's absolute path: `command -v claude codex agy`.
4. Clone this repository into `~/mcp-agent-gateway`. Keep the checkout outside every folder you will list in `allowed_roots`.
5. Install the production environment:

   ```bash
   cd ~/mcp-agent-gateway/app
   uv sync --locked --no-dev --no-editable
   ```

   Expect `~/mcp-agent-gateway/app/.venv/bin/mcp-gateway` and `~/mcp-agent-gateway/app/.venv/bin/gw-admin` to exist. `--locked` fails when `uv.lock` and `pyproject.toml` disagree; `--no-dev` skips the test packages; `--no-editable` keeps the environment independent of the source tree. <https://docs.astral.sh/uv/concepts/projects/sync/>
6. Write the configuration file. Run `mkdir -p ~/.config/mcp-gateway`, then copy `app/config.example.toml` to `~/.config/mcp-gateway/config.toml` (or `$XDG_CONFIG_HOME/mcp-gateway/config.toml`, or the path in `GW_CONFIG`). Set:
   - `public_hostname = ""`.
   - `allowed_roots` to the folders where clients may send work. Each entry is absolute, exists, and is neither `/` nor your home directory.
   - Each `[runtimes.<name>]` `cli` to the absolute path from step 3. For a CLI that is not installed, set `enabled = false` in its table instead. Leave `approvals` out or set `"auto"` for unattended workers with your full user access; set `"cli"` to let each CLI's own configuration decide ([docs/configuration.md](../docs/configuration.md#approvals-modes), [SECURITY.md](../SECURITY.md)).
   - Every other key, with its default and validation, is in [docs/configuration.md](../docs/configuration.md).
   - Keep the configuration folder and `data_dir` outside every allowed root; a `cwd` under them is refused with `cwd_not_allowed`.
7. Check the installation:

   ```bash
   ~/mcp-agent-gateway/app/.venv/bin/mcp-gateway check
   ```

   Expect exit code 0, one `ok` line each for config, database, and `notify_codex`, and one `ok runtime` line per runtime that ends with `approvals <mode>`. Set `notify_codex = false` to stop the completion messages to local Codex sessions.
8. Install the service: [launchd](#service-on-macos-launchd) on macOS, [systemd](#service-on-linux-systemd-user-unit) on Linux.
9. Register Claude Code and Codex with `gw-admin register claude` and `gw-admin register codex` ([gw-admin register](#gw-admin-register)). Each creates its own key and adds the gateway to the client; the key is never printed.
10. For any other client, create a key with `gw-admin key create --name <client>`, which prints `gwk_<key_id>_<secret>` once, and register it by hand ([Register clients](#register-clients)). Add `--scopes read` for a read-only client. Run `gw-admin key list` and expect a row per key with no secret. Never commit a key or a file that holds one; treat a key pasted into chat, a ticket, or a log as exposed and revoke it with `gw-admin key revoke <name>`.

End state: `curl -s http://127.0.0.1:<port>/healthz` returns `{"status":"ok"}`, and `catalog` called from a registered client lists each signed-in runtime with its version, login status, and `approvals` mode.

- Optionally link `~/mcp-agent-gateway/app/.venv/bin/gw-admin` into `~/.local/bin` for the operator's shell.
- Keep the Mac logged in: whether a launchd agent reads Keychain logins with no console login is unverified (stack gap G4).

## Install from release wheels

Use this route on a host without a checkout. Each GitHub release of this repository carries the sdist and wheel of `mcp-gateway` and of the seven vendored `gw-*` packages, which are not on PyPI. `mcp-gateway` depends on six of them at run time; `gw-testkit` is dev-only.

1. Download every `.whl` file of the release into one folder, for example `~/mcp-gateway-wheels/`.
2. Install: `uv tool install --find-links ~/mcp-gateway-wheels mcp-gateway==<version>`.
3. Expect `mcp-gateway --version` to print `mcp-gateway <version>`, then continue with step 6 of [Local host](#local-host-mac-or-linux-desktop), and use the tool's executable path (`command -v mcp-gateway`) in the service file.

- `uv tool install` resolves third-party dependencies anew from the version bounds in the packages; whether it honors a project's `uv.lock` is unverified. Use the checkout route when the lockfile must decide every version. Source: library `installing-python-services-with-uv.md`, <https://docs.astral.sh/uv/concepts/tools/>.
- Installing from local wheels with `--find-links` is not shown on the uv pages the library read (unverified there). It worked in Docker with uv 0.13.15 on 2026-12-14 ([test-report.md](../test-report.md#counts)); it has not run on a Mac or a VPS.

## Service on macOS: launchd

A per-user launch agent, because the user's login keychain unlocks with that user's login.

1. Copy `app/service/local.mcp-gateway.plist.template` to `~/Library/LaunchAgents/local.mcp-gateway.plist`.
2. Replace `{{HOME}}` with your home folder (for example `/Users/me`) and `{{PROJECT_DIR}}` with the `app/` folder of the checkout (for example `/Users/me/mcp-agent-gateway/app`). Add the folder that holds `node` to `PATH` when a runtime CLI is a Node script, because a service runs no login shell.
3. Load the agent: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.mcp-gateway.plist`.
4. Restart it after a change: `launchctl kickstart -k gui/$(id -u)/local.mcp-gateway`. After editing the plist, run `launchctl bootout gui/$(id -u)/local.mcp-gateway`, then `bootstrap` again.
5. Read logs in `~/Library/Logs/mcp-gateway.out.log` and `~/Library/Logs/mcp-gateway.err.log`; launchd does not rotate them (unverified).

- The template sets `ExitTimeOut` to 40 seconds: on stop, launchd waits that long between SIGTERM and SIGKILL, longer than the gateway's 30-second shutdown, so running jobs are interrupted and their process groups killed before launchd kills the gateway. The launchd.plist(5) man page calls launchd's own default "system-defined"; the often-quoted 20 seconds appears on no current Apple page found. Source: an unofficial mirror of that man page, <https://keith.github.io/xcode-man-pages/launchd.plist.5.html> (unverified against a current Apple page).
- The `launchctl` forms come from `man 1 launchctl` on macOS (unverified: no Apple-hosted page was reachable). Source: library `01-computing-foundations/0103-operating-systems-and-computer-architecture/running-a-native-background-service-as-the-user.md`; launchd jobs: <https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html>.
- Whether launchd kills the rest of a job's process group after the main process exits is unverified; the gateway's own SIGTERM handler kills each job group.

## Service on Linux: systemd user unit

A systemd user unit with linger, so the service runs as the user who owns the CLI logins and survives logout.

1. Copy `app/service/mcp-gateway.service.template` to `~/.config/systemd/user/mcp-gateway.service`.
2. Replace `{{HOME}}` (for example `/home/me`) and `{{PROJECT_DIR}}` (for example `/home/me/mcp-agent-gateway/app`).
3. Run `loginctl enable-linger <user>` once, so the user manager starts at boot and stays after logout. <https://www.freedesktop.org/software/systemd/man/latest/loginctl.html>
4. Run `systemctl --user daemon-reload`, then `systemctl --user enable --now mcp-gateway` (the `systemctl --user` forms and `WantedBy=default.target` are unverified in the library).
5. Read logs with `journalctl --user -u mcp-gateway` (unverified).

- `Restart=on-failure` restarts the gateway after a crash. <https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html>
- `KillMode=control-group` kills every remaining process of the unit on stop, and `TimeoutStopSec=40` stays above the gateway's 30-second shutdown. <https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html>
- Fallback when user units are unavailable: a system unit with `User=<user>`; the CLIs must then be logged in under that user.

## VPS with Cloudflare Tunnel

A Linux VPS that serves the claude.ai connector and clients on any machine. Claude connects to a remote MCP server from Anthropic's cloud, not from your device, so the connector needs public HTTPS. <https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp>

1. Do steps 1 to 7 of [Local host](#local-host-mac-or-linux-desktop) on the VPS as the service user, with `public_hostname = "<domain>"`. Over SSH, use the CLIs' headless logins, such as `codex login --device-auth`.
2. Install the [systemd user unit](#service-on-linux-systemd-user-unit).
3. Block inbound traffic on `<port>` in the host firewall; outbound stays open.
4. Install `cloudflared` (the library covers 2026.12.0; record the installed version and its autoupdate policy in this file when you deploy). <https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/>
5. Create a locally-managed named tunnel and route the hostname. <https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/create-local-tunnel/>

   ```bash
   cloudflared tunnel login
   cloudflared tunnel create mcp-gateway
   cloudflared tunnel route dns mcp-gateway <domain>
   ```

6. Write `/home/<user>/.cloudflared/config.yml`, set the credentials file to mode `0600`, and remove `cert.pem` from the VPS (keep it only where tunnels are administered). Set `httpHostHeader` explicitly, because which `Host` the origin gets when it is empty is unverified; end with the catch-all rule. <https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/configuration-file/>

   ```yaml
   tunnel: <tunnel-uuid>
   credentials-file: /home/<user>/.cloudflared/<tunnel-uuid>.json
   ingress:
     - hostname: <domain>
       service: http://127.0.0.1:<port>
       originRequest:
         httpHostHeader: <domain>
     - service: http_status:404
   ```

7. Validate it with `cloudflared tunnel ingress validate`, then install the service with `sudo cloudflared --config /home/<user>/.cloudflared/config.yml service install` (under `sudo`, `$HOME` is `/root`) and start it. <https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/as-a-service/linux/>
8. Turn Bot Fight Mode off for the zone, or use Super Bot Fight Mode with a WAF Skip rule scoped to host `<domain>` and paths that start with `/mcp`; Bot Fight Mode cannot be bypassed by a Skip rule. <https://developers.cloudflare.com/bots/get-started/bot-fight-mode/>, <https://developers.cloudflare.com/waf/custom-rules/skip/>
9. From another machine, run `curl -s -o /dev/null -w '%{http_code}' -X POST https://<domain>/mcp`. Expect `401`.
10. Create the connector key: `gw-admin key create --name claude-ai`. On Team and Enterprise plans every member shares it; add `--principal team` when members must not see the owner's sessions.
11. Add the account connector and register remote clients ([Register clients](#register-clients)).
12. Run checks C1 to C4 and record each result in [test-report.md](../test-report.md):
    - C1, streaming timeouts: behind Cloudflare's proxy the default read timeout is 125 seconds, then error 524; whether this applies to tunnel traffic and long SSE responses is unverified. Long jobs already return a receipt and are polled with `result`. <https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/>
    - C2, bot protection: a request the edge blocks shows a 403 or 429 that the gateway never logged; compare the zone's Security events with the gateway's audit log (unverified whether default bot settings block Anthropic).
    - C3, headers: whether `cloudflared` passes `Authorization` unchanged and which `Host` it sends is unverified.
    - C4, address check: whether a tunnel hostname passes Claude's public IPv4 check is inferred, not stated by either vendor (unverified).

End state: `https://<domain>/healthz` returns 200, the claude.ai connector lists the 12 tools, and checks C1 to C4 are recorded.

- Never commit the tunnel credentials file or `cert.pem`. The credentials file does not expire and works as a token for its tunnel.

## Register clients

Every entry sends `Authorization: Bearer <key>`, with the key supplied by the user in the variable `GW_API_KEY` (never the literal key in a committed file). Use `http://127.0.0.1:<port>/mcp` on the gateway's own host and `https://<domain>/mcp` from any other machine. Name the local entry `gw-local` and the VPS entry `gw-vps`, and issue a separate key per registration.

### gw-admin register

Recommended for Claude Code and Codex on the gateway host. Run as the user who runs the clients:

```bash
~/mcp-agent-gateway/app/.venv/bin/gw-admin register claude --dry-run   # print the steps, key redacted
~/mcp-agent-gateway/app/.venv/bin/gw-admin register claude
~/mcp-agent-gateway/app/.venv/bin/gw-admin register codex
```

- Claude Code: creates key `claude` and runs `claude mcp add-json --scope user gateway -` with `{"type": "http", "url": "http://127.0.0.1:<port>/mcp", "headers": {"Authorization": "Bearer <key>"}}` on stdin, so the key never reaches a command line. Claude Code keeps the key in `~/.claude.json`. Needs Claude Code v2.1.327 or later. <https://code.claude.com/docs/en/mcp>
- Codex: creates key `codex`, writes `~/.config/mcp-gateway/gateway-codex.env` with mode `0600` and the line `export MCP_GATEWAY_API_KEY=<key>`, and runs `codex mcp add gateway --url http://127.0.0.1:<port>/mcp --bearer-token-env-var MCP_GATEWAY_API_KEY`. Add the printed line `[ -f <file> ] && . <file>` to your shell profile and start Codex from a new shell; Codex started from a desktop app reads no shell profile, so it does not get the key this way. <https://learn.chatgpt.com/docs/cli/reference>
- Options: `--name`, `--principal`, `--scopes`, `--url` (for example `https://<domain>/mcp`), `--server-name`, `--cli`, `--env-var`, `--replace`, `--dry-run`.
- A failed client command revokes the new key and exits 1. A failed Codex registration restores the earlier env file (it is removed only when none existed). An active key with the same name stops the command; pass `--name` or revoke the old key.
- Claude Code: before it creates a key, the command runs `claude mcp get <server-name>` and stops on an existing entry unless you pass `--replace`, which runs `claude mcp remove --scope user <server-name>` first. Codex replaces an existing entry of the same name.
- Re-registration: each key records its entry (`<client>:<server-name>`). Registering the same client and server name again revokes the earlier key once the client accepts the new key, so no key stays active without a client.
- Claude Code session: `gw-admin register claude` exits 2 before it creates a key when `CLAUDECODE=1`, because `claude mcp add-json ... -` refuses stdin there. Run it in your own terminal; `--dry-run` works anywhere.
- Check: `claude mcp get gateway` shows `Authorization: [REDACTED]`; `codex mcp list` lists `gateway`; `catalog` answers from each client.

### Claude Code

```bash
claude mcp add --transport http --scope user gw-local http://127.0.0.1:<port>/mcp \
  --header 'Authorization: Bearer ${GW_API_KEY}'
```

Or, in a project's `.mcp.json`:

```json
{
  "mcpServers": {
    "gw-vps": {
      "type": "http",
      "url": "https://<domain>/mcp",
      "headers": {"Authorization": "Bearer ${GW_API_KEY}"}
    }
  }
}
```

- `--scope user` writes `~/.claude.json`; `--scope project` writes `.mcp.json` at the repository root; `${VAR}` expands in `url` and `headers` of `.mcp.json`. The Code tab of Claude Desktop uses the same files.
- Whether `claude mcp add --header` expands `${VAR}` at add time is unverified; confirm with `claude mcp get gw-local`.

### Codex

```toml
[mcp_servers.gw-local]
url = "http://127.0.0.1:<port>/mcp"
bearer_token_env_var = "GW_API_KEY"
```

Put the table in `~/.codex/config.toml` or a trusted project's `.codex/config.toml`.

### claude.ai account connector (VPS only)

1. In claude.ai, open Customize, Connectors, Add custom connector.
2. Set the URL to `https://<domain>/mcp`, Sign-in method to "API key", paste the `claude-ai` key, and choose "Authorization: Bearer" under Send as.
3. Open a chat, enable the connector, and ask for `catalog`. Expect the runtime list.

- The form's wording changed between 2026-12-12 and 2026-12-13; re-read the live form before following these steps. <https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp>
- Claude rejects hostnames that resolve to loopback or private addresses and drops `Authorization` on redirects, so register the final URL.
- The connector serves claude.ai web, the phone app, and Claude Desktop through the account.

### Antigravity and VS Code

- Antigravity: `agy mcp add --type http -H "Authorization: Bearer $GW_API_KEY" gw-local http://127.0.0.1:<port>/mcp`. This stores the expanded key in `~/.gemini/config/mcp_config.json`; keep that file out of every repository.
- VS Code: register an HTTP MCP server with the URL and an `Authorization: Bearer` header; the exact entry format is unverified, so read VS Code's official MCP configuration page first.

## Upgrade and rollback

1. Pause and wait for running jobs when they matter: `gw-admin pause`, then `gw-admin status`. A restart fails every running job with `gateway_restart`.
2. Run `git pull` (or check out the release tag) in `~/mcp-agent-gateway`.
3. Run `uv sync --locked --no-dev --no-editable` in `~/mcp-agent-gateway/app`.
4. Run `.venv/bin/mcp-gateway check`; expect exit code 0.
5. Restart: `launchctl kickstart -k gui/$(id -u)/local.mcp-gateway` on macOS, `systemctl --user restart mcp-gateway` on Linux.
6. Run `gw-admin resume` if you paused in step 1.

- Roll back by checking out the previous tag and repeating steps 3 to 5. <https://docs.astral.sh/uv/concepts/projects/sync/>
- Upgrade the runtime CLIs with their own commands (`claude update`, `agy update`, the Codex package manager), then run `mcp-gateway check`.

## Release

1. Bump `version` in `app/pyproject.toml` and `__version__` in `app/src/mcp_gateway/__init__.py`, and rename `## Unreleased` in `CHANGELOG.md` to `## <version> - <date>`; push to `main` and wait for the `test` workflow to pass.
2. Create the tag `v<version>` in one of two ways, from an account that may push tags:
   - Run `git tag -a v<version> -m "mcp-gateway <version>"`, then `git push origin v<version>`.
   - Or on the repository page, open Releases, choose "Draft a new release", type the new tag `v<version>` on `main`, and publish.
3. The `release` workflow checks the versions, runs the tests, builds the sdists and wheels, and attaches them to the release (creating it for a pushed tag). Expect 16 files on the release page.

- The workflow creates the release with `gh release create --generate-notes`. Generated notes list merged pull requests, so with direct pushes to `main` they hold little more than the full-changelog link; `CHANGELOG.md` is the record of changes. <https://docs.github.com/en/repositories/releasing-projects-on-github/automatically-generated-release-notes>

## Done when

- Local host: `mcp-gateway check` exits 0, `/healthz` returns `{"status":"ok"}`, and Claude Code and Codex each call `catalog`, `assign` a small job, and read it with `result` (case `T0602-50`, not yet run with real clients).
- VPS: also cases `T0805-05` to `T0805-09`, `T0401-17`, and checks C1 to C4 pass and are recorded in [test-report.md](../test-report.md).

## If it fails

The common install and service failures are below; [docs/troubleshooting.md](../docs/troubleshooting.md) lists every symptom, including client registration and job errors.

- `mcp-gateway check` exits 2: a configuration key is wrong; the message names the key. Fix it in the configuration file.
- A runtime line is missing or fails: the `cli` path does not exist or the CLI is not logged in; rerun steps 2 and 3 of [Local host](#local-host-mac-or-linux-desktop).
- `assign` answers `cwd_not_allowed`: the folder is outside `allowed_roots`, or under the configuration or data folder.
- Every job ends `needs_input` under `approvals = "cli"`: allow writes and commands in each CLI's own configuration, or switch that runtime to `"auto"`.
- The connector gets 403 or 429 that the gateway did not log: the Cloudflare edge blocked it; see step 8 of the VPS section.
- A key leaked: run `gw-admin key revoke <name>` and create a new one.
