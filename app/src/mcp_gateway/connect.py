"""`gw-admin connect claude-code|codex|claude-ai` (contract 0401 version 4, ADR 0018): create a client key and
connect the client. `gw-admin register` is gone in 1.0.0 (ADR 0023): it exits 2 and names `connect`.

`connect claude-code` and `connect codex` give the key the tool set of `--tools` (default `simple`) and the
peers flag of `--no-peers`; the key name defaults to the client name. `connect claude-ai` creates the key and
prints the connector form values for claude.ai's "Static headers" authentication, the one case where the key
appears on standard output, so it runs only on a terminal and needs `--url https://...`.

Defaults follow the MCP service layout v3: server name `mcp-agent-gateway`, Codex key variable
`MCP_AGENT_GATEWAY_API_KEY`, env file `<config folder>/<server-name>-codex.env` (mode 0600: the layout's exception
for a key the app writes for a client on the same host). The command acts only on `<server-name>`.

The command creates a key with `gw_auth.admin.create_key` (scopes `read,run` unless `--scopes` says
otherwise), then runs the client's own documented add command. The key never appears on stdout, stderr, a
log, or a command line:

- Claude Code: `claude mcp add-json --scope user <server-name> -` with the server JSON, which holds the
  `Authorization: Bearer <key>` header, on stdin. `-` reads the JSON from stdin since Claude Code v2.1.327
  (https://code.claude.com/docs/en/mcp, "Add MCP servers from JSON configuration"). Claude Code stores the
  header in its user configuration file (`~/.claude.json`) as given.
- Codex: the key goes to a `0600` env file in the gateway configuration folder, as
  `export MCP_AGENT_GATEWAY_API_KEY='<key>'`, and `codex mcp add <server-name> --url <url>
  --bearer-token-env-var MCP_AGENT_GATEWAY_API_KEY` records only the variable name
  (https://learn.chatgpt.com/docs/cli/reference, "codex mcp"; https://learn.chatgpt.com/docs/extend/mcp,
  `bearer_token_env_var`). The user sources the env file from the shell profile once.

When the client command fails, the key is revoked and the env file restored, so a failed run leaves nothing
behind. `--dry-run` prints the steps with the key redacted and creates nothing.

Re-connection: each key records its entry `<client>:<server-name>` in `api_keys.registration`. After the
client accepts a new key, every other active key recorded for the same entry is revoked. Codex's
`codex mcp add` replaced an existing entry of the same name in a live run on 2026-12-14 (no official page
states it). Claude Code refuses an existing name ("running `claude mcp add` again with the same server name at
the same scope fails", https://code.claude.com/docs/en/mcp), so before creating a key the command runs
`claude mcp get <server-name>`; exit status 0 means the entry exists (unverified: the page does not state the
exit status), and the command stops unless `--replace` is given, which runs
`claude mcp remove --scope user <server-name>` before `add-json`.

Claude Code session: `claude mcp add-json <name> -` refuses stdin inside a Claude Code session ("Run the
command outside a Claude Code session", https://code.claude.com/docs/en/mcp). Claude Code sets `CLAUDECODE=1`
in the subprocesses it spawns (https://code.claude.com/docs/en/env-vars), so `connect claude-code` with
`CLAUDECODE=1` exits 2 before it creates a key; `--dry-run` still works there.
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

from gw_auth.admin import add_tool_set_arguments, create_key
from gw_store import Store

from mcp_gateway.settings import Settings, public_url_ok

CONNECT_CLIENTS = {"claude-code": "claude", "codex": "codex", "claude-ai": "claude-ai"}
DEFAULT_SERVER_NAME = "mcp-agent-gateway"
DEFAULT_ENV_VAR = "MCP_AGENT_GATEWAY_API_KEY"
SERVER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ENV_VAR = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
REDACTED = "gwk_<redacted>"
CLIENT_TIMEOUT_S = 60
CLAUDE_SESSION_VAR = "CLAUDECODE"
EXIT_OK, EXIT_ERROR, EXIT_USAGE = 0, 1, 2


def _client_options(reg: argparse.ArgumentParser) -> None:
    reg.add_argument("--name", help="key name (default: the client name)")
    reg.add_argument("--principal", default="owner")
    reg.add_argument("--scopes", default="read,run")
    reg.add_argument("--url", help="MCP endpoint (default: http://127.0.0.1:<port>/mcp from the configuration)")
    reg.add_argument("--server-name", default=DEFAULT_SERVER_NAME, help="MCP server name in the client")
    reg.add_argument("--cli", help="client CLI path (default: [runtimes.<client>].cli, then PATH)")
    reg.add_argument("--env-var", default=DEFAULT_ENV_VAR, help="Codex only: variable that holds the key")
    reg.add_argument("--replace", action="store_true",
                     help="Claude Code: remove an existing <server-name> entry first (Codex replaces it anyway)")
    reg.add_argument("--dry-run", action="store_true", help="print the steps with the key redacted; change nothing")
    add_tool_set_arguments(reg)


def add_connect_parser(subparsers: Any) -> None:
    con = subparsers.add_parser("connect", help="create a client key and connect Claude Code, Codex, or claude.ai")
    con.add_argument("client", choices=list(CONNECT_CLIENTS))
    _client_options(con)


def add_removed_register_parser(subparsers: Any) -> None:
    """`register` is gone in 1.0.0; the parser takes any arguments so the command can name its replacement."""
    reg = subparsers.add_parser("register", help="removed in 1.0.0: use gw-admin connect claude-code|codex")
    reg.add_argument("rest", nargs=argparse.REMAINDER)


def removed_register(args: argparse.Namespace, err: TextIO) -> int:
    """Exit 2 with one line naming the `connect` command; create no key and run nothing (T0401-30)."""
    first = next((a for a in args.rest if not a.startswith("-")), "")
    target = {"claude": "claude-code", "claude-code": "claude-code", "codex": "codex"}.get(first)
    names = f"`gw-admin connect {target}`" if target else "`gw-admin connect claude-code` or `connect codex`"
    print(f"error: gw-admin register was removed in 1.0.0; use {names}", file=err)
    return EXIT_USAGE


def connect(args: argparse.Namespace, settings: Settings, store: Store, out: TextIO, err: TextIO) -> int:
    """`gw-admin connect claude-code|codex|claude-ai`; the key name defaults to that client name."""
    client = CONNECT_CLIENTS[args.client]
    if client == "claude-ai":
        return connect_claude_ai(args, settings, store, out, err)
    return connect_client(args, client, settings, store, out, err)


def connect_claude_ai(args: argparse.Namespace, settings: Settings, store: Store, out: TextIO, err: TextIO,
                      isatty: Any = None) -> int:
    """Create a key and print the claude.ai connector form values (contract 0401, gw-admin connect).

    claude.ai connects from Anthropic's cloud, so the URL must be public `https://`; it cannot edit a connector's
    authentication later, so a new key means removing and adding the connector again.
    """
    if not SERVER_NAME.match(args.server_name):
        print("error: --server-name must be 1 to 64 letters, digits, '_' or '-'", file=err)
        return EXIT_USAGE
    # 1.0.0 listens on 127.0.0.1 only (ADR 0023): publishing the gateway is the host's job, and the user passes
    # the public URL.
    url = args.url
    if not url:
        print("error: no URL: pass --url https://<host>/mcp, the public https address at which your host "
              "publishes the gateway; no key was created", file=err)
        return EXIT_USAGE
    if not public_url_ok(url):
        print(f"error: {url} must be an https:// URL whose host is not 127.0.0.1 or localhost, because claude.ai "
              "reaches the server from Anthropic's cloud; no key was created", file=err)
        return EXIT_USAGE
    name = args.name or "claude-ai"
    registration = registration_of("claude-ai", args.server_name)
    previous = store.registered_keys(registration)
    if args.dry_run:
        _print_form(url, REDACTED, args.server_name, out)
        print(f"dry run: no key was created; a real run creates key {name} (tools {args.tools}, peers "
              f"{'on' if args.peers else 'off'})", file=out)
        for row in previous:
            print(f"a real run revokes the earlier key gwk_{row['key_id']} recorded for {registration}", file=out)
        return EXIT_OK
    tty = isatty if isatty is not None else getattr(out, "isatty", lambda: False)
    if not tty():
        print("error: standard output is not a terminal; run `gw-admin connect claude-ai` in a terminal, because "
              "it prints the key once for you to paste into claude.ai; no key was created", file=err)
        return EXIT_USAGE
    detail = {"client": "claude-ai", "server_name": args.server_name, "url": url}
    created = create_key(store, name, args.principal, args.scopes, tool_set=args.tools, peers=args.peers,
                         action="admin:connect", detail=detail, registration=registration)
    if created.key is None:
        print(created.message + (" (pass --name)" if created.code == EXIT_ERROR else ""), file=err)
        return created.code
    _print_form(url, created.key.full, args.server_name, out)
    print(f"created key gwk_{created.key.key_id} (name {name})", file=out)
    _revoke_previous(store, previous, created.key.key_id, registration, out)
    return EXIT_OK


def _print_form(url: str, key: str, server_name: str, out: TextIO) -> None:
    print("Add a custom connector in claude.ai (Settings, Connectors) with these values:", file=out)
    print(f"  Name: {server_name}", file=out)
    print(f"  URL: {url}", file=out)
    print("  Authentication: Static headers", file=out)
    print("  Header name: Authorization", file=out)
    print(f"  Header value: Bearer {key}", file=out)
    print("claude.ai cannot edit a connector's authentication: to change the key, run `gw-admin connect claude-ai` "
          "again, remove the connector, and add it again with the new value.", file=out)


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


def claude_get_argv(cli: str, server_name: str) -> list[str]:
    return [cli, "mcp", "get", server_name]


def claude_remove_argv(cli: str, server_name: str) -> list[str]:
    return [cli, "mcp", "remove", "--scope", "user", server_name]


def registration_of(client: str, server_name: str) -> str:
    return f"{client}:{server_name}"


def in_claude_session(environ: Any = None) -> bool:
    """True inside a Claude Code session: Claude Code sets CLAUDECODE=1 in the subprocesses it spawns."""
    return (environ if environ is not None else os.environ).get(CLAUDE_SESSION_VAR) == "1"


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
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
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


def _run(argv: list[str], stdin_text: str | None = None) -> tuple[int, str]:
    """Run a client command with the 60 s limit; return its exit code and combined output (-1 if it never ran)."""
    try:
        if stdin_text is None:
            proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=CLIENT_TIMEOUT_S, check=False)
        else:
            proc = subprocess.run(argv, input=stdin_text, capture_output=True, text=True,
                                  timeout=CLIENT_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _dry_run(args: argparse.Namespace, client: str, name: str, url: str, cli: str | None, env_path: Path,
             previous: list[dict[str, Any]], out: TextIO, err: TextIO) -> int:
    shown = cli or client
    earlier = ", ".join(f"gwk_{r['key_id']}" for r in previous)
    steps: list[str] = []
    if client == "claude":
        check = shlex.join(claude_get_argv(shown, args.server_name))
        steps.append(f"check: {check}; an existing entry is removed before the add" if args.replace else
                     f"check: {check}; an existing entry stops the command (pass --replace to remove it first)")
    steps.append(f"create key: name {name}, principal {args.principal}, scopes {args.scopes}, tools {args.tools}, "
                 f"peers {'on' if args.peers else 'off'}")
    if client == "claude":
        if args.replace:
            steps.append(f"when the entry exists, run: {shlex.join(claude_remove_argv(shown, args.server_name))}")
        steps.append(f"run: {shlex.join(claude_argv(shown, args.server_name))}\n"
                     f"   stdin: {claude_json(url, REDACTED)}")
    else:
        steps.append(f"write {env_path} (mode 600): {env_line(args.env_var, REDACTED).strip()}")
        steps.append(f"run: {shlex.join(codex_argv(shown, args.server_name, url, args.env_var))}")
    if earlier:
        steps.append(f"revoke the earlier key {earlier} recorded for "
                     f"{registration_of(client, args.server_name)} once {client} accepts the new key")
    if client == "codex":
        steps.append(f"add to your shell profile: {profile_line(env_path)}")
    print("dry run: no key is created and no command is run", file=out)
    for number, step in enumerate(steps, 1):
        print(f"{number}. {step}", file=out)
    if client == "claude" and in_claude_session():
        print(f"note: {CLAUDE_SESSION_VAR}=1, so this is a Claude Code session; run the command without --dry-run "
              "in your own terminal", file=out)
    if cli is None:
        print(f"warning: {client} CLI not found; pass --cli", file=err)
    return EXIT_OK


def connect_client(args: argparse.Namespace, client: str, settings: Settings, store: Store, out: TextIO,
                   err: TextIO, action: str = "admin:connect") -> int:
    """`connect claude-code` (`client` "claude") or `connect codex` (`client` "codex")."""
    problem = _usage(args)
    if problem:
        print(problem, file=err)
        return EXIT_USAGE
    name = args.name or args.client
    url = args.url or settings.mcp_url
    cli = client_cli(client, settings, args.cli)
    env_path = env_file_path(settings, args.server_name)
    registration = registration_of(client, args.server_name)
    previous = store.registered_keys(registration)
    detail = {"client": client, "server_name": args.server_name, "url": url}
    if args.dry_run:
        return _dry_run(args, client, name, url, cli, env_path, previous, out, err)
    if client == "claude" and in_claude_session():
        store.audit(correlation_id=f"connect-{os.getpid()}", actor="operator", action=action,
                    outcome="refused", target=registration, detail={**detail, "reason": "claude_code_session"})
        print(f"error: this shell runs inside a Claude Code session ({CLAUDE_SESSION_VAR}=1), where "
              "`claude mcp add-json` refuses to read the server JSON from stdin; no key was created. Run "
              "`gw-admin connect claude-code` in your own terminal. If this is an IDE terminal that sets "
              f"{CLAUDE_SESSION_VAR}, run `env -u {CLAUDE_SESSION_VAR} gw-admin connect claude-code`.", file=err)
        return EXIT_USAGE
    if cli is None:
        print(f"error: {client} CLI not found; install it or pass --cli <path>", file=err)
        return EXIT_ERROR
    exists = False
    if client == "claude":
        code, output = _run(claude_get_argv(cli, args.server_name))
        exists = code == 0
        if code == -1:
            print(f"error: could not run `claude mcp get {args.server_name}`: {redact(output, None)}; "
                  "no key was created", file=err)
            return EXIT_ERROR
        if exists and not args.replace:
            store.audit(correlation_id=f"connect-{os.getpid()}", actor="operator", action=action,
                        outcome="exists", target=registration, detail=detail)
            print(f"error: Claude Code already has an MCP server named {args.server_name}; no key was created. "
                  f"Run `claude mcp remove --scope user {args.server_name}`, pass --server-name, or pass "
                  "--replace to remove it and add the gateway with a new key", file=err)
            return EXIT_ERROR
    created = create_key(store, name, args.principal, args.scopes, tool_set=args.tools, peers=args.peers,
                         action=action, detail=detail, registration=registration)
    if created.key is None:
        hint = ""
        if created.code == EXIT_ERROR:
            holder = store.find_active_key(name)
            if holder is not None and holder.get("registration") == registration:
                hint = (f" (gwk_{holder['key_id']} is the key of the current {client} entry {args.server_name}; "
                        f"pass --name <another name> to replace the entry, and gw-admin revokes "
                        f"gwk_{holder['key_id']} once {client} accepts the new key)")
            else:
                hint = f" (revoke it with gw-admin key revoke {name}, or pass --name)"
        print(created.message + hint, file=err)
        return created.code
    key = created.key
    old_env = env_path.read_text() if client == "codex" and env_path.is_file() else None
    wrote_env = removed_entry = False
    output = ""
    if client == "claude":
        code = 0
        if exists:
            code, output = _run(claude_remove_argv(cli, args.server_name))
            removed_entry = code == 0
        if code == 0:
            code, output = _run(claude_argv(cli, args.server_name), claude_json(url, key.full))
    else:
        try:
            write_env_file(env_path, env_line(args.env_var, key.full))
            wrote_env = True
            code, output = _run(codex_argv(cli, args.server_name, url, args.env_var))
        except OSError as exc:
            code, output = -1, str(exc)
    if code != 0:
        store.revoke_api_key(key.key_id)
        if wrote_env:
            if old_env is None:
                env_path.unlink(missing_ok=True)
            else:
                write_env_file(env_path, old_env)
        store.audit(correlation_id=f"connect-{key.key_id}", actor="operator", action=action,
                    outcome="client_failed", target=f"gwk_{key.key_id}", detail={**detail, "exit_code": code})
        print(f"error: {client} exited with status {code}; the new key gwk_{key.key_id} is revoked", file=err)
        if output.strip():
            print(redact(output.strip(), key.full), file=err)
        if removed_entry:
            print(f"the earlier {args.server_name} entry was removed from Claude Code", file=err)
            _revoke_previous(store, previous, key.key_id, registration, err)
        elif client == "claude":
            print(f"hint: if {args.server_name} is already registered, run "
                  f"`claude mcp remove --scope user {args.server_name}` or pass --server-name", file=err)
        return EXIT_ERROR
    if output.strip():
        print(redact(output.strip(), key.full), file=err)
    if client == "claude":
        replaced = " (replaced the earlier entry)" if removed_entry else ""
        print(f"connected {args.server_name} ({url}) in Claude Code, user scope{replaced}, with key "
              f"gwk_{key.key_id} (name {name}); Claude Code keeps the key in its user configuration", file=out)
    else:
        print(f"connected {args.server_name} ({url}) in Codex with key gwk_{key.key_id} (name {name}); "
              f"the key is in {env_path} (mode 600)", file=out)
    _revoke_previous(store, previous, key.key_id, registration, out)
    if client == "codex":
        print("Add this line to your shell profile (such as ~/.bashrc or ~/.zshrc), then start Codex from a new "
              f"shell:\n{profile_line(env_path)}", file=out)
    return EXIT_OK


def _revoke_previous(store: Store, previous: list[dict[str, Any]], new_key_id: str, registration: str,
                     out: TextIO) -> None:
    """Revoke the keys recorded for the same entry before this run; the client no longer holds them."""
    for row in previous:
        if row["key_id"] == new_key_id:
            continue
        store.revoke_api_key(row["key_id"])
        store.audit(correlation_id=f"connect-{new_key_id}", actor="operator", action="admin:key-revoke",
                    outcome="ok", target=f"gwk_{row['key_id']}",
                    detail={"name": row["name"], "registration": registration, "replaced_by": f"gwk_{new_key_id}"})
        print(f"revoked the earlier key gwk_{row['key_id']} (name {row['name']}) recorded for {registration}",
              file=out)
