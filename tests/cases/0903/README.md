# Contract tests for position 0903: package manager

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0903/README.md` from the library repository `phamviet86/viets-programming` at stack 0.5.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0903_package_manager.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0903` passes these cases before it `fits` this stack. The contract is [0903-package-manager.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0903-package-manager.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0903_package_manager.py`.

## Levels

- `real-local`: runs in Docker in this container: uv commands in a clean image, file checks on the rendered service definitions, and the gateway's own signal handling.
- `not-tested-for-real`: needs a real launchd on a Mac or a real systemd user manager with linger on a VPS.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-01 | `uv lock --check` in the project; presence of `uv.lock` and `.python-version` | Exit 0; both files present; `.python-version` holds `3.13` | real-local |
| T0903-02 | `uv sync --locked --no-dev --no-editable` in a clean container from the project files | Exit 0; `.venv/bin/mcp-gateway` and `.venv/bin/gw-admin` exist; `mcp-gateway --version` prints the project version; no `dev` group package is installed | real-local |
| T0903-03 | `mcp-gateway check` with the sample configuration and the fake runtimes | Exit 0; one passing line per check, in order: `config`, `database`, `notify_codex`, then one per runtime | real-local |
| T0903-04 | `mcp-gateway serve` with each invalid configuration: an unknown key; `bind`; `port = 80`; a relative root; root `/`; root equal to `$HOME`; an empty `allowed_roots`; `keepalive_s = 40`; a `[policy]` table; `network` in a `[runtimes.<name>]` table | Exit 2 each time, naming the key; the last two also say the key was removed in 0.3.0 and belongs in each runtime CLI's own configuration (decision 11) | real-local |
| T0903-05 | Render the launchd template for user `tester` and parse it with Python `plistlib` | Parses; `Label` is `local.mcp-gateway`; `ProgramArguments`, `WorkingDirectory`, `HOME`, `PATH`, and log paths are absolute; `RunAtLoad` and `KeepAlive` are true; `ExitTimeOut` above 30 | real-local |
| T0903-06 | Render the systemd template and run `systemd-analyze verify --user` on it when the image has it, else a static parse | No error; `ExecStart` and `WorkingDirectory` absolute; `Restart=on-failure`; `KillMode=control-group`; `TimeoutStopSec` above 30 | real-local |
| T0903-07 | Search the rendered service files and the sample configuration for `~`, relative paths, and key-shaped strings | None found | real-local |
| T0903-08 | Send SIGTERM to `mcp-gateway serve` with a job running `spawn-child 600` and `wait` | The process exits within 30 s with code 0; the job is `interrupted`; the runtime process and the grandchild are gone | real-local |
| T0903-09 | On a Mac: load the agent, `launchctl kickstart -k`, reboot with the user logged in, then reboot without a console login | The service runs after each step; `catalog` reports each CLI logged in after the first reboot; record the Keychain result of the second (gap G4) | not-tested-for-real |
| T0903-10 | On a VPS: `loginctl enable-linger`, enable the user unit, log out, reboot | The service runs after logout and after reboot; `systemctl --user stop` leaves no process of a running job | not-tested-for-real |

Decision 12 of 2026-12-14 ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)) added the per-runtime key `approvals`:

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-11 | `mcp-gateway check` and `gw-admin status --json` with `approvals = "cli"` for `fake` and no `approvals` key for `fake-bare` | `check` exits 0 and the runtime lines end with `approvals cli` and `approvals auto` (the default); `status` lists `approvals` `cli` and `auto` | real-local |
| T0903-12 | `mcp-gateway serve` with `approvals` set to `"yes"`, `"never"`, `true`, and `""` in `[runtimes.fake]` | Exit 2 each time; the message names `runtimes.fake.approvals` and says it must be `"cli"` or `"auto"` | real-local |

Decision 16 of 2026-12-14 ([ADR 0015](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0015-codex-completion-message.md)) added the top-level key `notify_codex`:

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-13 | `mcp-gateway check` with `[runtimes.codex]` pointing at an executable stand-in and no `notify_codex` key, then `notify_codex = false`, then no `[runtimes.codex]`; `mcp-gateway serve` with `notify_codex` set to `"yes"` and `1` | `ok notify_codex true (codex queue through <cli>)`; `ok notify_codex false`; `ok notify_codex true (no message is sent: ...)`; exit 2 naming `notify_codex` each time | real-local |
