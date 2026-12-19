# Deploy mcp-agent-gateway

Install the gateway on its host, run it on `127.0.0.1:8766`, connect each client, keep the runtime CLIs up to date, and upgrade or release it. The install follows the MCP service layout v3 of the owner's library (eight folder categories, secrets as files, team folders as data): one name, `mcp-agent-gateway`, for the folders, the service, the Docker project and volumes, the client entry, and the key variable. If you installed an earlier build (names `agent-gateway`, folder `~/.agent-gateway`), uninstall it first and install again: nothing carries over ([Uninstall an earlier build](#uninstall-an-earlier-build)).

## Choose an install

| | Native install | Docker install (Linux VPS) |
| --- | --- | --- |
| Host | A Mac (launchd agent) or a Linux machine (systemd user unit) | A Linux VPS or server with Docker; it also builds on Docker Desktop for Mac |
| Gateway | uv environment in `~/.mcp-agent-gateway`, run as a service | One image, built on the host from this repository, run by `docker compose` |
| Runtime CLIs | Install `claude`, `codex`, `agy`, or `opencode` on the host | The image holds all four. Sign in inside the container where required |
| Workers see | Everything your user account can reach | The container: its volumes, `/config`, and the workspace folder mounted at `/work` |
| Updates | `git pull`, `uv sync`, `gw-admin runtimes update` | `git pull`, `docker compose build --pull --no-cache`, `docker compose up -d` |
| Read | [Before you start](#before-you-start) to [Service](#service) | [Docker install](#docker-install-linux-vps) |

Connecting clients, reaching the gateway from other machines, and the release steps are the same for both; where a command differs, the Docker section says so. Both installs use `127.0.0.1:8766` by default and each has its own database and keys, so run one per host by default. To run both, give the native install a free `port` in its `config.toml` and restart it. Reconnect native clients with [Connect clients](#connect-clients). If one client uses both gateways, give the native entry a distinct `--server-name` and use a key from each gateway's own database.

The facts below come from the stack documents of the library repository `phamviet86/viets-programming` (`stacks/07-ai-apps/0705-mcp-agent-gateway-py/`: `system-design/flows/deployment-and-client-setup.md` and the contracts 0401 and 0903). Steps those documents mark `unverified` keep the mark here. Library documents are named by their path in that repository.

## Contents

- [Choose an install](#choose-an-install)
- [Before you start](#before-you-start)
- [Folders and names](#folders-and-names)
- [Install](#install)
- [Service](#service)
- [Connect clients](#connect-clients)
- [Update the runtime CLIs](#update-the-runtime-clis)
- [Upgrade and rollback](#upgrade-and-rollback)
- [Uninstall an earlier build](#uninstall-an-earlier-build)
- [Reach beyond the host](#reach-beyond-the-host)
- [Docker install (Linux VPS)](#docker-install-linux-vps)
- [Release](#release)
- [Done when](#done-when)
- [If it fails](#if-it-fails)

## Before you start

This section and the next ones up to [Service](#service) are the native install. For Docker, go to [Docker install](#docker-install-linux-vps).

- Run every step as the user who owns the runtime CLI logins, never as root. All uv paths follow the home directory of the user that runs uv, so install and run the service as the same user. Source: library `13-developer-tools-and-workflow/1304-package-and-tool-management/installing-python-services-with-uv.md`, <https://docs.astral.sh/uv/reference/storage/>.
- Expect `uv --version` to print 0.13.15 or newer. Install uv with its standalone installer, pinned: `curl -LsSf https://astral.sh/uv/0.13.15/install.sh | sh`, or `brew install uv` on a Mac that uses Homebrew. <https://docs.astral.sh/uv/getting-started/installation/>
- Expect `python3 --version` to be 3.13 or newer, or let uv provide Python 3.13 (`app/.python-version` pins it).
- For OpenCode install V2 with `npm install -g @opencode/cli@2.6.4`. Check `opencode --version` and `opencode models --standalone` as the service user. Use `opencode auth login` for a provider or use the free models without a login. OpenCode has no OS sandbox. Review [connector limits](../docs/configuration.md#connectors) and the provider's terms before unattended use.
- Install each other runtime CLI natively and sign in with its normal login: `claude`, then `/login`; `codex login`; `agy`, then sign in. On a Mac the logins may sit in the Keychain.
- On a Mac, run the gateway natively: a Mac login in the macOS Keychain leaves no file to mount (stack ADR 0002). On a Linux VPS, the [Docker install](#docker-install-linux-vps) is the alternative.
- Read each vendor's current terms before you run the CLIs unattended, Google's for Antigravity included.

## Folders and names

Every name is `mcp-agent-gateway` (MCP service layout v3). The gateway sorts its files into eight categories and keeps each in its own folder. The Linux folders follow the XDG Base Directory specification, <https://specifications.freedesktop.org/basedir-spec/latest/>, and the macOS folders follow Apple's `~/Library` folders.

| Category | Linux (systemd user unit) | macOS (launchd agent) | Docker |
| --- | --- | --- | --- |
| 1. Code and runtime | Clone (source for install and upgrade only, never written by the app); `~/.mcp-agent-gateway/`: the `.venv` and the copied service templates, rebuilt on upgrade | Same as Linux | The image: the gateway in `/app`, run as your uid and gid (`UID` and `GID` in `.env`) |
| 2. Config | `$XDG_CONFIG_HOME/mcp-agent-gateway/` (default `~/.config/mcp-agent-gateway/`, mode `0700`): `config.toml` (mode `0600`), seeded by `gw-admin setup` and edited by you; the Codex key file `mcp-agent-gateway-codex.env` (mode `0600`) | `~/Library/Application Support/mcp-agent-gateway/config/` | `config/config.toml` of the clone, bind-mounted read-write at `/config`; the entrypoint seeds it on the first start; `.env` holds no secret |
| 3. Secrets | `$XDG_CONFIG_HOME/mcp-agent-gateway/secrets/` (default `~/.config/mcp-agent-gateway/secrets/`, mode `0700`, made by `gw-admin setup`): one file per secret, mode `0600` or `0400` | `~/Library/Application Support/mcp-agent-gateway/secrets/` (mode `0700`, made by `gw-admin setup`; the Keychain is optional and unverified) | `./secrets/<name>` of the clone, granted as a Compose secret, read at `/run/secrets/<name>` |
| 4. Data | `$XDG_DATA_HOME/mcp-agent-gateway/` (default `~/.local/share/mcp-agent-gateway/`, mode `0700`, made by the gateway): database, hashed client keys, backups, and the team folders in `teams/` | `~/Library/Application Support/mcp-agent-gateway/data/` (team folders in `teams/`) | Volume `mcp-agent-gateway-data` at `/data` (team folders in `/data/teams`) |
| 5. State | `$XDG_STATE_HOME/mcp-agent-gateway/` (default `~/.local/state/mcp-agent-gateway/`, mode `0700`): empty, made by `gw-admin service install`; the gateway keeps no state file | `~/Library/Application Support/mcp-agent-gateway/state/` (not created) | `/state` in the container layer; no volume |
| 6. Cache | `$XDG_CACHE_HOME/mcp-agent-gateway/` (default `~/.cache/mcp-agent-gateway/`): empty, made by systemd; the gateway runs without it | `~/Library/Caches/mcp-agent-gateway/` (not created) | `/cache` in the container layer; no volume |
| 7. Runtime files | `$XDG_RUNTIME_DIR/mcp-agent-gateway/`, made by systemd and removed when the unit stops: empty, the gateway writes no pid or socket file | `$TMPDIR/mcp-agent-gateway/` (not created) | `/tmp/mcp-agent-gateway`; no volume |
| 8. Logs | `journalctl --user -u mcp-agent-gateway`; the gateway writes no log file, and `$XDG_STATE_HOME/log/mcp-agent-gateway/` is made for any file log | `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log`, written by launchd | `docker compose logs gateway`, kept by the `local` logging driver |

| Item | Native install | Docker install |
| --- | --- | --- |
| CLI logins | Each CLI's own folder (`~/.claude`, `~/.codex`, `~/.gemini`, `~/.local/share/opencode`); workers share them | Volume `mcp-agent-gateway-home` at `/home/gw`: fresh headless logins made inside the container, not copies of your own |
| Service | systemd user unit `mcp-agent-gateway.service`; launchd label `local.mcp-agent-gateway`, `~/Library/LaunchAgents/local.mcp-agent-gateway.plist` | Compose project `mcp-agent-gateway`, image `mcp-agent-gateway:local`, volumes `mcp-agent-gateway-data` and `mcp-agent-gateway-home`, and the workspace bind mount |
| Port | `127.0.0.1:8766` (registry: 8765 `mcp-gdrive-rag`, 8766 `mcp-agent-gateway`, 8767 the next MCP project) | Published as `127.0.0.1:8766:8766` only |
| MCP server name in clients | `mcp-agent-gateway` | `mcp-agent-gateway` |
| Client key variable | `MCP_AGENT_GATEWAY_API_KEY`; the Codex key file `mcp-agent-gateway-codex.env` sits in the configuration folder (mode `0600`; the layout allows a same-host key file the app writes) | A key you create is given to the client by hand |
| Settings variables | `GW_CONFIG`, `GW_DATA_DIR`, `GW_SECRETS_DIR`, `GW_STATE_DIR`, `GW_CACHE_DIR`, `GW_LOG_DIR`, `GW_RUN_DIR` (all optional) | The same, pointed at the container: `GW_CONFIG=/config/config.toml`, `GW_DATA_DIR=/data`, `GW_SECRETS_DIR=/run/secrets`, `GW_STATE_DIR=/state`, `GW_CACHE_DIR=/cache`, `GW_RUN_DIR=/tmp/mcp-agent-gateway` |

- Back up the configuration, secrets, and data folders (categories 2, 3, and 4), and keep the secrets private. The state, cache, runtime-file, and log folders can be lost.
- Config is what you edit (`config.toml` after setup seeds it, `.env`); data is what only the gateway writes ([docs/configuration.md](../docs/configuration.md#folders)). Keep secret values out of both.
- **Team folders are data.** A session that names no `cwd` works in `<data folder>/teams/<team label>`: `~/.local/share/mcp-agent-gateway/teams/` on Linux, `~/Library/Application Support/mcp-agent-gateway/data/teams/` on macOS, `/data/teams/` in the Docker volume. Only an explicit `[workspaces].root` moves them; `allowed_roots` alone does not, and `allowed_roots` may be empty.
- **Expiry deletes data.** `[workspaces].idle_days` (default 7) removes a team folder, with every file in it, that many days after its team's last activity; `0` keeps every folder. The gateway deletes only the folders it made and marked, named like a team label. Copy out what you keep, raise the setting, and never put your own files in a team folder.
- Keep the clone and the gateway's folders outside every `allowed_roots` entry. The gateway refuses a root you chose (an `allowed_roots` entry or an explicit `[workspaces].root`) that equals, contains, or lies inside its runtime, configuration, secrets, data, state, cache, log, or runtime-file folder, and a root that is `/` or your home folder. For a job's `cwd` (not for `allowed_roots`), the one exception is a path strictly inside the team-folder root `<data folder>/teams`, which the gateway made for that purpose. This is not isolation: workers run as your user and can read every one of these folders under `approvals = "auto"` ([SECURITY.md](../SECURITY.md)).
- The commands `mcp-gateway` and `gw-admin` are the same names as in earlier builds. Call them by their absolute path, such as `~/.mcp-agent-gateway/.venv/bin/gw-admin`.

### Secrets

The gateway issues its own client keys and keeps only their hashes, and each CLI keeps its own login, so no gateway feature reads a secret file yet. The mechanism is in place for the first one. A secret is a file, never an environment value. The gateway looks for secret `<name>` (lower-case letters, digits, and `-`) in this order:

1. The file named by `GW_<NAME>_FILE` (the variable holds only a path; `-` becomes `_`).
2. `$CREDENTIALS_DIRECTORY/<name>`, which systemd fills from the unit's `LoadCredential=` lines.
3. The secrets folder of the table above.

A file outside `$CREDENTIALS_DIRECTORY` must have mode `0600` or `0400`: a file that group or others can access is refused. `gw-admin service install` writes one `LoadCredential=<name>:<file>` line into the Linux unit for each file in the secrets folder. Whether `LoadCredential=` works in a systemd user unit on your host is unverified; if it fails, the gateway reads the secrets folder directly. `mcp-gateway check` prints one `secrets` line with each file's name and source, never a value. In Docker, put each secret in `./secrets/<name>` (folder `0700`, file `0600`, owned by `UID`) and grant it in `compose.yaml` under `secrets:`; Compose bind-mounts it with the host owner and mode, so the container user must be able to read the file.

## Install

1. Clone this repository anywhere, or update a clone, at the commit or tag to install. The clone is source only. Keep it outside every folder you will list in `allowed_roots`.

   ```bash
   git clone <repository-url> ~/src/mcp-agent-gateway
   ```

2. Install the production environment into the runtime folder `~/.mcp-agent-gateway` from `app/` of the clone (the runtime folder is disposable: delete it and run this step again to rebuild):

   ```bash
   cd ~/src/mcp-agent-gateway/app
   UV_PROJECT_ENVIRONMENT="$HOME/.mcp-agent-gateway/.venv" uv sync --locked --no-dev --no-editable
   ```

   Expect `~/.mcp-agent-gateway/.venv/bin/mcp-gateway` and `~/.mcp-agent-gateway/.venv/bin/gw-admin` to exist. `--locked` fails when `uv.lock` and `pyproject.toml` disagree; `--no-dev` skips the test packages; `--no-editable` installs every package into the environment, so it works without the clone. <https://docs.astral.sh/uv/concepts/projects/sync/>, <https://docs.astral.sh/uv/reference/environment/>
3. Copy the service templates and the version records into the install folder:

   ```bash
   cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.mcp-agent-gateway/
   ```

   `gw-admin service install` reads the templates from `service/` of the folder that holds `.venv`.
4. Set up the host. `--root` is optional: pass it once per folder where clients may name a `cwd`. Without it, `allowed_roots` stays empty and every session works in its team folder in the data folder:

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/gw-admin setup --root ~/code --root ~/work
   ```

   It finds each CLI (the configured path, then `claude`, `codex`, `agy`, `opencode` on `PATH`), checks its login, runs the contract check per runtime (version, login, models, a smoke run, an interrupt, and the isolation of the gateway entries), records each result in `gateway.db`, and seeds `config.toml` with mode `0600` in the configuration folder (mode `0700`), keeping any other key already there; it also makes the empty secrets folder (mode `0700`). The folders are in the [table above](#folders-and-names): `~/Library/Application Support/mcp-agent-gateway/{config,secrets}/` on macOS, `~/.config/mcp-agent-gateway/` on Linux. Expect exit code 0, one `pass <name> <version> approvals <mode>` line per working runtime, a note on the vendors' terms, `wrote <config path>`, and on the first run `made <secrets folder> (mode 0700) for secret files`. Fix each `fail <name> <reason>` line and run `setup` again. `--check` runs the checks and records their results in the database, but writes no `config.toml` and makes no secrets folder. Each check spends a little model usage.
5. Review `config.toml` in the configuration folder; it is yours from now on (copy settings from `config.example.toml`). `approvals` is `"auto"` for every runtime by default, which runs each CLI unattended with your full user access ([docs/configuration.md](../docs/configuration.md#approvals-modes), [SECURITY.md](../SECURITY.md)). Keep the gateway's folders outside every allowed root, and read the warning about team folders in [Folders and names](#folders-and-names): an idle team folder is deleted with its files after `[workspaces].idle_days`.
6. Check the installation:

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/mcp-gateway check
   ```

   Expect exit code 0, one `ok` line each for `config`, `database`, `notify_codex`, and `secrets` (it lists each secret file by name, `none` when the folder is empty), and one line per runtime: `ok` (or `skip` when disabled) with its `approvals <mode>`.
7. Install the service ([Service](#service)), then connect the clients ([Connect clients](#connect-clients)).

End state: `curl -s http://127.0.0.1:8766/healthz` returns `{"status":"ok"}`, and a connected client lists the enabled tools of `mcp-agent-gateway`.

- Running `uv sync` in `~/.mcp-agent-gateway` instead of `app/` of the clone fails: the vendored packages under `app/packages/` resolve only inside the clone.
- On a Mac with the user logged in, the launchd agent ran jobs of all three CLIs (macOS 27.3, arm64, 2026-12-16; [test-report.md](../test-report.md#unreleased-native-and-docker-installs-on-a-mac-2026-12-16)). Keep the Mac logged in: whether a launchd agent reads Keychain logins with no console login is unverified (stack gap G4).

## Service

Install, replace, or remove the service with one command each, as the user who runs the gateway:

```bash
~/.mcp-agent-gateway/.venv/bin/gw-admin service install
~/.mcp-agent-gateway/.venv/bin/gw-admin service uninstall
```

- `service install` renders `service/local.mcp-agent-gateway.plist.template` (macOS) or `service/mcp-agent-gateway.service.template` (Linux) with your home folder, the install folder, and a `PATH` that holds each configured CLI's folder; writes it to `~/Library/LaunchAgents/local.mcp-agent-gateway.plist` or `~/.config/systemd/user/mcp-agent-gateway.service`; loads it; and waits up to 15 seconds for `/healthz`. On macOS it also creates the log folder `~/Library/Logs/mcp-agent-gateway/` (mode `0700`), where launchd writes `out.log` and `err.log`. On Linux the unit sets `ConfigurationDirectory=`, `StateDirectory=`, `CacheDirectory=`, `LogsDirectory=`, and `RuntimeDirectory=` to `mcp-agent-gateway`, each with mode `0700`, so systemd creates those folders; the gateway creates the data folder itself. `service install` makes the state folder before the first start ([State folder linked to the configuration folder](#state-folder-linked-to-the-configuration-folder-linux)). When the secrets folder holds files, the unit gets one `LoadCredential=<name>:<file>` line per file, never a value. Exit 0 means the service answers. An existing service file is unloaded and replaced. The unit sets `PATH`, because a service gets no login-shell `PATH`.
- On Linux, `service install` prints `loginctl enable-linger <user>` when linger is off. Run it once, so the user manager starts at boot and stays after logout. <https://www.freedesktop.org/software/systemd/man/latest/loginctl.html>
- `service uninstall` unloads and removes the service file and keeps the configuration and the data folder.
- Restart after a configuration change: `launchctl kickstart -k gui/$(id -u)/local.mcp-agent-gateway` on macOS, `systemctl --user restart mcp-agent-gateway` on Linux.
- Status: `launchctl print gui/$(id -u)/local.mcp-agent-gateway` on macOS, `systemctl --user status mcp-agent-gateway` on Linux.
- Logs: `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log` on macOS, which launchd does not rotate; rotate them with `newsyslog` (a file in `/etc/newsyslog.d/` that names the two logs, a size limit, and a count; unverified). `journalctl --user -u mcp-agent-gateway` on Linux (unverified).
- The launchd agent sets `ExitTimeOut` to 40 seconds and the systemd unit `TimeoutStopSec=40` with `KillMode=control-group`, above the gateway's 30-second shutdown, so running jobs are interrupted and their process groups killed before the service manager kills the gateway. launchd's own default is "system-defined" per the launchd.plist(5) man page (unverified on a current Apple page). <https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html>
- A service runs no login shell. When a runtime CLI is a Node script, the folder of `node` must be on the service `PATH`; edit the service file by hand when `service install` did not add it.
- Fallback when user units are unavailable on Linux: a system unit with `User=<user>`; the CLIs must then be logged in under that user.

### State folder linked to the configuration folder (Linux)

Earlier builds of `service install` let systemd make the state folder. systemd 254 and later, when the state folder is missing and the configuration folder of the same name exists, assume an upgrade from systemd 253 or older and make `~/.local/state/mcp-agent-gateway` a symlink to `~/.config/mcp-agent-gateway`. The gateway still runs, but deleting the contents of the "state" folder then deletes `config.toml` and `secrets/`.

- Repair: run `gw-admin service install` again. It removes that link, never what it points to, and makes a real folder with mode `0700`. A link with any other target text and an existing folder stay as they are. If it reports `cannot make the state folder`, look at the link with `ls -ld`, remove the link itself with `rm` (no trailing slash), and run `service install` again.
- `service install` reads `XDG_STATE_HOME` and `XDG_CONFIG_HOME` from your shell. If you set them, set the same values for the systemd user manager (`~/.config/environment.d/`), or the two use different folders.
- Check: `ls -ld ~/.local/state/mcp-agent-gateway` starts with `drwx------`.
- If you delete the state folder, run `service install` again before the next restart, or systemd makes the link again.

### Antigravity signed in over SSH (Linux)

Do this on a Linux host where you signed in to `agy` over SSH. Without it, the service reports `antigravity` as not logged in and disables it, although `agy` works in your SSH session ([cause and detection](../docs/troubleshooting.md#antigravity-login-under-a-linux-service)).

1. Create the drop-in `~/.config/systemd/user/mcp-agent-gateway.service.d/antigravity-login.conf`:

   ```ini
   [Service]
   Environment="SSH_CONNECTION=127.0.0.1 1 127.0.0.1 22"
   ```

2. Load it and restart:

   ```bash
   systemctl --user daemon-reload
   systemctl --user restart mcp-agent-gateway
   ```

3. Call the `runtimes` tool from a client and expect `antigravity` enabled and logged in. Do not rely on `gw-admin setup` or `mcp-gateway check` over SSH: both pass without the drop-in.

- The value is a placeholder that makes `agy` act as in an SSH session; it opens no connection. The workers of the other CLIs also see the variable.

## Connect clients

Every client sends `Authorization: Bearer <key>`. Each connection is a new client with its own key, the `simple` tool set unless `--tools full`, and peers on unless `--no-peers`. One key reaches every enabled runtime.

### gw-admin connect

On the gateway host, in a terminal of your own, not inside a Claude Code session:

```bash
~/.mcp-agent-gateway/.venv/bin/gw-admin connect claude-code --dry-run   # print the steps, key redacted
~/.mcp-agent-gateway/.venv/bin/gw-admin connect claude-code             # key "claude-code", server "mcp-agent-gateway", user scope
~/.mcp-agent-gateway/.venv/bin/gw-admin connect codex                   # key "codex", env file + codex mcp add
```

- Claude Code: the command runs `claude mcp get mcp-agent-gateway` first and stops on an existing entry, then `claude mcp add-json --scope user mcp-agent-gateway -` with the JSON on stdin, so the key never reaches a command line. Claude Code keeps the key in `~/.claude.json`. Needs Claude Code v2.1.327 or later. <https://code.claude.com/docs/en/mcp>
- Codex: the command writes `mcp-agent-gateway-codex.env` in the configuration folder ([table above](#folders-and-names); mode `0600`; the layout's exception for a key file that the app writes for a same-host client) with `export MCP_AGENT_GATEWAY_API_KEY=<key>` and runs `codex mcp add mcp-agent-gateway --url http://127.0.0.1:8766/mcp --bearer-token-env-var MCP_AGENT_GATEWAY_API_KEY`. Add the printed line `[ -f <file> ] && . <file>` (the path is quoted when it has a space, as on macOS) to your shell profile and start Codex from a new shell. A Codex started from a desktop app reads no shell profile, so it does not get the key this way. <https://learn.chatgpt.com/docs/extend/mcp>
- Inside a Claude Code session (`CLAUDECODE=1`), `connect claude-code` exits 2 with a hint and creates no key, because `claude mcp add-json ... -` refuses stdin there. `--dry-run` works anywhere.
- Options: `--name`, `--principal`, `--scopes`, `--tools simple|full`, `--no-peers`, `--url`, `--server-name`, `--cli`, `--env-var`, `--replace`, `--dry-run`.
- To connect again, pass a new `--name`: `connect codex --name codex-2` replaces the Codex entry, and `connect claude-code --name claude-2 --replace` removes and re-adds the Claude Code entry. Once the client accepts the new key, `gw-admin` revokes the earlier key of the same client and server name and prints its key id. A failed client command revokes the new key and restores the earlier env file.
- Both commands act only on the named server entry (`--server-name`, default `mcp-agent-gateway`).
- Check: `claude mcp get mcp-agent-gateway` shows `Authorization: [REDACTED]`; `codex mcp list` lists `mcp-agent-gateway`; each client lists the enabled tools of `mcp-agent-gateway` and answers `runtimes`.

### claude.ai connector

claude.ai connects from Anthropic's cloud, so it needs a public HTTPS URL that the host's own front proxy serves ([Reach beyond the host](#reach-beyond-the-host)).

1. On the gateway host, in a terminal, run `~/.mcp-agent-gateway/.venv/bin/gw-admin connect claude-ai --url https://<public host>/mcp`. It refuses a missing URL, `http://`, `127.0.0.1`, and `localhost`, and prints the form values: name `mcp-agent-gateway`, the URL, authentication "Static headers", header `Authorization`, value `Bearer <key>`.
2. In claude.ai, add a custom connector with those values, then clear the key from the terminal scrollback.
3. Open a chat, enable the connector, and ask it to list its tools. Expect the enabled tools.

- claude.ai cannot edit connector authentication: to change the key, run `connect claude-ai --name <new key name> --url <https URL>`, remove the connector, and add it again; the new key revokes the earlier one. <https://claude.com/docs/connectors/building/authentication>
- On Team and Enterprise plans every member shares that key; add `--principal team` when members must not see the owner's sessions.
- The connector listed tools and answered calls in a partial live run on 2026-12-15, with a key that `connect claude-ai` did not make; the `connect claude-ai` steps are untested live until case `T0401-32` runs in full ([test-report.md](../test-report.md#live-run-on-linux-vps-2026-12-15)).

### Manual entries

For other clients, other scopes, and other machines. Create a key with `~/.mcp-agent-gateway/.venv/bin/gw-admin key create --name <client>`, which prints `gwk_<key_id>_<secret>` once; add `--scopes read` for a read-only client or `--tools full` for the 12 full tools (plus the 3 file tools when `[files].enabled` is true). Supply the key in the variable `MCP_AGENT_GATEWAY_API_KEY`, never as a literal value in a committed file.

- Claude Code: `claude mcp add --transport http --scope user mcp-agent-gateway http://127.0.0.1:8766/mcp --header 'Authorization: Bearer ${MCP_AGENT_GATEWAY_API_KEY}'`, or an entry with `"type": "http"`, the URL, and `"headers": {"Authorization": "Bearer ${MCP_AGENT_GATEWAY_API_KEY}"}` in a project's `.mcp.json`. Whether `claude mcp add --header` expands `${VAR}` at add time is unverified; confirm with `claude mcp get mcp-agent-gateway`.
- Codex: a table `[mcp_servers.mcp-agent-gateway]` with `url = "http://127.0.0.1:8766/mcp"` and `bearer_token_env_var = "MCP_AGENT_GATEWAY_API_KEY"` in `~/.codex/config.toml`. Name the entry `mcp-agent-gateway` and keep it out of project `.codex/config.toml` files, so Codex workers turn it off and never hold its key.
- Antigravity: `agy mcp add --type http -H "Authorization: Bearer $MCP_AGENT_GATEWAY_API_KEY" gw-local http://127.0.0.1:8766/mcp`. This stores the expanded key in `~/.gemini/config/mcp_config.json`; keep that file out of every repository. Whether `agy acp` workers load these entries is unverified, and the gateway cannot turn them off, so prefer no gateway entry in Antigravity's own configuration on the gateway host.
- VS Code: register an HTTP MCP server with the URL and an `Authorization: Bearer` header; the exact entry format is unverified, so read VS Code's official MCP configuration page first.
- Run `gw-admin key list` and expect a row per active key with no secret (only the header line when none is active; `--all` adds revoked keys, `--json` prints JSON). Treat a key pasted into chat, a ticket, or a log as exposed and revoke it with `gw-admin key revoke <name>`.

## Update the runtime CLIs

Claude Code and the Antigravity CLI update themselves by default, and a new CLI version can break an adapter. The gateway checks each new version before its first job; this procedure updates a CLI on purpose.

1. See each CLI's version and contract state: call the `runtimes` tool from a client, or run:

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/gw-admin runtimes check all
   ```

2. Update one runtime or all, as the user who owns the gateway, never as root:

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/gw-admin runtimes update all
   ```

   For each runtime it refuses new jobs (`runtime_updating`), waits up to `--timeout` seconds (default 600) for running jobs (`--force` stops those still running after the timeout; add `--timeout 0` to stop them at once), prints and runs the vendor's update command for the detected install method, and runs the contract check. When the install method is unknown, it prints the vendor's commands and runs nothing: run the one that fits your install, or pass `--method <method>`.
3. Expect exit code 0, a `<runtime>: version <before> -> <after>` line, and `contract ok` per runtime. On `contract failed at <step>`, the gateway refuses that runtime's jobs: roll the CLI back with the vendor's method, or wait for a fixed adapter, then run `gw-admin runtimes check <runtime>`.

End state: `gw-admin runtimes check all` exits 0, and `runtimes` shows `contract_state: "ok"` on the new version of each runtime.

- To keep a CLI from changing between checks, turn its auto-update off with the vendor's setting; otherwise the check before the next job catches the change. Source: library `09-artificial-intelligence/0903-ai-agents-and-tool-protocols/driving-coding-agent-runtimes.md`, section "Update commands and auto-update".
- On a native install use `gw-admin runtimes check opencode` or `gw-admin runtimes update opencode`. The resolved path identifies `curl` (`~/.opencode/bin`), `npm` (`node_modules`), or `brew` (Homebrew). For an unknown path specify the correct method, for example `--method curl`. OpenCode workers disable automatic updates. For Docker rebuild with the desired pin.
- Set `[runtimes].daily_check = true` to add one check per runtime a day.

## Upgrade and rollback

Upgrade an install to a later version. An install made with the earlier names is not upgraded: see [Uninstall an earlier build](#uninstall-an-earlier-build).

1. Pause and wait for running jobs when they matter: `~/.mcp-agent-gateway/.venv/bin/gw-admin pause`, then `gw-admin status`. A restart fails every running job with `gateway_restart`.
2. Update the clone: `git -C ~/src/mcp-agent-gateway pull`, or check out the release tag.
3. Sync with a reinstall of the 9 local production packages, because their version stays the same between builds and a plain sync keeps the installed code:

   ```bash
   cd ~/src/mcp-agent-gateway/app
   UV_PROJECT_ENVIRONMENT="$HOME/.mcp-agent-gateway/.venv" uv sync --locked --no-dev --no-editable \
     --reinstall-package mcp-gateway --reinstall-package gw-jobs --reinstall-package gw-store \
     --reinstall-package gw-auth --reinstall-package gw-tooling --reinstall-package gw-runtime-claude \
     --reinstall-package gw-runtime-codex --reinstall-package gw-runtime-antigravity --reinstall-package gw-runtime-opencode
   cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.mcp-agent-gateway/
   ```

4. Run `~/.mcp-agent-gateway/.venv/bin/mcp-gateway check`; expect exit code 0.
5. Restart: `launchctl kickstart -k gui/$(id -u)/local.mcp-agent-gateway` on macOS, `systemctl --user restart mcp-agent-gateway` on Linux. When the upgrade changes the service template ([CHANGELOG.md](../CHANGELOG.md)), run `gw-admin service install` instead, which writes the new service file and restarts the service. A new migration runs at start, after a `gateway-pre-migrate-*.db` backup in `backups/` of the data folder.
6. Run `gw-admin resume` if you paused in step 1.

- Roll back by checking out the previous tag in the clone and repeating steps 3 to 5. A database already migrated forward stays at its version; when the older code cannot open it, stop the service and restore the `gateway-pre-migrate-*.db` backup (unverified: no test covers a rollback across a migration). <https://docs.astral.sh/uv/concepts/projects/sync/>

## Uninstall an earlier build

Builds before the MCP service layout used the names `agent-gateway` (folder `~/.agent-gateway`, unit `agent-gateway.service`, label `local.agent-gateway`, client entry `agent-gateway`, key variable `AGENT_GATEWAY_API_KEY`). The names changed without a migration, so remove that install and install again; its sessions, jobs, and keys are not carried over.

1. Remove the service with the old command: `~/.agent-gateway/.venv/bin/gw-admin service uninstall`; on Docker, `docker compose -p agent-gateway down -v`.
2. Remove the client entries and files: `claude mcp remove --scope user agent-gateway`, `codex mcp remove agent-gateway`, the old env file `~/.config/agent-gateway/agent-gateway-codex.env`, and its profile line.
3. Delete `~/.agent-gateway`, `~/.config/agent-gateway`, and `~/.local/share/agent-gateway` (the old database), and the old logs `~/Library/Logs/agent-gateway.*.log`.
4. Do [Install](#install), [Service](#service), and [Connect clients](#connect-clients). Clients now list the tools of `mcp-agent-gateway` (Claude Code: `mcp__mcp-agent-gateway__<tool>`).

### From layout v2 to layout v3

The folders changed again without migration code.

- Docker: upgrade in place. [Back up](#back-up) the data volume, then follow [Update](#update). An install of `2ee1de8` upgraded this way to `344f96d` on 2026-12-17 and kept its volumes, `config.toml`, and logins ([test-report.md](../test-report.md#unreleased-docker-upgrade-on-an-arm64-linux-vps-2026-12-17)).
- Native: install fresh. Stop the service and run `gw-admin service uninstall` first.

What changed for an existing install:

- Team folders now default to `<data folder>/teams/<team label>`, not `<first allowed root>/mcp-agent-gateway-workspaces/<team label>`. Folders left in the old place stay there and are no longer cleaned up. To keep using them, set `[workspaces].root` to that folder in `config.toml`.
- macOS logs moved from `~/Library/Logs/mcp-agent-gateway.{out,err}.log` to `~/Library/Logs/mcp-agent-gateway/{out,err}.log`; configuration, data, and state moved under `~/Library/Application Support/mcp-agent-gateway/`. Linux paths are unchanged, apart from the new secrets, state, cache, and log folders. Move `config.toml` and the data folder by hand if you want to keep them, and remove the old log files.
- Docker logs use the `local` driver instead of `json-file`; `docker compose up -d` recreates the container with it.
- `allowed_roots` may be empty, and `gw-admin setup` needs no `--root` on the first run.

## Reach beyond the host

The gateway serves loopback only (`listen_host = "127.0.0.1"`); in the Docker install it listens on all interfaces of its container, and Docker publishes the port on the host's `127.0.0.1` only. Either way, the address to reach is `127.0.0.1:8766` on the host. Exposing it to other machines or to the claude.ai connector is the host's job, outside this project.

- Put a tunnel or reverse proxy in front that terminates HTTPS, sends `Host: <public_hostname>`, and forwards `Authorization` unchanged.
- Set `public_hostname` in `config.toml` to that host name, then restart the service (Docker: `docker compose restart gateway`).
- To share one host name between services by path, set `public_path` to the path the proxy forwards, such as `/agents`, and publish only that path. The endpoint is then `https://<public host>/agents`; local clients and workers keep using `/mcp`.
- Keep inbound traffic on the port blocked in the host firewall; the front proxy reaches the gateway on `127.0.0.1`.
- Allow responses held open for up to 90 seconds, with an SSE comment every `keepalive_s` seconds, for `wait` and task results.
- Check from another machine: `curl -s -o /dev/null -w '%{http_code}' -X POST https://<public host>/mcp` prints `401`; with `public_path`, use that path instead of `/mcp`.

### Cloudflare Tunnel

Settings for a published route of a Cloudflare Tunnel that runs on the gateway host, checked with a remotely-managed tunnel and cloudflared 2026.12.0:

| Setting | Value |
| --- | --- |
| Hostname | `mcp.<domain>` |
| Path | An anchored regex, such as `^/agents(/files/.*)?$` (`^/agents$` when `[files].enabled = false`). An unanchored `agents` matches anywhere in the path |
| Service URL | `http://127.0.0.1:8766`, with no path |
| HTTP Host Header (`httpHostHeader`) | `mcp.<domain>`, the public host name |
| `public_hostname` in `config.toml` | `mcp.<domain>`, the same name |
| `public_path` in `config.toml` | `/agents`, the path the regex matches; leave it empty when the route publishes `/mcp` |

- The Path field only selects the route; the tunnel forwards the request path unchanged. `cloudflared tunnel ingress validate` rejects a service URL with a path (`ingress rules don't support proxying to a different path on the origin service`), so the gateway must serve the public path itself through `public_path`.
- With the Path `^/agents(/files/.*)?$`, a file went up and down through ticket URLs, and `/mcp`, `/healthz`, and `/agents/other` gave 404 from outside (2026-12-17, [test-report.md](../test-report.md#unreleased-docker-upgrade-on-an-arm64-linux-vps-2026-12-17)).
- `Authorization` passes through the tunnel unchanged: a request without a key gets the gateway's own 401.
- A `wait` of about one minute returned through the tunnel, with an SSE comment every 15 seconds. The full 90 seconds is untested.

## Docker install (Linux VPS)

One image holds the gateway and four CLIs (`claude`, `codex`, `agy`, `opencode`). You build it on the VPS, sign in where required inside the container, and run setup. The build pulls its base image and dependencies from external registries and download services; the finished image stays on the host. The files are [compose.yaml](../compose.yaml) at the repository root, [deployment/docker/Dockerfile](docker/Dockerfile), and [deployment/docker/entrypoint.sh](docker/entrypoint.sh); the test harness (`tests/docker/compose.yaml` and `tests/docker/Dockerfile`) is a different thing and is not for deployment. Both installs use port 8766 by default. To run them together, follow [Choose an install](#choose-an-install).

The image also builds and runs on Docker Desktop for Mac (arm64): tested on 2026-12-16 with the build, the health check, the key and `Host` checks, and the MCP calls ([test-report.md](../test-report.md#unreleased-native-and-docker-installs-on-a-mac-2026-12-16)). On a Mac, native stays the recommended install: a Keychain login of the Mac cannot be reused in a container, and workers see only the mounts.

On an ARM64 Ubuntu VPS, an upgraded install ran jobs of all three CLIs from the claude.ai connector on 2026-12-17, and the logins survived a restart ([test-report.md](../test-report.md#unreleased-docker-upgrade-on-an-arm64-linux-vps-2026-12-17)). Those logins were copied from the host: a login made inside the container is unverified.

### What you need

- A Linux VPS with Docker Engine 28 or newer (a port published on `127.0.0.1` then stays unreachable from the LAN) and the Compose plugin 2.24 or newer (`docker compose version`; the build uses an additional build context and `env_file` uses `required: false`), git, and about 6 GB of free disk: the image is about 2.4 GB on disk (a 0.65 GB download of layers), plus the build cache and the volumes.
- Outbound access while building to Docker Hub (`python:3.13-slim`), the Debian APT mirror (`deb.debian.org`, over HTTP, or HTTPS when you add a proxy CA), `pypi.org` and `files.pythonhosted.org`, `nodejs.org`, `registry.npmjs.org`, `antigravity.google`, the Antigravity release service `antigravity-cli-auto-updater-974169037036.us-central1.run.app`, `storage.googleapis.com`, and the artifact host that the release manifest returns; and to each vendor's login and API hosts while running.
- x86_64 (Linux VPS) and arm64 (Docker Desktop for Mac, Ubuntu VPS) are tested for the build and start. Real jobs in the container are tested on the arm64 VPS only.
- An account for each CLI you want. You may leave one out: `gw-admin setup` enables only the runtimes that pass.

### Install

Run every command from the root of the clone, where `compose.yaml` is.

1. Clone the repository and build the image. Keep the clone outside the workspace folder you mount at `/work`.

   ```bash
   git clone <repository-url> ~/src/mcp-agent-gateway
   cd ~/src/mcp-agent-gateway
   cp .env.example .env            # then edit it: set UID and GID to the numbers `id -u` and `id -g` print
   chmod 0600 .env
   mkdir -p ~/mcp-workspace/mcp-agent-gateway config   # as yourself, so you own them
   chmod 0700 config
   mkdir -m 0700 secrets                                # only when you add a secret file (its files mode 0600)
   docker compose build
   docker compose up -d
   ```

   Expect `docker compose ps` to show `gateway` as `healthy` within about 30 seconds. The container runs as your uid and gid, so the folders it writes belong to you. On its first start the entrypoint writes `config/config.toml` with `listen_host = "0.0.0.0"`, `allowed_roots = ["/work"]`, and all four runtimes disabled, so the gateway starts before any CLI is signed in. `.env` (optional, mode `0600`) holds `UID`, `GID`, the workspace folder `MCP_WORKSPACE_DIR` (default `~/mcp-workspace/mcp-agent-gateway`), build versions, and proxy values, and never a secret value: a secret is a file in `./secrets/` that you grant in `compose.yaml` ([Secrets](#secrets)). Write `UID` and `GID` in `.env` as numbers: a shell's own `UID` is read-only, and an exported value beats `.env`. On a Mac the group id is usually 20, which Debian already uses for `dialout`; the image then puts the user in that group and builds. Keep both ids stable after the first start: a rebuild leaves the ownership of the existing volumes and bind mounts alone. To change them, stop the gateway, change the ownership of the data and home volumes and of `config/` and the workspace folder to the new ids, then rebuild and recreate the container.
2. Sign in inside the container where needed. Follow each CLI's prompts. Skip the last command to use OpenCode free models.

   ```bash
   docker compose exec -it gateway claude auth login
   docker compose exec -it gateway codex login --device-auth
   docker compose exec -it gateway agy login --no-browser
   docker compose exec -it gateway opencode auth login
   ```

   Other methods are in each vendor's documentation: `claude setup-token`, `codex login --with-api-key`, and API keys. Never write a key into a file of this repository or into `.env`. Compose keeps `/home/gw` (`~/.claude`, `~/.claude.json`, `~/.codex`, `~/.gemini`, `~/.local/share/opencode`) in the volume `mcp-agent-gateway-home` across `down`, `up`, and rebuilds, so credentials the CLIs write there persist on disk. These sign-in commands are unverified inside the container. Read each vendor's current terms before you run the CLIs unattended, Google's for Antigravity included.
3. Run setup. It finds the four CLIs on `PATH`, checks each login, runs the contract check per runtime (a little model usage), and updates `/config/config.toml` with `enabled = true` for each runtime that passes, keeping `listen_host` and `allowed_roots`:

   ```bash
   docker compose exec gateway gw-admin setup
   docker compose restart gateway
   ```

   Expect exit code 0 and one `pass <name> <version> approvals auto` line per working runtime. Fix each `fail <name> <reason>` line (usually a missing login) and run `setup` again. The restart is required: the gateway reads its settings only at start, and until then it runs with every runtime disabled.
4. Check:

   ```bash
   docker compose exec gateway mcp-gateway check
   curl -s http://127.0.0.1:8766/healthz
   ```

   Expect `ok` lines (the `warning: listen_host 0.0.0.0 is not loopback` is normal in the image) and `{"status":"ok"}`.

The image sets `SSH_CONNECTION="127.0.0.1 1 127.0.0.1 22"` for every process, a placeholder that asks `agy` for its SSH login behavior (a login file under `~/.gemini/antigravity-cli/`, as in [Antigravity signed in over SSH](#antigravity-signed-in-over-ssh-linux)) instead of a system keyring that the container lacks; it opens no connection. Do not unset it. An `agy` login file copied from a host worked and survived a container restart (2026-12-17). Whether `agy login --no-browser` in the container writes that file is unverified: after your first login, run `docker compose restart gateway`, then `docker compose exec gateway agy login --status`, and expect a signed-in answer.

### Connect clients

The clients run on other machines, so the commands that edit a client's own configuration (`gw-admin connect claude-code` and `connect codex`) do not apply inside the container. Create a key and give it to the client ([Manual entries](#manual-entries)), or print the claude.ai form:

```bash
docker compose exec gateway gw-admin key create --name laptop
docker compose exec gateway gw-admin connect claude-ai --url https://<public host>/mcp
```

A client on another machine reaches the gateway through the host's `127.0.0.1:8766`:

- A tunnel for one person, with nothing exposed: `ssh -N -L 8766:127.0.0.1:8766 <user>@<vps>` on the client machine, then use `http://127.0.0.1:8766/mcp` with the key, as in [Manual entries](#manual-entries). The tunnel keeps `Host: 127.0.0.1:8766`, which the gateway accepts.
- A public HTTPS name for claude.ai or several machines: put a tunnel or reverse proxy on the VPS that forwards to `http://127.0.0.1:8766` as [Reach beyond the host](#reach-beyond-the-host) describes. Set `public_hostname` (and `public_path` if you share the host name) in `config/config.toml`:

  ```bash
  # edit config/config.toml on the host (the entrypoint seeded it); keep it mode 0600 or 0644
  docker compose restart gateway
  ```

- Keep the container port at 8766 and publish `127.0.0.1:8766`: the gateway compares the port of the `Host` header with its own `port`, so a direct client of another host port such as `127.0.0.1:18766:8766` gets 421 while `docker compose ps` still shows `healthy`. To test such a mapping, send `-H 'Host: 127.0.0.1:8766'`. For a new direct-client port, set `port` in `config/config.toml`, use the same number on both sides of the Compose port mapping, update the URL and `Host` header of the image health check, and run `docker compose up -d --build gateway`.
- Never edit `compose.yaml` to publish the port on `0.0.0.0`, and never publish it by `-p 8766:8766`: the gateway would then answer on the VPS's public address without HTTPS. The compose file binds `127.0.0.1:8766:8766`; check with `docker compose port gateway 8766`, which prints `127.0.0.1:8766`.

Clients send container paths in `cwd`, for example `/work/code/app`, never VPS paths. A new session with no `cwd` works in its team folder `/data/teams/<team label>` in the data volume; the seeded `allowed_roots = ["/work"]` does not move it. To keep team folders in a host folder instead, set `[workspaces].root` to a folder inside `/work` in `config/config.toml`, such as `/work/mcp-agent-gateway-workspaces`; those folders are then your data on the host, and the gateway still deletes an idle one after `idle_days`.

### Mount project folders

Workers can read and write only what the container holds: the volumes, `/config`, and the folders you mount. `/work` is a bind mount of `MCP_WORKSPACE_DIR`; to give workers another project folder of the VPS, add a bind mount under `/work` in `compose.yaml`:

```yaml
    volumes:
      - mcp-agent-gateway-data:/data
      - ./config:/config
      - mcp-agent-gateway-home:/home/gw
      - ${MCP_WORKSPACE_DIR:-~/mcp-workspace/mcp-agent-gateway}:/work
      - /srv/code:/work/code
```

Do not bind-mount a host folder over `/data`, `/state`, `/cache`, `/config`, or `/run/secrets` in this way: the gateway refuses an allowed root that equals, contains, or lies inside them.

Create the host folder first and make it writable and traversable for the container's uid and gid (your `UID` and `GID` of `.env`); if a root-owned folder should be yours on Linux, an administrator can run `sudo chown -R "$(id -u):$(id -g)" /srv/code`. Keep the gateway's own folders out of it, then run `docker compose up -d` to apply it. The path `/work` is the one `allowed_roots` entry; to allow another folder, mount it elsewhere and run `docker compose exec gateway gw-admin setup --root /work --root /srv/other`.

### Volumes and what lives where

| Where | What | Survives `down`/`up` and a rebuild |
| --- | --- | --- |
| Image | `claude`, `codex`, `agy`, Node.js, the gateway in `/app` (your uid and gid); versions are fixed by the build | Replaced by every rebuild |
| Volume `mcp-agent-gateway-data` at `/data` | The database, hashed client keys, backups, and the team folders in `/data/teams`: the data to back up | Yes; `down -v` deletes it, and the gateway deletes an idle team folder after `idle_days` |
| `config/` of the clone at `/config` (read-write bind mount) | `config.toml`, seeded on the first start and rewritten by `gw-admin setup` | It is on the host |
| Volume `mcp-agent-gateway-home` at `/home/gw` | CLI home files (`~/.claude`, `~/.claude.json`, `~/.codex`, `~/.gemini`, `~/.local/share/opencode`), including any credentials the CLIs write there; not your own logins | Yes; `down -v` deletes it |
| Bind mount `MCP_WORKSPACE_DIR` at `/work` | The allowed root: your own project folders and anything workers create under `/work` | They are on the host |
| Compose secrets from `./secrets/` at `/run/secrets` | One file per secret you add; none by default | They are on the host |
| `/cache`, `/state`, `/tmp/mcp-agent-gateway` (container layer) | Empty: the gateway keeps no cache, state, or runtime file yet | No; no volume backs them |
| Bind mounts under `/work` | The host folders you chose | They are on the host |

The CLIs are in the image on purpose: Docker fills a named volume only the first time, so CLIs kept in a volume would silently stay old after an update. For the same reason `gw-admin runtimes update` is not the way to update here, and both vendors' self-updaters are off in the image (`DISABLE_AUTOUPDATER=1`, `AGY_CLI_DISABLE_AUTO_UPDATE=true`).

### Update

```bash
git pull
docker compose build --pull --no-cache
docker compose up -d
```

`--pull` checks for a newer base image, and `--no-cache` makes the build run the CLI installers again: without it, Docker reuses the cached CLI layers (the arguments are unchanged), and the update changes none of them. `up -d` replaces the container; a rebuild preserves the data and home volumes. The gateway checks each changed CLI version before its first job ([Update the runtime CLIs](#update-the-runtime-clis)); read `docker compose exec gateway gw-admin runtimes check all` afterwards. To pin a version, set it in the shell or in the `.env` file next to `compose.yaml` before `build`: `CLAUDE_CODE_VERSION=<version>`, `CODEX_VERSION=<version>`, `NODE_VERSION=v<version>`. The Dockerfile pins `@opencode/cli@2.6.4`. `agy` cannot be pinned: its installer fetches the current release. Roll back by checking out the earlier tag and building again; the database rules of [Upgrade and rollback](#upgrade-and-rollback) apply.

### Logs, stop, restart

- In a script that the shell reads from standard input, such as `ssh <vps> 'bash -s' < script.sh`, add `</dev/null` to each `docker compose exec -T` command: otherwise it reads the rest of the script, and the commands after it never run.
- `docker compose logs -f gateway` shows the gateway log, kept by the `local` logging driver (it rotates by default and keeps 100 MB per container); `ps` shows the health.
- `docker compose restart gateway` after a change of `config/config.toml`. A change of `.env` that the service uses needs `docker compose up -d --force-recreate gateway` (add `--build` for build arguments such as the CLI versions): a restart keeps the old environment. `stop` and `down` interrupt running jobs within 30 seconds (the compose file allows 40).
- The container restarts after a reboot or a crash (`restart: unless-stopped`) when the Docker service starts at boot (`systemctl enable docker`).
- `gw-admin service install` and `uninstall` exit 2 in the container (`GW_IN_CONTAINER=1`): Docker is the service manager.

### Back up

Back up the volume `mcp-agent-gateway-data` (the database, the hashed keys, and the team folders) and your `config/`, `secrets/`, `.env`, and the workspace folder; treat a copy like a password. The CLI logins are in `mcp-agent-gateway-home`: back it up only if you do not want to sign in again, and treat that copy like a password too. Stop the gateway first so the SQLite files are consistent:

```bash
(
  set -eu
  umask 077
  archive="$HOME/mcp-agent-gateway-data-$(date +%Y%m%d-%H%M%S).tgz"
  docker compose stop gateway
  rc=0
  docker compose run --rm --no-deps -T --entrypoint tar gateway \
    -czf - -C /data . > "$archive" || rc=$?
  docker compose start gateway
  [ "$rc" -eq 0 ] || { rm -f "$archive"; echo "backup failed" >&2; exit "$rc"; }
  echo "backup: $archive"
)
```

Your shell creates the private archive (mode `0600`) outside the clone, and the gateway starts again even when `tar` fails. To restore, set `archive` to the file, then run the block below. It checks the archive on the host, makes a fresh backup of the current data, and only then removes the data volume (keep `mcp-agent-gateway-home`: it holds the CLI logins) and extracts as the service user, so the files keep the service ids. Any failing step stops the block before the next one; if that leaves the gateway stopped, run `docker compose start gateway`. If the extraction itself fails after the volume was removed, the previous data is in the `before` archive.

```bash
archive="$HOME/mcp-agent-gateway-data-<timestamp>.tgz"    # the backup to restore
(
  set -eu
  umask 077
  tar tzf "$archive" > /dev/null
  docker compose stop gateway
  before="$HOME/mcp-agent-gateway-data-before-restore-$(date +%Y%m%d-%H%M%S).tgz"
  docker compose run --rm --no-deps -T --entrypoint tar gateway \
    -czf - -C /data . > "$before"
  docker compose down
  docker volume rm mcp-agent-gateway-data
  docker compose run --rm --no-deps -T --entrypoint tar gateway \
    --no-same-owner -xzf - -C /data < "$archive"
  docker compose up -d gateway
  echo "restored $archive; the earlier data is in $before"
)
```

Both blocks ran as written in bash and zsh on 2026-12-16 ([test-report.md](../test-report.md#unreleased-native-and-docker-installs-on-a-mac-2026-12-16)). The gateway also writes a daily database copy to `backups/` in the data volume (the newest 7).

### Uninstall

```bash
docker compose down            # keeps the volumes: logins, keys, data
docker compose down -v         # deletes the data and home volumes
docker image rm mcp-agent-gateway:local
```

Sign out from each vendor's account page when you delete the volumes for good, and revoke the keys you gave to clients.

### What the container isolates

- Files: a worker reaches the volumes and your mounts, not the rest of the VPS. A worker with `approvals = "auto"` still has full access inside the container, including the CLI logins in `/home/gw`, the gateway's database in `/data`, and your `config/`. This is not an isolation promise: the container limits what a worker reaches on the host, not what it reaches inside.
- The image has a `HEALTHCHECK` on `/healthz`; `docker compose ps` shows it. Logs rotate (the `local` driver, 100 MB per container in 5 compressed files).
- A `tasks/result` call (MCP tasks) blocks until the job ends and sends SSE pings, as the specification requires; behind a proxy with a short timeout, poll `tasks/get` instead. Tool calls such as `wait` return within 90 s.
- For the CLI sandboxes in the container, see [Approvals modes](../docs/configuration.md#approvals-modes).
- The container drops every Linux capability, sets `no-new-privileges`, runs as your uid and gid (workers too, so uid separation from the gateway is not available), and is not privileged. `compose.yaml` sets `mem_limit: 4g`; CPU and process limits are commented examples.
- It does not limit the network: a worker can reach any host the VPS can, and the vendors' tokens sit in the volume. Anyone with a gateway key can start workers. Read [SECURITY.md](../SECURITY.md#docker-install).
- A listener on `0.0.0.0` inside the container is kept off the network only by Docker publishing it on `127.0.0.1` of the host; other containers on the same Docker network can reach it directly. The `Host` and `Origin` checks and the API key apply as in the native install; [docs/configuration.md](../docs/configuration.md#top-level-keys) says what `listen_host` changes.

### Check the real logins (manual)

No automated test signs in to a real account. After step 3, from a client connected as above, call `runtimes` and expect each signed-in runtime with `contract_state: ok`, then run one short job per runtime, once with no `cwd` (it works in `/data/teams/<team label>`) and once with `cwd` `/work`. This is the `live` check of the Docker install; the automated checks are the cases `T0903-28` to `T0903-31` and the smoke run recorded in [test-report.md](../test-report.md).

## Release

The user creates each release; agents do not push tags.

1. Bump `version` in `app/pyproject.toml` and `__version__` in `app/src/mcp_gateway/__init__.py`, and give `CHANGELOG.md` a `## <version> - <date>` section; push to `main` and wait for the `test` workflow to pass. For 1.0.0 these are already in place.
2. Run "Checklist before publishing" of the library document `13-developer-tools-and-workflow/1305-technical-documentation/github-repository-documentation.md`.
3. Create the tag `v<version>` in one of two ways, from an account that may push tags:
   - Run `git tag -a v<version> -m "mcp-gateway <version>"`, then `git push origin v<version>`.
   - Or on the repository page, open Releases, choose "Draft a new release", type the new tag `v<version>` on `main`, and publish.
4. The `release` workflow checks the versions, runs the tests, builds the sdists and wheels, and attaches them to the release (creating it for a pushed tag). Expect 20 files on the release page: an sdist and a wheel each for `mcp-gateway` and the 9 packages under `app/packages/`.

- The workflow creates the release with `gh release create --generate-notes`. Generated notes list merged pull requests, so with direct pushes to `main` they hold little more than the full-changelog link; `CHANGELOG.md` is the record of changes. <https://docs.github.com/en/repositories/releasing-projects-on-github/automatically-generated-release-notes>
- The release files record the version. Install from a clone, as above, so `uv.lock` decides every version.

## Done when

- `mcp-gateway check` exits 0 and `/healthz` returns `{"status":"ok"}` on port 8766 (case `T0903-21`).
- `gw-admin setup` passed each signed-in runtime (case `T0903-19`), and `gw-admin runtimes check all` exits 0.
- Claude Code and Codex, each connected with `gw-admin connect`, list the enabled tools, start a job with a runtime tool, and collect it with `wait` (case `T0602-50`).
- Docker install: `docker compose ps` shows `gateway` as `healthy`, `port gateway 8766` prints `127.0.0.1:8766`, and the required logins and `gw-admin setup` passed as in [Docker install](#docker-install-linux-vps).
- With a front proxy that the host provides, the claude.ai connector lists the enabled tools (cases `T0401-17` and `T0401-32`).

## If it fails

The common install and service failures are below; [docs/troubleshooting.md](../docs/troubleshooting.md) lists every symptom, including client connection, runtime, and job errors.

- `uv sync` cannot find a `gw-*` package: the sync ran outside `app/` of the clone.
- `gw-admin setup` prints `fail <name> <reason>`: install or sign in to that CLI as the service user, then run `setup` again.
- `mcp-gateway check` exits 2: a configuration key is wrong; the message names it.
- `gw-admin service install` times out: read the log path it prints; a port in use means another program holds `port`.
- A runtime works in a terminal but not in the service: the service `PATH` lacks a folder the CLI needs.
- A key leaked: run `gw-admin key revoke <name>` and connect the client again.
- Docker: `gw-admin setup` or `runtimes` says `not logged in` after you signed in: the login ran as another user or without the image's environment. Run each login as `docker compose exec -it gateway <command>`, not `docker run`, and check `docker compose exec gateway claude auth status`, `docker compose exec gateway codex login status`, and `docker compose exec gateway agy login --status`.
- Docker: a runtime stays disabled after `setup` passed: restart the container (`docker compose restart gateway`); the gateway reads its settings only at start.
- Docker: a worker cannot write to a mounted project folder: check that the folder is writable and traversable for the `UID` and `GID` of `.env`.
- Docker: the build stops at a certificate error behind a TLS-inspecting proxy: put its `*.crt` files in a folder, set `GW_EXTRA_CA_DIR=<folder>` and `GW_BUILD_NETWORK=host`, and build again.
