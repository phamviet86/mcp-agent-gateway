"""`gw-admin setup [--root <folder>]... [--check]` (contract 0903 version 7, ADRs 0017 and 0024).

Find each runtime CLI, check its login, prove it with the contract check (contract 0607 version 7, Contract
check, which holds the smoke run), then write the configuration file (`config.toml`: seeded by setup, edited by the owner afterwards, so it stays config) with `allowed_roots` and each runtime's
`cli`, `enabled`, and `approvals`, keeping every other value already in the file. Since layout v3 `--root` is optional:
without allowed roots every session works in its team folder in the data folder (ADR 0027). `--check` runs the same checks
and writes no configuration file. Both store each check result in `runtime_checks`, so the gateway runs no
second check before the first job on the same CLI version.

The contract check is `gw_jobs.contract_check` of the 0203 module: it drives the adapter directly, with new
temporary folders under the first allowed root (else under the default team-folder root `<data folder>/teams`), outside every session and job row, because the command runs
before any service exists (contract 0903, gw-admin setup). Its smoke step follows the engine's end rules: the
run must complete without a lead question and with no denied permission request.

Test seam: `GW_SETUP_ADAPTER=<module>:<Class>` builds that adapter class for every runtime instead of the
registry's vendor adapter, so the contract cases run the stand-in CLIs through the fake adapter.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from gw_jobs import CheckResult, contract_check
from gw_store import Store
from gw_tooling.runtime_api import check_cli, run_status_command

from mcp_gateway.registry import build_adapter
from mcp_gateway.settings import (
    DEFAULT_APPROVALS,
    OLD_LIMITS,
    ConfigError,
    check_roots,
    config_path,
    data_dir_of,
    gateway_folders,
    secrets_dir,
    teams_dir,
)

SETUP_RUNTIMES = {"claude": "claude", "codex": "codex", "antigravity": "agy", "opencode": "opencode"}   # runtime -> CLI name on PATH
ADAPTER_VAR = "GW_SETUP_ADAPTER"
TERMS_LINE = ("note: the gateway runs these runtimes unattended on your accounts, and each contract check spent "
              "model usage; read each vendor's current terms for unattended and automated use, Google's for Antigravity "
              "included.")
EXIT_OK, EXIT_NONE, EXIT_USAGE = 0, 1, 2


@dataclass
class Outcome:
    name: str
    cli: str
    version: str | None
    approvals: str
    passed: bool
    reason: str = ""
    check: CheckResult | None = None

    def line(self) -> str:
        if self.passed:
            return f"pass {self.name} {self.version} approvals {self.approvals}"
        return f"fail {self.name} {self.reason}"


def add_setup_parser(subparsers: Any) -> None:
    st = subparsers.add_parser("setup", help="find and contract-check each runtime, then write the config file")
    st.add_argument("--root", action="append", default=[], help="an allowed root folder (repeat for more)")
    st.add_argument("--check", action="store_true", help="run the checks and record the results in the database, without writing config.toml")


# ---- configuration file ----------------------------------------------------------------------------


def read_raw(path: Path) -> dict[str, Any] | None:
    """The file's TOML table, or None when the file does not exist."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(str(path), f"not valid TOML: {exc}") from exc


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    raise TypeError(f"no TOML form for {type(value).__name__}")


def dump_toml(raw: dict[str, Any]) -> str:
    """TOML text for the configuration file's shapes: scalars, string lists, tables, `[runtimes.<name>]`."""
    lines = [f"{key} = {_value(value)}" for key, value in raw.items() if not isinstance(value, dict)]
    for key, table in raw.items():
        if not isinstance(table, dict):
            continue
        scalars = {k: v for k, v in table.items() if not isinstance(v, dict)}
        if scalars or not table:
            lines += ["", f"[{key}]", *(f"{k} = {_value(v)}" for k, v in scalars.items())]
        for sub, subtable in table.items():
            if isinstance(subtable, dict):
                lines += ["", f"[{key}.{sub}]", *(f"{k} = {_value(v)}" for k, v in subtable.items())]
    return "\n".join(lines).lstrip("\n") + "\n"


def write_config(path: Path, text: str) -> None:
    """Create the folder with mode 0700 and the file with mode 0600, replacing it atomically."""
    if not path.parent.is_dir():
        path.parent.mkdir(parents=True, mode=0o700)
        os.chmod(path.parent, 0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def merged(raw: dict[str, Any], roots: list[str], outcomes: list[Outcome]) -> dict[str, Any]:
    """`raw` with the new roots and runtime entries, without the 0.5.0 limit keys."""
    out = dict(raw)
    out["allowed_roots"] = roots
    limits = out.get("limits")
    if isinstance(limits, dict):
        out["limits"] = {k: v for k, v in limits.items() if k not in OLD_LIMITS}
    runtimes = dict(out.get("runtimes") or {})
    for item in outcomes:
        entry = dict(runtimes.get(item.name) or {})
        entry.update({"enabled": item.passed, "cli": item.cli, "approvals": item.approvals})
        runtimes[item.name] = entry
    out["runtimes"] = runtimes
    return out


# ---- checks ------------------------------------------------------------------------------------------


def find_cli(configured: Any, cli_name: str) -> str | None:
    """`[runtimes.<name>].cli` when it is an executable file, else the CLI name on PATH."""
    if isinstance(configured, str) and configured and check_cli(configured) is None:
        return configured
    found = shutil.which(cli_name)
    return os.path.abspath(found) if found else None


async def first_version_line(cli: str) -> str | None:
    code, output = await run_status_command([cli, "--version"])
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[0] if code == 0 and lines else None


async def check_runtime(name: str, entry: dict[str, Any], root: str) -> Outcome:
    approvals = entry.get("approvals", DEFAULT_APPROVALS)
    if approvals not in ("cli", "auto"):
        approvals = DEFAULT_APPROVALS
    cli = find_cli(entry.get("cli"), SETUP_RUNTIMES[name])
    if cli is None:
        configured = entry.get("cli") or ""
        return Outcome(name, configured, None, approvals, False,
                       f"CLI not found: no executable {SETUP_RUNTIMES[name]} on PATH"
                       + (f" or at {configured}" if configured else ""))
    version = None if name == "opencode" else await first_version_line(cli)
    runtime = build_adapter(name, cli, approvals, os.environ.get(ADAPTER_VAR) or None,
                            entry.get("connectors", False), entry.get("default_model"))
    try:
        status = await asyncio.wait_for(runtime.probe(), 30)
        version = version or status.version
        if status.version is None:
            return Outcome(name, cli, version, approvals, False, status.detail)
        if status.logged_in is False:
            return Outcome(name, cli, version, approvals, False, f"not logged in ({status.detail})")
        result = await contract_check(runtime, root)
        return Outcome(name, cli, version, approvals, result.passed, result.reason, result)
    except Exception as exc:  # noqa: BLE001
        return Outcome(name, cli, version, approvals, False, str(exc) or type(exc).__name__)
    finally:
        await asyncio.gather(runtime.close(), return_exceptions=True)


# ---- command -----------------------------------------------------------------------------------------


def setup(args: argparse.Namespace, out: TextIO, err: TextIO, clock: Any = None) -> int:
    path = Path(args.config) if args.config else config_path()
    try:
        raw = read_raw(path)
        roots = check_roots(list(args.root) if args.root else list((raw or {}).get("allowed_roots") or []),
                            gateway_folders(data_dir_of(raw or {}), path.parent))
        workspaces = (raw or {}).get("workspaces")
        if not roots and isinstance(workspaces, dict) and workspaces.get("enabled") is False:
            raise ConfigError("allowed_roots", "pass --root <folder>: team folders are off, so the gateway needs "
                                               "at least one allowed root")
    except ConfigError as exc:
        print(str(exc), file=err)
        return EXIT_USAGE
    raw = raw or {}
    work = roots[0] if roots else _team_root(raw)
    tables: dict[str, Any] = raw["runtimes"] if isinstance(raw.get("runtimes"), dict) else {}
    outcomes = []
    for name in SETUP_RUNTIMES:
        entry = dict(tables.get(name) or {})
        entry.setdefault("connectors", tables.get("connectors", False))
        if name == "opencode":
            print("OpenCode has no OS sandbox. Its commands run with the service user's access.", file=out, flush=True)
        outcomes.append(asyncio.run(check_runtime(name, entry, work)))
    for item in outcomes:
        print(item.line(), file=out)
    print(TERMS_LINE, file=out)
    if not args.check:
        written = list(args.root) if args.root else list(raw.get("allowed_roots") or roots)
        write_config(path, dump_toml(merged(raw, written, outcomes)))
        print(f"wrote {path}", file=out)
        _secrets_folder(out)
    _audit(raw, outcomes, args.check, clock)
    return EXIT_OK if any(item.passed for item in outcomes) else EXIT_NONE


def _secrets_folder(out: TextIO) -> None:
    """Create the native install's secrets folder with mode 0700 (layout v3, Direct install); the Docker image
    sets `GW_SECRETS_DIR=/run/secrets`, which Compose owns, so nothing is made there."""
    if os.environ.get("GW_SECRETS_DIR"):
        return
    folder = secrets_dir()
    if not folder.is_dir():
        folder.mkdir(parents=True, mode=0o700)
        os.chmod(folder, 0o700)
        print(f"made {folder} (mode 0700) for secret files", file=out)


def _team_root(raw: dict[str, Any]) -> str:
    """The default team-folder root `<data folder>/teams`, made with mode 0700: the contract check's folder when
    the configuration lists no allowed root (ADR 0027)."""
    root = str(teams_dir(data_dir_of(raw)))
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _audit(raw: dict[str, Any], outcomes: list[Outcome], check: bool, clock: Any) -> None:
    store = Store(data_dir_of(raw), **({"clock": clock} if clock else {}))
    try:
        for item in outcomes:
            if item.check is not None:
                store.record_runtime_check(item.name, passed=item.check.passed, cli_version=item.check.cli_version,
                                           reason=item.check.reason, steps=item.check.steps)
        store.audit(correlation_id=f"setup-{os.getpid()}", actor="operator", action="admin:setup",
                    outcome="ok" if any(item.passed for item in outcomes) else "failed",
                    detail={"check": check, "runtimes": {item.name: {"result": "pass" if item.passed else "fail",
                                                                     "version": item.version,
                                                                     "approvals": item.approvals,
                                                                     "reason": item.reason}
                                                         for item in outcomes}})
    finally:
        store.close()
