"""`gw-admin`: the operator CLI on the gateway host (contract 0401 key commands, kill-switch flow).

`gw-admin connect claude-code|codex|claude-ai` creates a client key and connects the client (contract 0401
version 4); see `mcp_gateway.connect`. `gw-admin register` was removed in 1.0.0 and exits 2.
`gw-admin setup` and `gw-admin service install|uninstall` (contract 0903 version 6) live in `mcp_gateway.setup`
and `mcp_gateway.service`; `gw-admin runtimes check|update` (contract 0903 version 7) in `mcp_gateway.runtimes`.

It opens the gateway's SQLite file directly; the running job core picks up `control.paused` and
`principals.disabled` by polling. Every command writes an audit row with `actor: operator`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
import time
from typing import Any, TextIO

from gw_auth.admin import add_key_parser, run_key_command
from gw_jobs.workspaces import LABEL_DIR
from gw_jobs.workspaces import clean as clean_workspaces
from gw_store import Store, iso

from mcp_gateway.clock import Clock
from mcp_gateway.connect import add_connect_parser, add_removed_register_parser, connect, removed_register
from mcp_gateway.service import add_service_parser, service
from mcp_gateway.setup import add_setup_parser, setup
from mcp_gateway.registry import build_runtimes
from mcp_gateway.runtimes import add_runtimes_parser, runtimes_command
from mcp_gateway.settings import ConfigError, load_settings

PAUSE_WAIT_S = 30.0
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NO_MATCH = 0, 1, 2, 3


def _audit(store: Store, action: str, outcome: str, target: str | None = None,
           detail: dict[str, Any] | None = None) -> None:
    store.audit(correlation_id=secrets.token_hex(8), actor="operator", action=action, outcome=outcome,
                target=target, detail=detail or {})


def _left(store: Store) -> list[dict[str, Any]]:
    """Jobs still running, plus finished jobs whose process group, recorded during this boot, still exists.

    A pgid recorded before a reboot, or with an unknown boot id, is not reported: the gateway never signals
    it, and the number may name an unrelated group (`Store.recorded_group_alive`).
    """
    left = [j for j in store.jobs_in_state("running")]
    for job in store.jobs_in_state("done", "needs_input", "failed", "interrupted"):
        if store.recorded_group_alive(job):
            left.append(job)
    return left


def pause(store: Store, out: TextIO, wait_s: float = PAUSE_WAIT_S) -> int:
    before = len(store.jobs_in_state("running", "queued"))
    store.set_control("paused", "1")
    _audit(store, "admin:pause", "ok")
    deadline = time.monotonic() + wait_s
    left = _left(store)
    while left and time.monotonic() < deadline:
        time.sleep(0.5)
        left = _left(store)
    if left:
        print("paused, but these jobs or process groups are left:", file=out)
        for job in left:
            print(f"  {job['id']} state {job['state']} pgid {job.get('pgid')}", file=out)
        return EXIT_ERROR
    print(f"paused; stopped {before} jobs", file=out)
    return EXIT_OK


def resume(store: Store, out: TextIO) -> int:
    store.set_control("paused", "0")
    _audit(store, "admin:resume", "ok")
    print("resumed", file=out)
    return EXIT_OK


def status(store: Store, settings: Any, as_json: bool, out: TextIO) -> int:
    running = [{"job": j["id"], "session": j["session"], "pgid": j.get("pgid"), "started_at": iso(j["started_at"])}
               for j in store.jobs_in_state("running")]
    probes: dict[str, Any] = {}
    try:
        runtimes = build_runtimes(settings)
    except ConfigError as exc:
        runtimes = {}
        probes["error"] = str(exc)

    async def probe_all() -> None:
        for name, runtime in runtimes.items():
            approvals = settings.runtimes[name].approvals   # decision 12
            try:
                st = await asyncio.wait_for(runtime.probe(), 30)
                probes[name] = {"version": st.version, "logged_in": st.logged_in, "auth_method": st.auth_method,
                                "approvals": approvals, "detail": st.detail}
            except Exception as exc:  # noqa: BLE001
                probes[name] = {"approvals": approvals, "error": str(exc)}
            await runtime.close()

    asyncio.run(probe_all())
    data = {"paused": store.control("paused") == "1", "running": running, "runtimes": probes}
    _audit(store, "admin:status", "ok")
    if as_json:
        print(json.dumps(data, indent=2), file=out)
        return EXIT_OK
    print(f"paused: {'yes' if data['paused'] else 'no'}", file=out)
    print(f"running jobs: {len(running)}", file=out)
    for job in running:
        print(f"  {job['job']} session {job['session']} pgid {job['pgid']}", file=out)
    for name, probe in probes.items():
        print(f"runtime {name}: {json.dumps(probe)}", file=out)
    return EXIT_OK


def principal_command(store: Store, command: str, principal: str, out: TextIO, err: TextIO) -> int:
    if store.principal(principal) is None:
        print(f"no principal {principal}", file=err)
        _audit(store, f"admin:principal-{command}", "not_found", principal)
        return EXIT_NO_MATCH
    store.set_principal_disabled(principal, command == "disable")
    _audit(store, f"admin:principal-{command}", "ok", principal)
    print(f"{command}d principal {principal}", file=out)
    return EXIT_OK


def teams_clean(store: Store, settings: Any, args: argparse.Namespace, out: TextIO, err: TextIO,
                now: float) -> int:
    """`gw-admin teams clean`: remove idle team folders now, as the gateway's hourly pass does.

    `--idle-days` overrides `[workspaces].idle_days` for this run; `--team` limits it to one team; `--force`
    removes the folder whatever its idle time, never while the team has a queued or running job.
    """
    root = settings.workspace_root
    if root is None:
        print("team folders are off ([workspaces].enabled = false)", file=err)
        return EXIT_USAGE
    if args.team is not None and not LABEL_DIR.match(args.team):
        print(f"--team must be a team label such as 1.3, not {args.team}", file=err)
        return EXIT_USAGE
    idle_s = settings.workspace_idle_s if args.idle_days is None else args.idle_days * 86400
    results = clean_workspaces(store, root, now, idle_s, team=args.team, force=args.force, dry_run=args.dry_run)
    for result in results:
        if result.removed:
            _audit(store, "admin:workspace-clean", "ok", result.team, result.as_dict())
    if args.json:
        print(json.dumps({"root": root, "teams": [r.as_dict() for r in results]}, indent=2), file=out)
    else:
        print(f"team folders under {root}", file=out)
        for r in results:
            idle = "" if r.idle_s is None else f", idle {r.idle_s / 86400:.1f} days"
            print(f"  {'removed' if r.removed else 'kept'} {r.team}: {r.reason}{idle}", file=out)
        if not results:
            print("  none", file=out)
    if args.team is not None and not results:
        print(f"no team folder {args.team} under {root}", file=err)
        return EXIT_NO_MATCH
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gw-admin", description="Operator commands of the MCP agent gateway")
    parser.add_argument("--config", help="configuration file path (default: $GW_CONFIG, else the platform default of docs/configuration.md)")
    sub = parser.add_subparsers(dest="command", required=True)
    add_key_parser(sub)
    add_connect_parser(sub)
    add_removed_register_parser(sub)
    add_setup_parser(sub)
    add_service_parser(sub)
    add_runtimes_parser(sub)
    sub.add_parser("pause", help="stop all agent work and refuse write tools")
    sub.add_parser("resume", help="accept write tools again")
    st = sub.add_parser("status", help="paused flag, running jobs, runtime probes")
    st.add_argument("--json", action="store_true")
    teams = sub.add_parser("teams", help="team folders under [workspaces].root")
    teams_sub = teams.add_subparsers(dest="teams_command", required=True)
    tc = teams_sub.add_parser("clean", help="remove the folders of idle teams now")
    tc.add_argument("--team", help="only this team label, such as 1.3")
    tc.add_argument("--idle-days", type=int, help="idle days before removal for this run (default: idle_days)")
    tc.add_argument("--force", action="store_true", help="remove whatever the idle time; never a busy team")
    tc.add_argument("--dry-run", action="store_true", help="report what would be removed, remove nothing")
    tc.add_argument("--json", action="store_true")
    pr = sub.add_parser("principal", help="disable or enable a principal")
    pr.add_argument("action", choices=["disable", "enable"])
    pr.add_argument("principal")
    return parser


def main(argv: list[str] | None = None, out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "register":
        return removed_register(args, err)
    if args.command == "setup":
        # setup runs before a valid configuration file exists, so it reads and writes the raw file itself
        return setup(args, out, err)
    try:
        settings = load_settings(args.config)
    except ConfigError as exc:
        print(str(exc), file=err)
        return EXIT_USAGE
    clock = Clock().now
    store = Store(settings.data_dir, clock=clock)
    try:
        if args.command == "runtimes":
            return runtimes_command(args, settings, store, out, err, clock)
        if args.command == "key":
            return run_key_command(args, store, out, err)
        if args.command == "connect":
            return connect(args, settings, store, out, err)
        if args.command == "service":
            return service(args, settings, out, err)
        if args.command == "pause":
            return pause(store, out)
        if args.command == "resume":
            return resume(store, out)
        if args.command == "status":
            return status(store, settings, args.json, out)
        if args.command == "teams":
            return teams_clean(store, settings, args, out, err, clock())
        return principal_command(store, args.action, args.principal, out, err)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
