"""`gw-admin runtimes check|update` (contract 0903 version 7, ADR 0024).

`check [name|all] [--json]` runs the contract check of `gw_jobs.contract_check` on each runtime and stores the
result in `runtime_checks`, where the running gateway reads it. `update [name|all] [--method M] [--force]
[--timeout S]` drains the runtime, runs the vendor's own update command from `AgentRuntime.update_plan()`,
compares the version before and after, then runs the contract check; the gateway takes jobs for the runtime
again only when the check passes.

gw-admin and the gateway are separate processes that share only the SQLite file: the `activity` columns of
`runtime_checks` (`updating`, `stopping`, `checking`) tell the gateway to refuse new jobs (`runtime_updating`),
hold queued ones, and, for `stopping`, interrupt the running ones. Every activity carries an expiry, so a
crashed gw-admin never blocks a runtime for longer than that.

Never run as root: the vendors install per user and say not to update with `sudo`
(https://code.claude.com/docs/en/setup). Every command is printed before it runs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import time
from collections.abc import Callable
from typing import Any, TextIO

from gw_jobs import CheckResult, contract_check
from gw_store import Store
from gw_tooling.runtime_api import AgentRuntime, InvalidOption, child_env

from mcp_gateway.registry import build_runtimes
from mcp_gateway.settings import ConfigError, Settings

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
DRAIN_TIMEOUT_S = 600          # wait this long for running jobs before giving up (or stopping them with --force)
STOP_WAIT_S = 60.0             # with --force, wait this long for the stopped jobs to end
UPDATE_TIMEOUT_S = 900.0       # the vendor update command
CHECK_HOLD_S = 900.0           # a check holds the runtime this long at most
CLAIM_WAIT_S = 120.0           # wait this long for a check the gateway is running
POLL_S = 1.0


def add_runtimes_parser(subparsers: Any) -> None:
    rt = subparsers.add_parser("runtimes", help="check runtimes against the gateway contract, or update their CLIs")
    sub = rt.add_subparsers(dest="runtimes_command", required=True)
    check = sub.add_parser("check", help="run the contract check and store the result")
    check.add_argument("runtime", nargs="?", default="all", help="a runtime name, or all (default)")
    check.add_argument("--json", action="store_true")
    update = sub.add_parser("update", help="drain a runtime, update its CLI, and check it again")
    update.add_argument("runtime", nargs="?", default="all", help="a runtime name, or all (default)")
    update.add_argument("--method", help="install method instead of the detected one (native, npm, homebrew, "
                                         "installer, curl, brew, as the runtime offers)")
    update.add_argument("--force", action="store_true",
                        help="interrupt jobs still running after --timeout instead of giving up")
    update.add_argument("--timeout", type=int, default=DRAIN_TIMEOUT_S,
                        help=f"seconds to wait for running jobs (default {DRAIN_TIMEOUT_S})")


class Admin:
    """One `gw-admin runtimes` run: settings, the store, adapters, and the output streams."""

    def __init__(self, settings: Settings, store: Store, out: TextIO, err: TextIO,
                 now: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.store = store
        self.out = out
        self.err = err
        self.now = now

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def names(self, wanted: str) -> list[str]:
        if wanted == "all":
            return [n for n, r in self.settings.runtimes.items() if r.enabled]
        if wanted not in self.settings.runtimes:
            raise ConfigError("runtime", f"no runtime {wanted}; configured: {', '.join(self.settings.runtimes)}")
        return [wanted]

    def audit(self, action: str, outcome: str, target: str, detail: dict[str, Any]) -> None:
        self.store.audit(correlation_id=secrets.token_hex(8), actor="operator", action=action, outcome=outcome,
                         target=target, detail=detail)

    def claim(self, name: str, activity: str, until: float) -> bool:
        """Claim the runtime, waiting up to `CLAIM_WAIT_S` for a check the gateway is running."""
        deadline = time.monotonic() + CLAIM_WAIT_S
        while True:
            if self.store.claim_runtime(name, activity, "operator", until):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_S)

    async def check(self, name: str, runtime: AgentRuntime) -> CheckResult:
        entries: tuple[str, ...] = ()
        if hasattr(runtime, "user_entries"):
            entries = tuple(self.store.registration_names("codex"))
        result = await contract_check(runtime, self.settings.check_root, entries)
        self.store.record_runtime_check(name, passed=result.passed, cli_version=result.cli_version,
                                        reason=result.reason, steps=result.steps)
        return result

    def result_line(self, result: CheckResult) -> str:
        if result.passed:
            return f"{result.runtime} {result.cli_version}: contract ok"
        return f"{result.runtime} {result.cli_version or '(no version)'}: contract failed at {result.reason}"


# ---- check -------------------------------------------------------------------------------------------


async def run_checks(admin: Admin, names: list[str], runtimes: dict[str, AgentRuntime],
                     as_json: bool) -> int:
    results: list[CheckResult] = []
    for name in names:
        if not admin.claim(name, "checking", admin.now() + CHECK_HOLD_S):
            result = CheckResult(name, False, None, [], "busy: another check or update holds this runtime")
        else:
            try:
                result = await admin.check(name, runtimes[name])
            finally:
                admin.store.set_runtime_activity(name, None)
        admin.audit("admin:runtimes-check", "ok" if result.passed else "failed", name,
                    {"cli_version": result.cli_version, "reason": result.reason})
        results.append(result)
        if not as_json:
            admin.say(admin.result_line(result))
    if as_json:
        admin.say(json.dumps({"runtimes": [r.as_dict() for r in results]}, indent=2))
    return EXIT_OK if results and all(r.passed for r in results) else EXIT_FAILED


# ---- update ------------------------------------------------------------------------------------------


def drain(admin: Admin, name: str, timeout: int, force: bool) -> bool:
    """Wait for the runtime's running jobs; with `force`, ask the gateway to stop them. True when none is left."""
    deadline = time.monotonic() + timeout
    left = admin.store.running_jobs_of_runtime(name)
    if left:
        admin.say(f"{name}: waiting up to {timeout} s for {len(left)} running jobs")
    while left and time.monotonic() < deadline:
        time.sleep(POLL_S)
        left = admin.store.running_jobs_of_runtime(name)
    if not left:
        return True
    if not force:
        admin.say(f"{name}: {len(left)} jobs still running after {timeout} s; nothing was updated. Wait, or run "
                  f"again with --force to stop them")
        return False
    admin.say(f"{name}: stopping {len(left)} running jobs (--force)")
    admin.store.set_runtime_activity(name, "stopping", admin.now() + STOP_WAIT_S + UPDATE_TIMEOUT_S)
    stop_deadline = time.monotonic() + STOP_WAIT_S
    while left and time.monotonic() < stop_deadline:
        time.sleep(POLL_S)
        left = admin.store.running_jobs_of_runtime(name)
    if left:
        admin.say(f"{name}: {len(left)} jobs did not end within {int(STOP_WAIT_S)} s; is the gateway running? "
                  "Updating anyway")
    admin.store.set_runtime_activity(name, "updating", admin.now() + UPDATE_TIMEOUT_S + CHECK_HOLD_S)
    return True


def run_command(admin: Admin, argv: tuple[str, ...]) -> int:
    admin.say("$ " + " ".join(argv))
    try:
        proc = subprocess.run(list(argv), env=child_env(None), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=UPDATE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        admin.say(f"  {exc}")
        return -1
    for line in (proc.stdout + proc.stderr).splitlines():
        admin.say(f"  {line}")
    return proc.returncode


async def update_one(admin: Admin, name: str, runtime: AgentRuntime, method: str | None, force: bool,
                     timeout: int) -> bool:
    try:
        plan = runtime.update_plan(method)
    except InvalidOption as exc:
        admin.say(f"{name}: {exc}")
        admin.audit("admin:runtimes-update", "invalid_argument", name, {"method": method})
        return False
    if plan.argv is None:
        admin.say(f"{name}: {plan.advice}")
        admin.audit("admin:runtimes-update", "skipped", name, {"method": plan.method, "advice": plan.advice})
        return False
    until = admin.now() + timeout + STOP_WAIT_S + UPDATE_TIMEOUT_S + CHECK_HOLD_S
    if not admin.claim(name, "updating", until):
        admin.say(f"{name}: another check or update holds this runtime; try again later")
        admin.audit("admin:runtimes-update", "busy", name, {"method": plan.method})
        return False
    detail: dict[str, Any] = {"method": plan.method, "command": list(plan.argv)}
    try:
        if not drain(admin, name, timeout, force):
            admin.audit("admin:runtimes-update", "jobs_running", name, detail)
            return False
        before = (await runtime.probe()).version
        code = run_command(admin, plan.argv)
        after = (await runtime.probe()).version
        detail.update({"exit_code": code, "version_before": before, "version_after": after})
        if code != 0:
            admin.say(f"{name}: the update command exited with status {code}; {plan.advice}")
        changed = f"{before} -> {after}" if before != after else f"{after}, unchanged"
        admin.say(f"{name}: version {changed}")
        admin.store.set_runtime_activity(name, "checking", admin.now() + CHECK_HOLD_S)
        result = await admin.check(name, runtime)
        detail.update({"contract_state": "ok" if result.passed else "failed", "reason": result.reason})
        admin.say(admin.result_line(result))
        if not result.passed:
            admin.say(f"{name}: the gateway refuses {name} jobs until a check passes; run gw-admin runtimes check "
                      f"{name} after fixing it")
        passed = code == 0 and result.passed
        admin.audit("admin:runtimes-update", "ok" if passed else "failed", name, detail)
        return passed
    finally:
        admin.store.set_runtime_activity(name, None)


async def run_updates(admin: Admin, names: list[str], runtimes: dict[str, AgentRuntime], method: str | None,
                      force: bool, timeout: int) -> int:
    results = [await update_one(admin, name, runtimes[name], method, force, timeout) for name in names]
    return EXIT_OK if results and all(results) else EXIT_FAILED


# ---- command -----------------------------------------------------------------------------------------


def runtimes_command(args: argparse.Namespace, settings: Settings, store: Store, out: TextIO, err: TextIO,
                     now: Callable[[], float] = time.time) -> int:
    if os.geteuid() == 0:
        print("error: do not run gw-admin runtimes as root; run it as the user who owns the gateway and the CLIs",
              file=err)
        return EXIT_USAGE
    admin = Admin(settings, store, out, err, now)
    try:
        names = admin.names(args.runtime)
        runtimes = build_runtimes(settings)
    except ConfigError as exc:
        print(str(exc), file=err)
        return EXIT_USAGE
    if args.runtimes_command == "update" and args.timeout < 0:
        print("error: --timeout must be 0 or more seconds", file=err)
        return EXIT_USAGE

    async def go() -> int:
        try:
            if args.runtimes_command == "check":
                return await run_checks(admin, names, runtimes, args.json)
            return await run_updates(admin, names, runtimes, args.method, args.force, args.timeout)
        finally:
            await asyncio.gather(*(r.close() for r in runtimes.values()), return_exceptions=True)

    return asyncio.run(go())
