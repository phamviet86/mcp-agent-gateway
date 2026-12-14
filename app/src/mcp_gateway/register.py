"""`gw-admin register claude|codex`: create a client key and add the gateway to the client (stack decision 17).

The command creates a key with `gw_auth.admin.create_key` (scopes `read,run` unless `--scopes` says
otherwise), then runs the client's own documented add command. The key never appears on stdout, stderr, a
log, or a command line:

- Claude Code: `claude mcp add-json --scope user <server-name> -` with the server JSON, which holds the
  `Authorization: Bearer <key>` header, on stdin. `-` reads the JSON from stdin since Claude Code v2.1.327
  (https://code.claude.com/docs/en/mcp, "Add MCP servers from JSON configuration"). Claude Code stores the
  header in its user configuration file (`~/.claude.json`) as given.
- Codex: the key goes to a `0600` env file in the gateway configuration folder, as
  `export MCP_GATEWAY_API_KEY='<key>'`, and `codex mcp add <server-name> --url <url>
  --bearer-token-env-var MCP_GATEWAY_API_KEY` records only the variable name
  (https://learn.chatgpt.com/docs/cli/reference, "codex mcp"; https://learn.chatgpt.com/docs/extend/mcp,
  `bearer_token_env_var`). The user sources the env file from the shell profile once.

When the client command fails, the key is revoked and the env file removed, so a failed run leaves nothing
behind. `--dry-run` prints the steps with the key redacted and creates nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, TextIO

from gw_auth.admin import create_key
from gw_store import Store

from mcp_gateway.settings import Settings

CLIENTS = ("claude", "codex")
DEFAULT_SERVER_NAME = "gateway"
DEFAULT_ENV_VAR = "MCP_GATEWAY_API_KEY"
SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ENV_VAR = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
REDACTED = "gwk_<redacted>"
CLIENT_TIMEOUT_S = 60
EXIT_OK, EXIT_ERROR, EXIT_USAGE = 0, 1, 2


def add_register_parser(subparsers: Any) -> None:
    reg = subparsers.add_parser("register", help="create a client key and add the gateway to Claude Code or Codex")
    reg.add_argument("client", choices=CLIENTS)
    reg.add_argument("--name", help="key name (default: the client name)")
    reg.add_argument("--principal", default="owner")
    reg.add_argument("--scopes", default="read,run")
    reg.add_argument("--url", help="MCP endpoint (default: http://127.0.0.1:<port>/mcp from the configuration)")
    reg.add_argument("--server-name", default=DEFAULT_SERVER_NAME, help="MCP server name in the client")
    reg.add_argument("--cli", help="client CLI path (default: [runtimes.<client>].cli, then PATH)")
    reg.add_argument("--env-var", default=DEFAULT_ENV_VAR, help="Codex only: variable that holds the key")
    reg.add_argument("--dry-run", action="store_true", help="print the steps with the key redacted; change nothing")


def client_cli(client: str, settings: Settings, given: str | None) -> str | None:
    if given:
        return given if os.path.isfile(given) and os.access(given, os.X_OK) else None
    conf = settings.runtimes.get(client)
    if conf is not None and os.path.isabs(conf.cli) and os.path.isfile(conf.cli) and os.access(conf.cli, os.X_OK):
        return conf.cli
    return shutil.which(client)


def claude_json(url: str, key: str) -> str:
    return json.dumps({"type": "http", "url": url, "headers": {"Authorization": f"Bearer {key}"}})


def claude_argv(cli: str, server_name: str) -> list[str]:
    return [cli, "mcp", "add-json", "--scope", "user", server_name, "-"]


def codex_argv(cli: str, server_name: str, url: str, env_var: str) -> list[str]:
    return [cli, "mcp", "add", server_name, "--url", url, "--bearer-token-env-var", env_var]


def env_file_path(settings: Settings, server_name: str) -> Path:
    return settings.config_dir / f"{server_name}-codex.env"


def env_line(env_var: str, key: str) -> str:
    return f"export {env_var}={shlex.quote(key)}\n"


def profile_line(path: Path) -> str:
    quoted = shlex.quote(str(path))
    return f"[ -f {quoted} ] && . {quoted}"


def write_env_file(path: Path, content: str) -> None:
    """Create or replace the env file with mode 0600 before any byte of the key is written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, content.encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def redact(text: str, key: str | None) -> str:
    if key:
        text = text.replace(key, REDACTED)
        text = text.replace(key.split("_", 2)[-1], "<redacted>")
    return re.sub(r"gwk_[a-z0-9]{8}_[A-Za-z0-9_-]{20,}", REDACTED, text)


def _usage(args: argparse.Namespace) -> str | None:
    if not SERVER_NAME.match(args.server_name):
        return "error: --server-name must be 1 to 64 letters, digits, '_' or '-'"
    if not ENV_VAR.match(args.env_var) or args.env_var.startswith("GW_"):
        return ("error: --env-var must be an upper-case shell variable name that does not start with GW_ "
                "(the gateway strips GW_ variables from worker environments)")
    if args.url is not None and not re.match(r"^https?://[^\s]+$", args.url):
        return "error: --url must be an http:// or https:// URL"
    return None


def register(args: argparse.Namespace, settings: Settings, store: Store, out: TextIO, err: TextIO) -> int:
    problem = _usage(args)
    if problem:
        print(problem, file=err)
        return EXIT_USAGE
    client = args.client
    name = args.name or client
    url = args.url or settings.mcp_url
    cli = client_cli(client, settings, args.cli)
    env_path = env_file_path(settings, args.server_name)
    if args.dry_run:
        shown = cli or client
        print("dry run: no key is created and no command is run", file=out)
        print(f"1. create key: name {name}, principal {args.principal}, scopes {args.scopes}", file=out)
        if client == "claude":
            print(f"2. run: {shlex.join(claude_argv(shown, args.server_name))}", file=out)
            print(f"   stdin: {claude_json(url, REDACTED)}", file=out)
        else:
            print(f"2. write {env_path} (mode 600): {env_line(args.env_var, REDACTED).strip()}", file=out)
            print(f"3. run: {shlex.join(codex_argv(shown, args.server_name, url, args.env_var))}", file=out)
            print(f"4. add to your shell profile: {profile_line(env_path)}", file=out)
        if cli is None:
            print(f"warning: {client} CLI not found; pass --cli", file=err)
        return EXIT_OK
    if cli is None:
        print(f"error: {client} CLI not found; install it or pass --cli <path>", file=err)
        return EXIT_ERROR
    detail = {"client": client, "server_name": args.server_name, "url": url}
    created = create_key(store, name, args.principal, args.scopes, action="admin:register", detail=detail)
    if created.key is None:
        hint = f" (revoke it with gw-admin key revoke {name}, or pass --name)" if created.code == EXIT_ERROR else ""
        print(created.message + hint, file=err)
        return created.code
    key = created.key
    wrote_env = False
    try:
        if client == "claude":
            argv = claude_argv(cli, args.server_name)
            proc = subprocess.run(argv, input=claude_json(url, key.full), capture_output=True, text=True,
                                  timeout=CLIENT_TIMEOUT_S, check=False)
        else:
            write_env_file(env_path, env_line(args.env_var, key.full))
            wrote_env = True
            argv = codex_argv(cli, args.server_name, url, args.env_var)
            proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=CLIENT_TIMEOUT_S, check=False)
        code, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        code, output = -1, str(exc)
    if code != 0:
        store.revoke_api_key(key.key_id)
        if wrote_env:
            env_path.unlink(missing_ok=True)
        store.audit(correlation_id=f"register-{key.key_id}", actor="operator", action="admin:register",
                    outcome="client_failed", target=f"gwk_{key.key_id}", detail={**detail, "exit_code": code})
        print(f"error: {client} exited with status {code}; the new key gwk_{key.key_id} is revoked", file=err)
        if output.strip():
            print(redact(output.strip(), key.full), file=err)
        if client == "claude":
            print(f"hint: if {args.server_name} is already registered, run "
                  f"`claude mcp remove --scope user {args.server_name}` or pass --server-name", file=err)
        return EXIT_ERROR
    if output.strip():
        print(redact(output.strip(), key.full), file=err)
    if client == "claude":
        print(f"registered {args.server_name} ({url}) in Claude Code, user scope, with key gwk_{key.key_id} "
              f"(name {name}); Claude Code keeps the key in its user configuration", file=out)
        return EXIT_OK
    print(f"registered {args.server_name} ({url}) in Codex with key gwk_{key.key_id} (name {name}); "
          f"the key is in {env_path} (mode 600)", file=out)
    print("Add this line to your shell profile (such as ~/.bashrc or ~/.zshrc), then start Codex from a new "
          f"shell:\n{profile_line(env_path)}", file=out)
    return EXIT_OK
