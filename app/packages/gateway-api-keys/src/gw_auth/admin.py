"""`gw-admin key create | list | revoke` of contract 0401.

The gateway's `gw-admin` entry point registers these subcommands with `add_key_parser` and runs them with
`run_key_command`; this module never opens the database itself. `create_key` is the shared create step that
`key create` and the gateway's `gw-admin connect` use; 1.0.0 has no `register` subcommand.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from dataclasses import dataclass
from typing import Any, TextIO

from gw_auth.keys import NAME_PATTERN, NewKey, generate, valid_scopes
from gw_store import Store, iso

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NO_MATCH = 0, 1, 2, 3
TOOL_SETS = ("simple", "full")


def add_key_parser(subparsers: Any) -> None:
    key = subparsers.add_parser("key", help="create, list, and revoke client API keys")
    sub = key.add_subparsers(dest="key_command", required=True)
    create = sub.add_parser("create", help="create a key and print it once")
    create.add_argument("--name", required=True)
    create.add_argument("--scopes", default="read,run")
    create.add_argument("--principal", default="owner")
    add_tool_set_arguments(create)
    listing = sub.add_parser("list", help="list keys without secrets")
    listing.add_argument("--all", action="store_true", help="include revoked keys")
    listing.add_argument("--json", action="store_true")
    revoke = sub.add_parser("revoke", help="revoke a key by key id or name")
    revoke.add_argument("ref")


def add_tool_set_arguments(parser: argparse.ArgumentParser) -> None:
    """`--tools simple|full` (default `simple`) and `--no-peers`, shared by `key create` and `connect`."""
    parser.add_argument("--tools", choices=TOOL_SETS, default="simple",
                        help="tool set of the key: simple (default) or full")
    parser.add_argument("--no-peers", dest="peers", action="store_false",
                        help="give the workers of this key's jobs no gateway tools")


def _audit(store: Store, action: str, outcome: str, target: str | None, detail: dict[str, Any]) -> None:
    store.audit(correlation_id=secrets.token_hex(8), actor="operator", action=action, outcome=outcome,
                target=target, detail=detail)


@dataclass(frozen=True)
class Created:
    """Outcome of `create_key`: the new key, or an exit code and a message for stderr."""

    code: int
    key: NewKey | None = None
    scopes: tuple[str, ...] = ()
    message: str = ""


def create_key(store: Store, name: str, principal: str, scopes_text: str, *, tool_set: str = "simple",
               peers: bool = True, action: str = "admin:key-create", detail: dict[str, Any] | None = None,
               registration: str | None = None) -> Created:
    """Validate, create, and audit one client key; the caller decides where the secret goes.

    `tool_set` is `simple` (default) or `full`; `peers` False is `--no-peers`. `registration`
    (`<client>:<server-name>`) records the `gw-admin connect` entry the key is for.
    """
    if tool_set not in TOOL_SETS:
        return Created(EXIT_USAGE, message="error: --tools must be simple or full")
    if not NAME_PATTERN.match(name):
        return Created(EXIT_USAGE, message=f"error: --name must match {NAME_PATTERN.pattern}")
    if not NAME_PATTERN.match(principal):
        return Created(EXIT_USAGE, message=f"error: --principal must match {NAME_PATTERN.pattern}")
    scopes = valid_scopes(scopes_text)
    if scopes is None:
        return Created(EXIT_USAGE, message="error: --scopes must be a non-empty subset of read, run, admin")
    key = generate()
    if not store.create_api_key(key_id=key.key_id, name=name, principal=principal, scopes=" ".join(scopes),
                                sha256=key.sha256, registration=registration, tool_set=tool_set, peers=peers):
        _audit(store, action, "conflict", name, {"name": name, **(detail or {})})
        return Created(EXIT_ERROR, message=f"error: an active key is already named {name}")
    _audit(store, action, "ok", f"gwk_{key.key_id}",
           {"name": name, "principal": principal, "scopes": list(scopes), "tool_set": tool_set, "peers": peers,
            **(detail or {})})
    return Created(EXIT_OK, key, tuple(scopes))


def run_key_command(args: argparse.Namespace, store: Store, out: TextIO = sys.stdout,
                    err: TextIO = sys.stderr) -> int:
    if args.key_command == "create":
        created = create_key(store, args.name, args.principal, args.scopes, tool_set=args.tools, peers=args.peers)
        if created.key is None:
            print(created.message, file=err)
            return created.code
        print(created.key.full, file=out)
        print("Store this key now: it is shown only once.", file=err)
        return EXIT_OK
    if args.key_command == "list":
        rows = store.list_api_keys(include_revoked=args.all)
        items = [{"key_id": f"gwk_{r['key_id']}", "number": r["number"], "name": r["name"],
                  "principal": r["principal"], "scopes": r["scopes"].split(), "tool_set": r["tool_set"],
                  "peers": bool(r["peers"]), "registration": r["registration"], "created_at": iso(r["created_at"]),
                  "last_used_at": iso(r["last_used_at"]), "revoked_at": iso(r["revoked_at"])} for r in rows]
        _audit(store, "admin:key-list", "ok", None, {"all": bool(args.all)})
        if args.json:
            print(json.dumps(items, indent=2), file=out)
        else:
            header = ("KEY_ID", "NUMBER", "NAME", "PRINCIPAL", "SCOPES", "TOOL_SET", "PEERS", "REGISTRATION",
                      "CREATED_AT", "LAST_USED_AT", "REVOKED_AT")
            lines = [header] + [(i["key_id"], str(i["number"]), i["name"], i["principal"], ",".join(i["scopes"]),
                                 i["tool_set"], "yes" if i["peers"] else "no", i["registration"] or "-",
                                 i["created_at"] or "-", i["last_used_at"] or "-", i["revoked_at"] or "-")
                                for i in items]
            widths = [max(len(str(line[c])) for line in lines) for c in range(len(header))]
            for line in lines:
                print("  ".join(str(v).ljust(w) for v, w in zip(line, widths, strict=True)).rstrip(), file=out)
        return EXIT_OK
    if args.key_command == "revoke":
        row = store.find_active_key(args.ref)
        if row is None:
            print(f"error: no active key matches {args.ref}", file=err)
            _audit(store, "admin:key-revoke", "not_found", args.ref, {})
            return EXIT_NO_MATCH
        store.revoke_api_key(row["key_id"])
        _audit(store, "admin:key-revoke", "ok", f"gwk_{row['key_id']}", {"name": row["name"]})
        print(f"revoked gwk_{row['key_id']} ({row['name']})", file=out)
        return EXIT_OK
    return EXIT_USAGE
