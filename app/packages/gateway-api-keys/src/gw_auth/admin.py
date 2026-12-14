"""`gw-admin key create | list | revoke` of contract 0401.

The gateway's `gw-admin` entry point registers these subcommands with `add_key_parser` and runs them with
`run_key_command`; this module never opens the database itself.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from typing import Any, TextIO

from gw_auth.keys import NAME_PATTERN, generate, valid_scopes
from gw_store import Store, iso

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NO_MATCH = 0, 1, 2, 3


def add_key_parser(subparsers: Any) -> None:
    key = subparsers.add_parser("key", help="create, list, and revoke client API keys")
    sub = key.add_subparsers(dest="key_command", required=True)
    create = sub.add_parser("create", help="create a key and print it once")
    create.add_argument("--name", required=True)
    create.add_argument("--scopes", default="read,run")
    create.add_argument("--principal", default="owner")
    listing = sub.add_parser("list", help="list keys without secrets")
    listing.add_argument("--all", action="store_true", help="include revoked keys")
    listing.add_argument("--json", action="store_true")
    revoke = sub.add_parser("revoke", help="revoke a key by key id or name")
    revoke.add_argument("ref")


def _audit(store: Store, action: str, outcome: str, target: str | None, detail: dict[str, Any]) -> None:
    store.audit(correlation_id=secrets.token_hex(8), actor="operator", action=action, outcome=outcome,
                target=target, detail=detail)


def run_key_command(args: argparse.Namespace, store: Store, out: TextIO = sys.stdout,
                    err: TextIO = sys.stderr) -> int:
    if args.key_command == "create":
        if not NAME_PATTERN.match(args.name):
            print(f"error: --name must match {NAME_PATTERN.pattern}", file=err)
            return EXIT_USAGE
        if not NAME_PATTERN.match(args.principal):
            print(f"error: --principal must match {NAME_PATTERN.pattern}", file=err)
            return EXIT_USAGE
        scopes = valid_scopes(args.scopes)
        if scopes is None:
            print("error: --scopes must be a non-empty subset of read, run, admin", file=err)
            return EXIT_USAGE
        key = generate()
        created = store.create_api_key(key_id=key.key_id, name=args.name, principal=args.principal,
                                       scopes=" ".join(scopes), sha256=key.sha256)
        if not created:
            print(f"error: an active key is already named {args.name}", file=err)
            _audit(store, "admin:key-create", "conflict", args.name, {"name": args.name})
            return EXIT_ERROR
        _audit(store, "admin:key-create", "ok", f"gwk_{key.key_id}",
               {"name": args.name, "principal": args.principal, "scopes": scopes})
        print(key.full, file=out)
        print("Store this key now: it is shown only once.", file=err)
        return EXIT_OK
    if args.key_command == "list":
        rows = store.list_api_keys(include_revoked=args.all)
        items = [{"key_id": f"gwk_{r['key_id']}", "name": r["name"], "principal": r["principal"],
                  "scopes": r["scopes"].split(), "created_at": iso(r["created_at"]),
                  "last_used_at": iso(r["last_used_at"]), "revoked_at": iso(r["revoked_at"])} for r in rows]
        _audit(store, "admin:key-list", "ok", None, {"all": bool(args.all)})
        if args.json:
            print(json.dumps(items, indent=2), file=out)
        else:
            header = ("KEY_ID", "NAME", "PRINCIPAL", "SCOPES", "CREATED_AT", "LAST_USED_AT", "REVOKED_AT")
            lines = [header] + [(i["key_id"], i["name"], i["principal"], ",".join(i["scopes"]), i["created_at"] or "-",
                                 i["last_used_at"] or "-", i["revoked_at"] or "-") for i in items]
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
