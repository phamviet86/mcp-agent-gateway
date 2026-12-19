"""`TeamJobEngine`: the job and team engine of contract 0203, satisfying `gw_jobs.interface.JobEngine`.

It is the only caller of the runtime adapters (contract 0607) and reaches the database only through the store
layer (contract 0301), each call in a worker thread. The tool face (contract 0602) and `gw-admin` call it
in-process; it holds no MCP, HTTP, or task type.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from gw_auth import mint_capability
from gw_store import FINAL_STATES, Store, iso, redact
from gw_tooling.runtime_api import (
    CAPABILITIES,
    TEAM_ENTRY,
    AdapterError,
    AgentRuntime,
    JobSpec,
    McpServerEntry,
    RunHandle,
    RuntimeStatus,
    UnsupportedOperation,
    group_alive,
    kill_group,
    parse_questions,
    unsupported_advice,
)

from gw_jobs.conformance import contract_check
from gw_jobs.instructions import worker_instructions
from gw_jobs.interface import Caller, EngineError, JobListener, Receipt, SubmitRequest
from gw_jobs.rules import ACTIVE, Placement, TeamRules
from gw_jobs.smoke import smoke_run as smoke_run_adapter
from gw_jobs.workspaces import CleanResult, ensure_team_dir, is_team_dir
from gw_jobs.workspaces import clean as clean_workspaces

log = logging.getLogger("gw_jobs")
T = TypeVar("T")

PROBE_TTL_S = 60.0
USAGE_TTL_S = 60.0
MODELS_TTL_S = 600.0
INTERRUPT_WAIT_S = 25.0
CONTROL_POLL_S = 2.0
WAIT_MAX_S = 90   # one call stays well under 100 s: proxies cap a request (MCP service layout v2)
MAX_WAIT_JOBS = 8
TRANSCRIPT_MAX = 200
TEAM_LIMITS = ("peer_jobs_per_hour", "concurrent_per_team", "chain_budget_s")
CATALOG_LIMITS = ("peer_jobs_per_hour", "concurrent_per_team", "job_timeout_s", "chain_budget_s", "max_running")
NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-"
CAP_TOKEN_VAR = "GW_CAP_TOKEN"
# Contract 0203 version 2, Runtime contract state: a check the engine runs holds the runtime this long at most,
# and `[runtimes].daily_check` checks each enabled runtime when its last check is this old.
CHECK_HOLD_S = 900.0
DAILY_CHECK_S = 86400.0
UPDATING = ("updating", "stopping")
GATEWAY_ENTRY = TEAM_ENTRY   # "mcp-agent-gateway-team", the worker's own gateway entry (contract 0607 v6, Process launch)


class RuntimeSetting(Protocol):
    """One `[runtimes.<name>]` table, as the configuration loader of contract 0903 gives it."""

    @property
    def enabled(self) -> bool: ...
    @property
    def cli(self) -> str: ...
    @property
    def missing(self) -> bool: ...
    @property
    def approvals(self) -> str: ...
    @property
    def connectors(self) -> bool: ...


class EngineSettings(Protocol):
    """The configuration values the engine reads (contract 0203, Requires from other modules)."""

    @property
    def allowed_roots(self) -> Sequence[str]: ...
    @property
    def data_dir(self) -> Path: ...
    @property
    def config_dir(self) -> Path: ...
    @property
    def peers_enabled(self) -> bool: ...
    @property
    def mcp_url(self) -> str: ...
    @property
    def results(self) -> Mapping[str, int]: ...
    @property
    def warnings(self) -> Sequence[str]: ...
    @property
    def runtimes(self) -> Mapping[str, RuntimeSetting]: ...
    @property
    def daily_check(self) -> bool: ...
    def limit(self, name: str) -> int: ...


Minter = Callable[..., str]


@dataclass
class Run:
    job: str
    session: str
    runtime: str
    handle: RunHandle | None = None
    reason: str | None = None              # interrupted | timeout | cancelled | paused | updating
    task: asyncio.Task[None] | None = None
    latest_message: str | None = None
    last_touch: float = 0.0
    started: asyncio.Event = field(default_factory=asyncio.Event)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _reason_text(reason: str) -> str:
    return {"timeout": "the job deadline passed", "cancelled": "the task was cancelled",
            "paused": "the gateway was paused",
            "updating": "the runtime CLI is being updated (gw-admin runtimes update --force)"}.get(
                reason, "the job was interrupted")


def _exactly_one(first: object, second: object, names: tuple[str, str]) -> None:
    if bool(first) == bool(second):
        raise EngineError("invalid_argument", f"give exactly one of {names[0]} or {names[1]}",
                          field=names[0] if first else names[1])


class TeamJobEngine:
    """The engine of contract 0203. Build one per gateway process, `subscribe` listeners, then `start()`."""

    def __init__(self, settings: EngineSettings, store: Store, runtimes: Mapping[str, AgentRuntime],
                 now: Callable[[], float], mint: Minter = mint_capability) -> None:
        self.settings = settings
        self.store = store
        self.runtimes = dict(runtimes)
        self.now = now
        self.mint = mint
        self.rules = TeamRules(store, self.db, now, settings.limit)
        self.runs: dict[str, Run] = {}
        self.listeners: list[JobListener] = []
        self.wake = asyncio.Event()
        self.probes: dict[str, tuple[float, RuntimeStatus]] = {}
        self.models_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.usage_cache: dict[str, tuple[float, dict[str, object] | None, str | None]] = {}
        self.usage_locks = {name: asyncio.Lock() for name in runtimes}
        self.checks: dict[str, asyncio.Task[None]] = {}
        self._paused = False
        self.background: list[asyncio.Task[None]] = []
        self.listener_tasks: set[asyncio.Task[None]] = set()
        self.stopping = False
        # Held while a job is created and while a team folder is removed, so the cleanup never removes the
        # folder of a job that is being created.
        self.workspace_lock = asyncio.Lock()

    # ---- plumbing ---------------------------------------------------------------------------

    async def db(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        return await asyncio.to_thread(functools.partial(fn, *args, **kwargs))

    def limit(self, name: str) -> int:
        return self.settings.limit(name)

    @property
    def workspace_root(self) -> str | None:
        """`[workspaces].root` resolved, or None when team folders are off."""
        return getattr(self.settings, "workspace_root", None)

    async def _own_team_dir(self, path: str, placement: Placement) -> bool:
        """Whether `path` names the team folder of the placement's existing team (made again when missing)."""
        root = self.workspace_root
        if root is None or placement.team_id is None or not os.path.isabs(path):
            return False
        label = await self.rules.team_label(placement.team_id)
        return label is not None and os.path.realpath(path) == os.path.join(root, label)

    async def _team_folder(self, team_id: int) -> str:
        """Create the team's folder when missing and return it as a checked cwd."""
        root = self.workspace_root
        label = await self.rules.team_label(team_id)
        if root is None or label is None:
            raise EngineError("invalid_argument", "a new session needs cwd", field="cwd")
        try:
            folder = await self.db(ensure_team_dir, root, label)
        except (OSError, ValueError) as exc:
            raise EngineError("cwd_not_allowed", f"the team folder of {label} cannot be used: {exc}",
                              cwd=os.path.join(root, label), reason="team folder unusable") from exc
        return self.check_cwd(folder)

    async def team_files_folder(self, caller: Caller, label: str) -> str:
        """The folder of the file channel: the team's current folder, as a new session of the team would get it.

        The team must be within the caller's reach (`not_found` otherwise). That is the folder of the newest
        session the team's client opened, else the team folder, which is made when missing. A team that never
        opened a session and has no team folders gets `not_found`.
        """
        team_id = await self.rules.team(caller, label)
        raw = await self.db(self.store.team_current_cwd, team_id)
        if raw and not (is_team_dir(self.workspace_root, str(raw)) and os.path.basename(str(raw)) == label):
            folder = os.path.realpath(str(raw))
            if not os.path.isdir(folder):
                raise EngineError("not_found", f"the folder of team {label} no longer exists", handle=label,
                                  reason="folder gone")
            return self.check_cwd(folder)
        if self.workspace_root is None:
            raise EngineError("not_found", f"team {label} has no folder: team folders are off and it named no cwd",
                              handle=label, reason="no folder")
        async with self.workspace_lock:
            return await self._team_folder(team_id)

    def enabled_runtimes(self) -> list[str]:
        """Runtimes in configuration order that are enabled and whose CLI file exists (the `submit` default)."""
        return [n for n, r in self.settings.runtimes.items() if r.enabled and not r.missing and n in self.runtimes]

    # ---- lifecycle ----------------------------------------------------------------------------

    def subscribe(self, listener: JobListener) -> None:
        self.listeners.append(listener)

    async def start(self) -> None:
        """Restart recovery (contract 0203, Restart recovery, steps 1 to 5), then the scheduler."""
        rows = await self.db(self.store.recover_after_restart, None)
        if rows:
            log.info("recovered %d unfinished jobs after a restart", len(rows))
        pending: list[asyncio.Task[None]] = []
        for row in rows:
            job = await self.db(self.store.job, str(row["id"]))
            if job is not None:
                pending += await self._notify_final(job)
        if pending:
            await asyncio.wait(pending)   # every listener has seen each recovered job before start() returns
        self._paused = await self._read_paused()
        loop = asyncio.get_running_loop()
        self.background = [loop.create_task(self._scheduler()), loop.create_task(self._control_poller()),
                           loop.create_task(self._maintenance())]
        self.wake.set()

    async def close(self) -> None:
        """SIGTERM path: stop the scheduler, interrupt every running job, kill its group, mark it interrupted."""
        self.stopping = True
        for task in self.background:
            task.cancel()
        for task in list(self.checks.values()):
            task.cancel()
        await asyncio.gather(*(self._interrupt_job(job, "interrupted") for job in list(self.runs)),
                             return_exceptions=True)
        await asyncio.gather(*(r.close() for r in self.runtimes.values()), return_exceptions=True)
        if self.listener_tasks:
            await asyncio.wait(set(self.listener_tasks), timeout=6)

    @property
    def paused(self) -> bool:
        return self._paused

    async def _read_paused(self) -> bool:
        return await self.db(self.store.control, "paused") == "1"

    async def pause(self) -> None:
        await self.db(self.store.set_control, "paused", "1")
        if not self._paused:
            self._paused = True
            await self._apply_pause()

    async def resume(self) -> None:
        await self.db(self.store.set_control, "paused", "0")
        self._paused = False
        self.wake.set()

    async def _refuse_when_paused(self) -> None:
        """The stored flag decides, so `gw-admin resume` from another process takes effect at once."""
        if await self._read_paused():
            raise EngineError("paused", "the gateway is paused; reads, stop, and interrupt keep working")
        if self._paused:
            self._paused = False
            self.wake.set()

    # ---- lookups ------------------------------------------------------------------------------

    async def _session_row(self, session_id: str) -> dict[str, Any] | None:
        return await self.db(self.store.session, session_id)

    async def _runtime_of(self, session_id: str) -> str | None:
        session = await self._session_row(session_id)
        return None if session is None else str(session["runtime"])

    async def _session(self, caller: Caller, ref: str, *, read: bool = False) -> dict[str, Any]:
        """A session by id or name of the caller's principal, within the caller's reach, else `not_found`."""
        session = await self.db(self.store.session, ref) if ref.startswith("ses_") else None
        if session is None:
            session = await self.db(self.store.session_by_name, caller.principal, ref)
        admin_read = read and caller.admin and caller.scope == "principal"
        if session is None or (session["principal"] != caller.principal and not admin_read):
            raise EngineError("not_found", f"no session {ref} in your reach", handle=ref)
        if caller.scope == "team" or caller.kind == "worker":
            team_id = await self.db(self.store.session_team, session["id"])
            if not await self.rules.in_scope(caller, team_id, session["principal"]):
                raise EngineError("not_found", f"no session {ref} in your reach", handle=ref)
        return dict(session)

    async def _starter(self, caller: Caller) -> dict[str, Any] | None:
        """The worker's own job, which must still run to start a peer; None for a client."""
        if caller.kind != "worker":
            return None
        job = await self.db(self.store.job, caller.job or "")
        if job is None or job["state"] != "running":
            raise EngineError("not_found", "the worker's job is not running", handle=caller.job or "")
        return dict(job)

    def _running_of(self, session_id: str) -> Run | None:
        return next((r for r in self.runs.values() if r.session == session_id), None)

    # ---- cwd rules ----------------------------------------------------------------------------

    def in_team_area(self, real: str) -> bool:
        """True for a resolved path strictly inside the team-folder root (contract 0203 version 5, ADR 0027).

        The default root `<data folder>/teams` lies inside the data folder, so a team folder there passes the cwd
        rules although no allowed root holds it; the settings already checked a root the owner set.
        """
        root = self.workspace_root
        return root is not None and real != os.path.realpath(root) and _under(real, os.path.realpath(root))

    def check_root(self) -> str:
        """The folder of the contract check: the first allowed root, else the team-folder root (made 0700)."""
        if self.settings.allowed_roots:
            return self.settings.allowed_roots[0]
        root = self.workspace_root or os.path.join(str(self.settings.data_dir), "teams")
        os.makedirs(root, mode=0o700, exist_ok=True)
        return root

    def check_cwd(self, raw: str) -> str:
        """Contract 0203, cwd rules 1 to 6; returns the resolved path."""
        if not os.path.isabs(raw):
            raise EngineError("invalid_argument", "cwd must be an absolute path", field="cwd")
        real = os.path.realpath(raw)
        if not os.path.isdir(real):
            raise EngineError("cwd_not_allowed", f"{raw} is not a directory", cwd=raw, reason="not a directory")
        if self.in_team_area(real):
            return real
        if not any(_under(real, root) for root in self.settings.allowed_roots):
            raise EngineError("cwd_not_allowed", f"{raw} is outside the allowed roots", cwd=raw,
                              reason="outside allowed roots")
        for gateway_dir in (os.path.realpath(self.settings.data_dir), os.path.realpath(self.settings.config_dir)):
            if _under(real, gateway_dir) or _under(gateway_dir, real):
                raise EngineError("cwd_not_allowed", f"{raw} is a gateway directory", cwd=raw,
                                  reason="gateway directory")
        return real

    # ---- runtime registry ---------------------------------------------------------------------

    async def probe(self, name: str, row: Mapping[str, Any] | None = None) -> RuntimeStatus:
        """The cached probe (60 s); a contract check stored after the cached probe makes it probe again."""
        cached = self.probes.get(name)
        checked = float((row or {}).get("checked_at") or 0.0)
        if cached and self.now() - cached[0] < PROBE_TTL_S and cached[0] >= checked:
            return cached[1]
        status = await self.runtimes[name].probe()
        self.probes[name] = (self.now(), status)
        return status

    async def models(self, name: str) -> tuple[dict[str, Any], str | None]:
        cached = self.models_cache.get(name)
        if cached and self.now() - cached[0] < MODELS_TTL_S:
            return cached[1], None
        try:
            models: dict[str, Any] = dict(await asyncio.wait_for(self.runtimes[name].models(), 30))
            self.models_cache[name] = (self.now(), models)
            return models, None
        except Exception as exc:  # noqa: BLE001
            if cached:
                return cached[1], f"{name}: model listing failed, showing the last known list ({exc})"
            return {}, f"{name}: model listing failed ({exc})"

    def _activity(self, row: Mapping[str, Any] | None) -> str | None:
        """The runtime's unexpired activity (`updating`, `stopping`, `checking`), else None."""
        if not row or not row.get("activity"):
            return None
        return str(row["activity"]) if float(row.get("activity_until") or 0.0) >= self.now() else None

    @staticmethod
    def _contract(row: Mapping[str, Any] | None, version: str | None) -> str:
        """`ok` or `failed` when the last check ran on `version`, else `unchecked`."""
        if not row or row.get("checked_at") is None or version is None or row.get("cli_version") != version:
            return "unchecked"
        return str(row["contract_state"])

    async def runtime_entry(self, name: str) -> tuple[dict[str, Any], list[str]]:
        warnings: list[str] = []
        conf = self.settings.runtimes[name]
        runtime = self.runtimes[name]
        row = await self.db(self.store.runtime_check, name)
        status = await self.probe(name, row)
        models, warning = await self.models(name)
        if warning:
            warnings.append(warning)
        reason = None
        if not conf.enabled:
            reason = "disabled in configuration"
        elif conf.missing or status.version is None and status.detail.startswith("CLI not found"):
            reason = status.detail if status.detail.startswith("CLI not found") else f"CLI not found at {conf.cli}"
        elif status.logged_in is False:
            reason = status.detail if status.version is None else "not logged in"
        contract = self._contract(row, status.version)
        if reason is None and contract == "failed":
            reason = f"contract check failed on {status.version}: {(row or {}).get('reason') or 'no reason'}"
        if reason is None and status.logged_in is None:
            warnings.append(f"{name}: login status unknown")
        activity = self._activity(row)
        if activity in UPDATING:
            warnings.append(f"{name}: the CLI is being updated; new jobs are refused until the update ends")
        supports = sorted(runtime.capabilities)
        entry = {"cli": conf.cli, "version": status.version, "logged_in": status.logged_in,
                 "auth_method": status.auth_method, "approvals": conf.approvals,
                 "connectors": "on" if conf.connectors else ("off" if runtime.connectors_enforced else "not enforced"),
                 "supports": supports,
                 "unsupported": sorted(set(CAPABILITIES) - set(supports)),
                 "disabled": reason is not None, "disabled_reason": reason,
                 "contract_state": contract, "contract_checked_at": iso((row or {}).get("checked_at")),
                 "contract_cli_version": (row or {}).get("cli_version"),
                 "contract_reason": (row or {}).get("reason") if contract == "failed" else None,
                 "activity": activity, "models": models}
        return entry, warnings

    def _usable(self, name: str, entry: Mapping[str, Any]) -> None:
        """Refuse a new job on a disabled runtime, or on one that `gw-admin runtimes update` is updating."""
        if entry["disabled"]:
            raise EngineError("disabled_runtime", f"{name} is disabled: {entry['disabled_reason']}",
                              runtime=name, reason=entry["disabled_reason"])
        if entry["activity"] in UPDATING:
            raise EngineError("runtime_updating", f"{name} is being updated; send the job again when the update "
                              "and its contract check end", runtime=name, reason="the CLI is being updated")

    # ---- runtime contract state (contract 0203 version 2) --------------------------------------

    async def _gate(self, name: str) -> tuple[str, str]:
        """`go`, `hold` (the job stays queued), or `fail` with the reason, for a queued job on runtime `name`."""
        if name in self.checks:
            return "hold", ""
        row = await self.db(self.store.runtime_check, name)
        if self._activity(row):
            self.probes.pop(name, None)
            return "hold", ""
        version = (await self.probe(name, row)).version
        if version is None:
            return "go", ""   # the adapter reports the missing CLI when the job starts
        contract = self._contract(row, version)
        if contract == "ok":
            return "go", ""
        if contract == "failed":
            return "fail", f"{name} failed its contract check on {version}: {(row or {}).get('reason')}"
        self._start_check(name)
        return "hold", ""

    def _start_check(self, name: str) -> asyncio.Task[None]:
        task = self.checks.get(name)
        if task is None:
            task = asyncio.get_running_loop().create_task(self._check_task(name))
            self.checks[name] = task

            def done(_t: asyncio.Task[None]) -> None:
                self.checks.pop(name, None)
                self.wake.set()
            task.add_done_callback(done)
        return task

    async def _check_task(self, name: str) -> None:
        """One contract check by the gateway: claim `checking`, check, store the result, release the runtime."""
        if not await self.db(self.store.claim_runtime, name, "checking", "gateway", self.now() + CHECK_HOLD_S):
            return
        try:
            runtime = self.runtimes[name]
            entries: tuple[str, ...] = ()
            if hasattr(runtime, "user_entries"):
                entries = tuple(await self.db(self.store.registration_names, "codex"))
            log.info("contract check of %s", name)
            result = await contract_check(runtime, self.check_root(), entries)
            await self.db(self.store.record_runtime_check, name, passed=result.passed,
                          cli_version=result.cli_version, reason=result.reason, steps=result.steps)
            await self.db(self.store.audit, correlation_id=secrets.token_hex(8), actor="gateway",
                          action="runtime:check", outcome="ok" if result.passed else "failed", target=name,
                          detail={"cli_version": result.cli_version, "reason": result.reason})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("contract check of %s failed in the gateway", name)
        finally:
            await asyncio.shield(self.db(self.store.set_runtime_activity, name, None))
            self.probes.pop(name, None)
            self.models_cache.pop(name, None)

    async def check_runtime(self, runtime: str) -> dict[str, Any]:
        """Run the contract check on `runtime` now (or join the running one) and return its stored state."""
        if runtime not in self.runtimes:
            raise EngineError("invalid_argument", f"runtime must be one of {', '.join(self.runtimes)}",
                              field="runtime")
        await asyncio.shield(self._start_check(runtime))
        row = await self.db(self.store.runtime_check, runtime) or {}
        return {"runtime": runtime, "contract_state": row.get("contract_state", "unchecked"),
                "cli_version": row.get("cli_version"), "checked_at": iso(row.get("checked_at")),
                "reason": row.get("reason"), "steps": row.get("steps") or []}

    async def _usage(self, name: str) -> tuple[dict[str, object] | None, str | None]:
        """Coalesce simultaneous reads and cache failures too. Keep CLI error text out of tool results."""
        async with self.usage_locks[name]:
            cached = self.usage_cache.get(name)
            if cached and self.now() - cached[0] < USAGE_TTL_S:
                return cached[1], cached[2]
            warning = None
            try:
                read = getattr(self.runtimes[name], "usage", None)
                value = await asyncio.wait_for(read(), 15) if read is not None else None
            except Exception as exc:
                value = None
                warning = f"{name}: usage unavailable ({type(exc).__name__})"
            self.usage_cache[name] = (self.now(), value, warning)
            return value, warning

    async def _catalog_entry(self, name: str) -> tuple[dict[str, Any], list[str]]:
        entry, warnings = await self.runtime_entry(name)
        entry["usage"] = None
        if not entry["disabled"] and entry["activity"] not in UPDATING:
            entry["usage"], warning = await self._usage(name)
            if warning:
                warnings.append(warning)
        return entry, warnings

    async def catalog(self) -> dict[str, Any]:
        runtimes: dict[str, Any] = {}
        warnings: list[str] = list(self.settings.warnings)
        entries = await asyncio.gather(*(self._catalog_entry(n) for n in self.runtimes))
        for name, (entry, extra) in zip(self.runtimes, entries, strict=True):
            runtimes[name] = entry
            warnings += extra
        return {"runtimes": runtimes, "limits": {k: self.limit(k) for k in CATALOG_LIMITS},
                "peers": self.settings.peers_enabled, "allowed_roots": list(self.settings.allowed_roots),
                "workspace_root": self.workspace_root,
                "paused": await self._read_paused(), "warnings": warnings}

    async def smoke_run(self, runtime: str, root: str) -> dict[str, Any]:
        """One smoke job on `runtime` under `root`, outside every session (contract 0607, Smoke run)."""
        if runtime not in self.runtimes:
            raise EngineError("invalid_argument", f"runtime must be one of {', '.join(self.runtimes)}",
                              field="runtime")
        passed, reason = await smoke_run_adapter(self.runtimes[runtime], root)
        return {"runtime": runtime, "passed": passed, "reason": reason}

    # ---- job record ---------------------------------------------------------------------------

    async def record(self, job: dict[str, Any], session: dict[str, Any] | None = None) -> dict[str, Any]:
        """The job record of contract 0203, section Job record."""
        session = session or await self._session_row(job["session"]) or {}
        unfinished = job["state"] in ACTIVE
        error = None
        if job["state"] in ("failed", "interrupted") or job.get("error_code"):
            error = {"code": job.get("error_code") or "runtime_failed",
                     "message": job.get("error_message") or job.get("error_code") or "failed"}
        latest = None
        since = None
        if unfinished:
            run = self.runs.get(job["id"])
            latest = run.latest_message if run else None
            last = job.get("last_runtime_event_at") or job.get("started_at") or job.get("created_at")
            since = round(max(0.0, self.now() - float(last or 0.0)), 1)
        peer_jobs = await self.rules.peer_jobs(job["id"], self._runtime_of)
        usage = dict(job.get("usage") or {})
        if job.get("started_at"):
            usage["wall_s"] = int((job.get("finished_at") or self.now()) - job["started_at"])
        usage["peers"] = len(peer_jobs)
        return {
            "job": job["id"], "session": job["session"], "name": session.get("name"), "state": job["state"],
            "answer": job.get("answer"), "questions": job.get("questions") or [], "error": error,
            "runtime": session.get("runtime"), "model": session.get("model"), "effort": session.get("effort"),
            "cwd": session.get("cwd"), "label": await self.rules.job_label(job),
            "team": await self.rules.team_label(job.get("team_id")), "started_by": await self.rules.starter(job),
            "peer_jobs": peer_jobs, "root_job": job["root_job"], "parent_job": job.get("started_by"),
            "created_at": iso(job["created_at"]), "started_at": iso(job.get("started_at")),
            "finished_at": iso(job.get("finished_at")), "deadline_at": iso(job.get("deadline_at")),
            "seconds_since_last_event": since, "latest_message": latest, "usage": usage,
        }

    # ---- submit -------------------------------------------------------------------------------

    async def submit(self, caller: Caller, req: SubmitRequest) -> Receipt:
        """Create one job: a follow-up when `req.session` is set, else a new session (contract 0203, submit)."""
        await self._refuse_when_paused()
        starter = await self._starter(caller)
        session: dict[str, Any] | None = None
        session_team: int | None = None
        if req.session:
            session = await self._session(caller, req.session)
            session_team = await self.db(self.store.session_team, session["id"])
            if starter is not None and session["id"] == starter["session"]:
                raise EngineError("invalid_argument", "a worker cannot queue a job in its own session",
                                  field="session")
        placement = await self.rules.place(caller, team=req.team, session_team=session_team)
        return await self._create(caller, req, session, placement, starter)

    async def _create(self, caller: Caller, req: SubmitRequest, session: dict[str, Any] | None,
                      placement: Placement, starter: dict[str, Any] | None, *,
                      root_job: str | None = None, started_by: str | None = None,
                      budget_s: int | None = None, check_limits: bool = True) -> Receipt:
        async with self.workspace_lock:
            return await self._create_locked(caller, req, session, placement, starter, root_job=root_job,
                                             started_by=started_by, budget_s=budget_s, check_limits=check_limits)

    async def _create_locked(self, caller: Caller, req: SubmitRequest, session: dict[str, Any] | None,
                             placement: Placement, starter: dict[str, Any] | None, *,
                             root_job: str | None = None, started_by: str | None = None,
                             budget_s: int | None = None, check_limits: bool = True) -> Receipt:
        now = self.now()
        opened = placement.new_team_key is not None
        warnings: list[str] = []
        new_session: dict[str, Any] | None = None
        if session is not None:
            for key in ("name", "runtime", "model", "effort"):
                given = getattr(req, key)
                if given is not None and given != session[key]:
                    raise EngineError("invalid_argument", f"{key} differs from the session's {key}", field=key)
            if req.cwd is not None and self.check_cwd(req.cwd) != session["cwd"]:
                raise EngineError("invalid_argument", "cwd differs from the session's cwd", field="cwd")
            if is_team_dir(self.workspace_root, str(session["cwd"])) and not os.path.isdir(session["cwd"]):
                # the team folder was removed after the team went idle: a follow-up gets an empty one again
                await self.db(ensure_team_dir, str(self.workspace_root), os.path.basename(session["cwd"]))
        else:
            name = req.name
            if not name:
                raise EngineError("invalid_argument", "a new session needs name", field="name")
            if len(name) > 40 or not name[0].isalnum() or any(c not in NAME_CHARS for c in name):
                raise EngineError("invalid_argument", "name must match ^[a-z0-9][a-z0-9-]{0,39}$", field="name")
            starter_cwd = await self._session_cwd(starter) if starter else None
            raw_cwd = req.cwd or starter_cwd
            if not raw_cwd and caller.kind == "client" and placement.team_id is not None:
                # the team keeps working where its client's newest session works: a named project folder,
                # or its team folder
                raw_cwd = await self.db(self.store.team_current_cwd, placement.team_id)
            team_folder = not raw_cwd or (caller.kind == "client" and await self._own_team_dir(str(raw_cwd),
                                                                                              placement))
            if team_folder and (self.workspace_root is None or caller.kind != "client"):
                raise EngineError("invalid_argument", "a new session needs cwd", field="cwd")
            cwd = "" if team_folder else self.check_cwd(str(raw_cwd))
            if starter_cwd and not _under(cwd, starter_cwd):
                raise EngineError("cwd_not_allowed", f"{raw_cwd} is outside the worker's cwd {starter_cwd}",
                                  cwd=str(raw_cwd), reason="outside the worker's cwd")
            if await self.db(self.store.session_by_name, caller.principal, name):
                raise EngineError("conflict", f"a session named {name} exists", reason="name taken")
            runtime_name = req.runtime or next(iter(self.enabled_runtimes()), None)
            if runtime_name is None or runtime_name not in self.runtimes:
                raise EngineError("invalid_argument", f"runtime must be one of {', '.join(self.runtimes)}",
                                  field="runtime")
            entry, _ = await self.runtime_entry(runtime_name)
            self._usable(runtime_name, entry)
            models: dict[str, Any] = entry["models"]
            model = req.model or next((m for m, s in models.items() if s.get("default")), None)
            if model not in models:
                raise EngineError("invalid_argument", f"model must be one of {', '.join(models)}", field="model",
                                  valid=list(models))
            efforts = models[model]["efforts"]
            effort = req.effort or models[model]["default_effort"]
            if effort is not None and effort not in efforts:
                raise EngineError("invalid_argument",
                                  f"effort must be one of {', '.join(efforts) or 'none for this model'}",
                                  field="effort", valid=efforts)
            if team_folder:
                # every check that can refuse the job is done: open the team now, so its label names the folder
                if placement.team_id is None and placement.new_team_key is not None:
                    team_id = await self.db(self.store.open_team, caller.principal, placement.new_team_key, now)
                    placement = Placement(team_id)
                assert placement.team_id is not None
                cwd = await self._team_folder(placement.team_id)
            for other in await self.db(self.store.sessions_using_cwd, cwd, None):
                warnings.append(f"session {other['name']} ({other['id']}) also works in {cwd}")
            new_session = {"id": f"ses_{secrets.token_hex(8)}", "principal": caller.principal, "name": name,
                           "runtime": runtime_name, "model": model, "effort": effort, "cwd": cwd,
                           "vendor_id": None, "root_job": starter["root_job"] if starter else None,
                           "caller_label": req.caller_label, "archived": 0, "last_activity": now,
                           "created_at": now}
            session = new_session
        runtime = session["runtime"]
        if runtime not in self.runtimes:
            raise EngineError("disabled_runtime", f"{runtime} is not configured", runtime=runtime,
                              reason="disabled in configuration")
        if new_session is None:
            entry, _ = await self.runtime_entry(runtime)
            self._usable(runtime, entry)
        peer = starter is not None or started_by is not None
        chain_root = starter["root_job"] if starter is not None else root_job
        if check_limits:
            await self.rules.check_limits(placement.team_id, peer=peer, root_job=chain_root if peer else None)
        job_timeout = self.limit("job_timeout_s")
        timeout_s = min(int(req.timeout_s or job_timeout), job_timeout)
        job_id = f"job_{secrets.token_hex(8)}"
        if starter is not None:
            root, starter_id, budget = starter["root_job"], starter["id"], None
        elif started_by is not None:
            root, starter_id, budget = root_job or job_id, started_by, None
        else:
            chain = self.limit("chain_budget_s")
            root, starter_id = job_id, None
            budget = min(int(budget_s or req.budget_s or chain), chain)
        job: dict[str, Any] = {"id": job_id, "session": session["id"], "principal": caller.principal,
                               "text": req.text, "state": "queued", "questions": [], "root_job": root,
                               "started_by": starter_id, "timeout_s": timeout_s, "budget_s": budget,
                               "usage": {}, "created_at": now}
        if placement.team_id is not None:
            job["team_id"] = placement.team_id
        hook = req.in_transaction
        await self.db(self.store.create_job, job, session=new_session, new_team_key=placement.new_team_key,
                      hook=(lambda conn: hook(conn, job_id)) if hook is not None else None)
        await self.db(self.store.add_event, job_id, "user_message", {"text": req.text}, now)
        label = await self.rules.job_label(job) or ""
        team = await self.rules.team_label(job.get("team_id")) or ""
        if starter is not None:
            await self.db(self.store.add_event, starter["id"], "peer", {"peer_job": job_id, "label": label}, now)
            await self.db(self.store.audit, correlation_id=caller.correlation_id, actor="worker", action="peer",
                          outcome="ok", principal=caller.principal, job=starter["id"], root_job=root,
                          target=job_id, detail={"label": label, "runtime": runtime})
        self.wake.set()
        return Receipt(job=job_id, session=session["id"], name=str(session["name"]), cwd=str(session["cwd"]),
                       state="queued", label=label, team=team, team_opened=opened, warnings=warnings)

    async def _session_cwd(self, job: dict[str, Any] | None) -> str | None:
        if job is None:
            return None
        session = await self._session_row(job["session"])
        return str(session["cwd"]) if session else None

    # ---- wait, status, stop, reply ------------------------------------------------------------

    async def wait(self, caller: Caller, *, jobs: list[str] | None = None, team: str | None = None,
                   timeout_s: int = 60, mode: Literal["all", "any"] = "all") -> dict[str, Any]:
        _exactly_one(jobs, team, ("jobs", "team"))
        if not isinstance(timeout_s, int) or isinstance(timeout_s, bool) or not 1 <= timeout_s <= WAIT_MAX_S:
            raise EngineError("invalid_argument", f"timeout_s must be 1 to {WAIT_MAX_S}", field="timeout_s")
        if mode not in ("all", "any"):
            raise EngineError("invalid_argument", "mode must be all or any", field="mode")
        team_id = None
        handles: list[str] = []
        if team:
            team_id = await self.rules.team(caller, team)
        else:
            handles = list(dict.fromkeys(str(j) for j in jobs or []))
            if not 1 <= len(handles) <= MAX_WAIT_JOBS:
                raise EngineError("invalid_argument", f"jobs takes 1 to {MAX_WAIT_JOBS} handles", field="jobs")
            for job_id in handles:
                await self.rules.job(caller, job_id)
        finished, running, timed_out = await self.rules.wait(jobs=handles, team_id=team_id,
                                                              timeout_s=float(timeout_s), mode=mode)
        return {"finished": [await self.record(j) for j in finished], "running": running, "timed_out": timed_out}

    async def status(self, caller: Caller, *, job: str | None = None, team: str | None = None) -> dict[str, Any]:
        if job and team:
            raise EngineError("invalid_argument", "give at most one of job or team", field="team")
        if job:
            return await self.record(await self.rules.job(caller, job))
        if team:
            return await self.rules.team_form(await self.rules.team(caller, team), self._session_row)
        if caller.kind == "worker":
            if caller.team is None:
                raise EngineError("not_found", "this worker has no team", handle=caller.job or "")
            return await self.rules.team_form(caller.team, self._session_row)
        return await self.rules.overview(caller.key_id or "", self._session_row)

    async def stop(self, caller: Caller, *, job: str | None = None, team: str | None = None) -> dict[str, Any]:
        _exactly_one(job, team, ("job", "team"))
        if team:
            if caller.kind == "worker":
                raise EngineError("not_found", "a worker cannot stop a team", handle=team)
            team_id = await self.rules.team(caller, team)
            targets = [j for j in await self.db(self.store.jobs_of_team, team_id) if j["state"] in ACTIVE]
        else:
            row = await self.rules.job(caller, str(job))
            if caller.kind == "worker" and row.get("started_by") != caller.job:
                raise EngineError("not_found", f"no peer {job} that this worker started", handle=row["id"])
            if row["state"] in FINAL_STATES:
                raise EngineError("no_running_job", f"job {row['id']} is already {row['state']}")
            targets = [row]
        dropped = [j["id"] for j in targets if j["state"] == "queued" and j["id"] not in self.runs]
        interrupted = [j["id"] for j in targets if j["id"] not in dropped]
        await asyncio.gather(*(self._interrupt_job(j["id"], "interrupted") for j in targets))
        return {"method": "stop", "interrupted": interrupted, "dropped": dropped}

    async def reply(self, caller: Caller, text: str, *, job: str | None = None,
                    session: str | None = None) -> dict[str, Any]:
        _exactly_one(job, session, ("job", "session"))
        await self._refuse_when_paused()
        if job:
            row = await self.rules.job(caller, job)
            target = await self._session_row(row["session"])
            if target is None:
                raise EngineError("not_found", f"no session for job {row['id']}", handle=row["id"])
        else:
            target = await self._session(caller, str(session))
        starter = await self._starter(caller)
        if starter is not None and target["id"] == starter["session"]:
            raise EngineError("invalid_argument", "a worker cannot reply to its own session", field="session")
        run = self._running_of(target["id"])
        runtime = self.runtimes.get(target["runtime"])
        if run is not None and runtime is not None and "steer" in runtime.capabilities:
            try:
                return await self._steer(target, run, text)
            except EngineError as failure:
                if failure.code not in ("no_running_job", "unsupported"):
                    raise
        session_team = await self.db(self.store.session_team, target["id"])
        placement = await self.rules.place(caller, team=None, session_team=session_team)
        receipt = await self._create(caller, SubmitRequest(text=text, session=target["id"]), target, placement,
                                     starter)
        return {**receipt_dict(receipt), "method": "assign"}

    # ---- steer, interrupt, stop_chain, answer --------------------------------------------------

    async def steer(self, caller: Caller, session: str, text: str) -> dict[str, Any]:
        await self._refuse_when_paused()
        row = await self._session(caller, session)
        run = self._running_of(row["id"])
        if run is None:
            raise EngineError("no_running_job", f"session {row['name']} has no running job")
        return await self._steer(row, run, text)

    async def _steer(self, session: dict[str, Any], run: Run, text: str) -> dict[str, Any]:
        runtime = self.runtimes[session["runtime"]]
        advice = "Send the text as a follow-up; it queues behind the running turn."
        if "steer" not in runtime.capabilities:
            raise EngineError("unsupported", unsupported_advice(runtime.name, "steer"), runtime=runtime.name,
                              operation="steer", advice=advice)
        try:
            await asyncio.wait_for(run.started.wait(), 15)
        except TimeoutError as exc:
            raise EngineError("no_running_job", "the turn has not started yet") from exc
        if run.handle is None:
            raise EngineError("no_running_job", f"session {session['name']} has no running job")
        try:
            await run.handle.steer(text)
        except UnsupportedOperation as exc:
            raise EngineError("unsupported", str(exc), runtime=runtime.name, operation="steer",
                              advice=advice) from exc
        except AdapterError as exc:
            raise EngineError("no_running_job", str(exc)) from exc
        await self.db(self.store.add_event, run.job, "user_message", {"text": text, "steered": True})
        return {"job": run.job, "method": "steer"}

    async def interrupt(self, caller: Caller, session: str, *, cascade: bool = True) -> dict[str, Any]:
        row = await self._session(caller, session)
        run = self._running_of(row["id"])
        if run is None:
            raise EngineError("no_running_job", f"session {row['name']} has no running job")
        targets = [run.job]
        if cascade:
            targets += [d["id"] for d in await self.db(self.store.descendants, run.job) if d["state"] in ACTIVE]
        await asyncio.gather(*(self._interrupt_job(j, "interrupted") for j in targets))
        return {"job": run.job, "method": "interrupt", "interrupted": targets}

    async def stop_chain(self, caller: Caller, job: str) -> list[str]:
        """`tasks/cancel`: stop the client job and every running peer of its chain; other jobs keep running."""
        row = await self.rules.job(caller, job)
        if row["state"] not in ACTIVE:
            return []
        chain = [] if row.get("started_by") else await self.db(self.store.tree_jobs, row["id"])
        targets = [row["id"]] + [d["id"] for d in chain if d["id"] != row["id"] and d["state"] in ACTIVE]
        for target in targets:
            asyncio.get_running_loop().create_task(self._interrupt_job(target, "cancelled"))
        return targets

    async def answer(self, caller: Caller, job: str, answers: Mapping[str, str]) -> Receipt:
        """`tasks/update`: one follow-up in the job's session whose text lists each question with its answer."""
        await self._refuse_when_paused()
        row = await self.rules.job(caller, job)
        if row["state"] != "needs_input":
            raise EngineError("invalid_argument", f"job {job} is {row['state']}, not needs_input", field="job")
        lines = ["Answers from the lead:"]
        for question in row.get("questions") or []:
            if question in answers:
                lines.append(f"- Question: {question}\n  Answer: {answers[question]}")
        session = await self._session_row(row["session"])
        if session is None:
            raise EngineError("not_found", f"no session for job {job}", handle=job)
        placement = Placement(row.get("team_id"))
        req = SubmitRequest(text="\n".join(lines), session=session["id"], timeout_s=row["timeout_s"])
        if row.get("started_by"):
            return await self._create(caller, req, session, placement, None, root_job=row["root_job"],
                                      started_by=row["started_by"], check_limits=False)
        return await self._create(caller, req, session, placement, None, budget_s=row.get("budget_s"),
                                  check_limits=False)

    async def _interrupt_job(self, job_id: str, reason: str) -> None:
        run = self.runs.get(job_id)
        if run is None:
            job = await self.db(self.store.job, job_id)
            if job and job["state"] == "queued":
                await self._finalize(job_id, "interrupted", None, ("interrupted", _reason_text(reason)), {})
            return
        if run.reason is None:
            run.reason = reason
        if run.handle is not None:
            try:
                await asyncio.wait_for(run.handle.interrupt(), INTERRUPT_WAIT_S)
            except Exception:  # noqa: BLE001
                log.exception("interrupt of %s failed", job_id)
        if run.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(run.task), INTERRUPT_WAIT_S)
            except (TimeoutError, asyncio.CancelledError):
                pass

    # ---- reads --------------------------------------------------------------------------------

    async def result(self, caller: Caller, *, job: str | None = None, session: str | None = None) -> dict[str, Any]:
        _exactly_one(job, session, ("job", "session"))
        if job:
            return await self.record(await self.rules.job(caller, job, read=True))
        row = await self._session(caller, str(session), read=True)
        jobs = await self.db(self.store.jobs_of_session, row["id"])
        if not jobs:
            raise EngineError("not_found", "the session has no jobs", handle=str(session))
        record = await self.record(jobs[-1], row)
        record["jobs"] = [j["id"] for j in jobs]
        return record

    async def sessions(self, caller: Caller, *, all: bool = False, archived: bool = False,  # noqa: A002
                       cwd: str | None = None) -> list[dict[str, Any]]:
        if all and not caller.admin:
            raise EngineError("invalid_argument", "all needs scope admin", field="all")
        rows = await self.db(self.store.sessions, None if all else caller.principal, archived)
        if cwd:
            prefix = os.path.realpath(cwd)
            rows = [r for r in rows if _under(r["cwd"], prefix)]
        out = []
        for row in rows:
            jobs = await self.db(self.store.jobs_of_session, row["id"])
            if caller.scope == "team" or caller.kind == "worker":
                team_id = jobs[-1].get("team_id") if jobs else None
                if not await self.rules.in_scope(caller, team_id, row["principal"]):
                    continue
            unfinished = [j for j in jobs if j["state"] in ACTIVE]
            latest = jobs[-1] if jobs else None
            if row["archived"]:
                state = "archived"
            elif unfinished:
                state = unfinished[0]["state"]
            elif latest and latest["state"] == "needs_input":
                state = "needs_input"
            else:
                state = "idle"
            last_message = None
            if latest:
                run = self.runs.get(latest["id"])
                last_message = (run.latest_message if run else None) or latest.get("answer")
            out.append({"id": row["id"], "name": row["name"], "runtime": row["runtime"], "model": row["model"],
                        "effort": row["effort"], "cwd": row["cwd"], "state": state, "last_message": last_message,
                        "last_activity": iso(row["last_activity"]), "caller_label": row["caller_label"],
                        "root_job": row["root_job"] or (jobs[0]["root_job"] if jobs else None),
                        "archived": bool(row["archived"]), "principal": row["principal"],
                        "unfinished_jobs": [{"id": j["id"], "state": j["state"],
                                             "started_at": iso(j.get("started_at")),
                                             "seconds_since_last_event": round(max(0.0, self.now() - float(
                                                 j.get("last_runtime_event_at") or j.get("started_at")
                                                 or j["created_at"])), 1)} for j in unfinished]})
        return out

    async def transcript(self, caller: Caller, session: str, *, since: int | None = None, limit: int = 50,
                         job: str | None = None) -> dict[str, Any]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= TRANSCRIPT_MAX:
            raise EngineError("invalid_argument", f"limit must be 1 to {TRANSCRIPT_MAX}", field="limit")
        row = await self._session(caller, session, read=True)
        rows, more = await self.db(self.store.events, row["id"], since=since, limit=limit, job=job)
        events = []
        for event in rows:
            data: dict[str, Any] = event["data"] if isinstance(event.get("data"), dict) else {}
            events.append(redact({**data, "id": event["id"], "job": event["job"], "time": iso(event["time"]),
                                  "kind": event["kind"]}))
        next_id = rows[-1]["id"] if rows else (since or 0)
        return {"events": events, "next": next_id, "more": more}

    async def chain(self, caller: Caller, job: str) -> dict[str, Any]:
        """The peer chain `job` belongs to: every job with the same chain client job (`root_job`)."""
        row = await self.rules.job(caller, job, read=True)
        root = str(row["root_job"])
        jobs = []
        rows = await self.db(self.store.tree_jobs, root)
        for item in rows:
            session = await self._session_row(item["session"]) or {}
            starter = await self.rules.starter(item)
            jobs.append({"job": item["id"], "label": await self.rules.job_label(item), "session": item["session"],
                         "name": session.get("name"), "runtime": session.get("runtime"), "state": item["state"],
                         "started_by": starter["label"] if starter else None, "parent_job": item.get("started_by"),
                         "cwd": session.get("cwd")})
        root_row = next((r for r in rows if r["id"] == root), row)
        return {"root_job": root, "team": await self.rules.team_label(root_row.get("team_id")), "jobs": jobs,
                "remaining": await self.rules.remaining(root_row.get("team_id"), root)}

    # ---- archive, delete, prune ---------------------------------------------------------------

    async def _idle(self, session: dict[str, Any]) -> None:
        jobs = await self.db(self.store.jobs_of_session, session["id"])
        if any(j["state"] in ACTIVE for j in jobs):
            raise EngineError("conflict", f"session {session['name']} has running or queued jobs",
                              reason="session busy")

    async def _vendor_op(self, session: dict[str, Any], op: str) -> str | None:
        runtime = self.runtimes.get(session["runtime"])
        capability = "archive" if op in ("archive", "unarchive") else "delete"
        if runtime is None or capability not in runtime.capabilities:
            return unsupported_advice(session["runtime"], op)
        if not session.get("vendor_id"):
            return None
        try:
            await getattr(runtime, op)(session["vendor_id"])
        except Exception as exc:  # noqa: BLE001
            return f"{session['runtime']}: the vendor session was not changed ({exc})"
        return None

    async def archive(self, caller: Caller, session: str, *, restore: bool = False) -> dict[str, Any]:
        await self._refuse_when_paused()
        row = await self._session(caller, session)
        if restore:
            warning = await self._vendor_op(row, "unarchive")
            await self.db(self.store.update, "sessions", row["id"], archived=0, last_activity=self.now())
        else:
            await self._idle(row)
            warning = await self._vendor_op(row, "archive")
            await self.db(self.store.update, "sessions", row["id"], archived=1)
        out: dict[str, Any] = {"session": row["id"], "method": "unarchive" if restore else "archive"}
        if warning:
            out["warning"] = warning
        return out

    async def delete(self, caller: Caller, session: str) -> dict[str, Any]:
        await self._refuse_when_paused()
        row = await self._session(caller, session)
        await self._idle(row)
        warning = await self._vendor_op(row, "delete")
        await self.db(self.store.delete_session, row["id"])
        out: dict[str, Any] = {"session": row["id"], "method": "delete"}
        if warning:
            out["warning"] = warning
        return out

    async def prune(self, caller: Caller, older_than_h: float = 24) -> dict[str, Any]:
        await self._refuse_when_paused()
        cutoff = self.now() - float(older_than_h) * 3600
        archived: list[str] = []
        for session in await self.db(self.store.sessions, caller.principal, False):
            jobs = await self.db(self.store.jobs_of_session, session["id"])
            if any(j["state"] in ACTIVE for j in jobs):
                continue
            if session["last_activity"] < cutoff:
                await self.db(self.store.update, "sessions", session["id"], archived=1)
                archived.append(session["id"])
        stopped, warnings = await self._stop_leftover_groups(caller.principal)
        return {"archived": archived, "stopped_process_groups": stopped, "warnings": warnings}

    async def _stop_leftover_groups(self, principal: str) -> tuple[list[int], list[str]]:
        """Stop process groups recorded during this boot on the principal's finished jobs (contract 0203, prune).

        The store returns only groups whose recorded boot id equals the current one, so a pgid that a reboot
        reused is never signalled. A group confirmed gone, before or after `kill_group`, has its pgid cleared.
        """
        running_groups = {r.handle.pgid for r in self.runs.values() if r.handle is not None}
        groups: dict[int, list[str]] = {}
        for job in await self.db(self.store.finished_jobs_with_pgid, principal):
            pgid = self.store.recorded_group(job)
            if pgid is not None and pgid not in running_groups:
                groups.setdefault(pgid, []).append(job["id"])
        warnings: list[str] = []
        live: list[int] = []
        for pgid, jobs in groups.items():
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                for job_id in jobs:
                    await self.db(self.store.clear_pgid, job_id)
                continue
            except PermissionError as exc:
                warnings.append(f"process group {pgid}: {exc}")
                continue
            live.append(pgid)
        await asyncio.gather(*(kill_group(pgid) for pgid in live))
        for pgid in live:
            if group_alive(pgid):
                warnings.append(f"process group {pgid}: still running after SIGKILL")
                continue
            for job_id in groups[pgid]:
                await self.db(self.store.clear_pgid, job_id)
        return live, warnings

    # ---- scheduler and runs -------------------------------------------------------------------

    async def _scheduler(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), 1.0)
            except TimeoutError:
                pass
            self.wake.clear()
            try:
                if self.stopping or await self._read_paused():
                    continue
                queued = await self.db(self.store.jobs_in_state, "queued")
                busy = {r.session for r in self.runs.values()}
                gates: dict[str, tuple[str, str]] = {}
                for job in queued:
                    if len(self.runs) >= self.limit("max_running"):
                        break
                    if job["session"] in busy or job["id"] in self.runs:
                        continue
                    runtime = await self._runtime_of(job["session"])
                    if runtime in self.runtimes:
                        if runtime not in gates:
                            gates[runtime] = await self._gate(runtime)
                        gate, reason = gates[runtime]
                        if gate == "hold":
                            continue
                        if gate == "fail":
                            await self._finalize(job["id"], "failed", None, ("contract_failed", reason), {})
                            continue
                    busy.add(job["session"])
                    await self._launch(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("scheduler pass failed")

    async def _launch(self, job: dict[str, Any]) -> None:
        session = await self.db(self.store.session, job["session"])
        if session is None:
            return
        now = self.now()
        deadline = now + int(job["timeout_s"])
        if job.get("started_by"):
            chain_deadline = await self.rules.chain_deadline(job["root_job"])
            if chain_deadline is not None:
                deadline = min(deadline, chain_deadline)
        await self.db(self.store.update_job, job["id"], state="running", started_at=now, deadline_at=deadline,
                      last_runtime_event_at=now)
        run = Run(job=job["id"], session=session["id"], runtime=session["runtime"])
        self.runs[job["id"]] = run
        run.task = asyncio.get_running_loop().create_task(self._run(run, job, session, deadline))

    async def _peers_on(self, job: dict[str, Any]) -> bool:
        """Peers are on when `[peers].enabled` is true and the key that opened the job's team has `peers` 1."""
        if not self.settings.peers_enabled or job.get("team_id") is None:
            return False
        team = await self.db(self.store.team, job["team_id"])
        return bool(team and team.get("key_peers"))

    async def _run(self, run: Run, job: dict[str, Any], session: dict[str, Any], deadline: float) -> None:
        runtime = self.runtimes[session["runtime"]]
        token = None
        mcp = None
        state, answer, error = "failed", None, None
        usage: dict[str, Any] = {}
        watcher: asyncio.Task[None] | None = None
        try:
            if await self._peers_on(job):
                # Contract 0401, Capability tokens: one token for every job with peers on, client job and peer
                # alike. Only an adapter with `delegate` can hand its worker the gateway entry.
                token = await self.db(self.mint, self.store, job=job["id"], principal=job["principal"],
                                      root_job=job["root_job"], expires_at=deadline)
                if "delegate" in runtime.capabilities:
                    mcp = McpServerEntry(GATEWAY_ENTRY, self.settings.mcp_url, CAP_TOKEN_VAR)
            if hasattr(runtime, "user_entries"):
                # Contract 0607 v6, Process launch: the user's own Codex gateway entries stay off in the worker;
                # the adapter disables only the names its user's Codex configuration holds.
                runtime.user_entries = tuple(await self.db(self.store.registration_names, "codex"))
            instructions = worker_instructions(
                "background" in runtime.capabilities, mcp is not None,
                limits={k: self.limit(k) for k in TEAM_LIMITS}, label=await self.rules.job_label(job),
                team=await self.rules.team_label(job.get("team_id")),
                runtimes=[name for name, config in self.settings.runtimes.items()
                          if config.enabled and not config.missing],
                team_folder=is_team_dir(self.workspace_root, str(session["cwd"])))
            spec = JobSpec(job_id=job["id"], session_id=session["id"],
                           vendor_session_id=session.get("vendor_id") if "resume" in runtime.capabilities else None,
                           cwd=session["cwd"], text=job["text"], instructions=instructions, model=session["model"],
                           effort=session.get("effort"), mcp=mcp,
                           env={CAP_TOKEN_VAR: token} if token and mcp else {})
            watcher = asyncio.get_running_loop().create_task(self._watch_deadline(run, deadline))
            handle = await runtime.start(spec)
            run.handle = handle
            run.started.set()
            await self.db(self.store.record_pgid, job["id"], handle.pgid)
            if handle.vendor_session_id and handle.vendor_session_id != session.get("vendor_id"):
                await self.db(self.store.update, "sessions", session["id"], vendor_id=handle.vendor_session_id)
            if run.reason is not None:
                await handle.interrupt()
            consumer = asyncio.get_running_loop().create_task(self._consume(run, handle))
            try:
                result = await handle.result()
            finally:
                try:
                    await asyncio.wait_for(consumer, 5)
                except (TimeoutError, asyncio.CancelledError):
                    consumer.cancel()
            usage = dict(result.usage)
            if result.status == "interrupted" or run.reason is not None:
                state = "interrupted"
                answer = result.answer or None
                code = "timeout" if run.reason == "timeout" else "interrupted"
                error = (code, _reason_text(run.reason or "interrupted"))
            else:
                answer = result.answer
                questions = parse_questions(answer)
                state = "needs_input" if questions is not None else "done"
                usage["questions"] = questions or []
        except AdapterError as exc:
            if run.reason is not None:
                state, error = "interrupted", ("timeout" if run.reason == "timeout" else "interrupted",
                                               _reason_text(run.reason))
            else:
                state, error = "failed", (exc.code, str(redact(str(exc))) or exc.code)
        except asyncio.CancelledError:
            state, error = "interrupted", ("interrupted", "the gateway stopped")
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("job %s failed in the gateway", job["id"])
            state, error = "failed", ("runtime_failed", str(redact(str(exc))) or type(exc).__name__)
        finally:
            run.started.set()
            if watcher is not None:
                watcher.cancel()
            questions = usage.pop("questions", []) if isinstance(usage, dict) else []
            await asyncio.shield(self._finalize(job["id"], state, answer, error, usage, questions=questions))
            self.runs.pop(job["id"], None)
            self.wake.set()

    async def _consume(self, run: Run, handle: RunHandle) -> None:
        async for event in handle.events():
            now = self.now()
            kind = event.get("kind")
            if kind == "activity":
                if now - run.last_touch >= 1.0:
                    run.last_touch = now
                    await self.db(self.store.update_job, run.job, last_runtime_event_at=now)
                continue
            if kind == "agent_message" and event.get("text"):
                run.latest_message = str(event["text"])[:2000]
            data = {k: v for k, v in event.items() if k != "kind"}
            await self.db(self.store.add_event, run.job, str(kind), data, now)
            run.last_touch = now
            await self.db(self.store.update_job, run.job, last_runtime_event_at=now)
            if kind == "permission":
                await self.db(self.store.audit, correlation_id=run.job, actor="gateway", action="permission",
                              outcome=str(event.get("decision")), job=run.job,
                              target=str(event.get("command") or event.get("path") or event.get("tool") or ""),
                              detail=data)

    async def _watch_deadline(self, run: Run, deadline: float) -> None:
        while True:
            await asyncio.sleep(0.5)
            if self.now() >= deadline:
                asyncio.get_running_loop().create_task(self._interrupt_job(run.job, "timeout"))
                return

    async def _finalize(self, job_id: str, state: str, answer: str | None, error: tuple[str, str] | None,
                        usage: dict[str, Any], *, questions: list[str] | None = None) -> None:
        now = self.now()
        job = await self.db(self.store.job, job_id)
        if job is None or job["state"] in FINAL_STATES:
            return
        fields: dict[str, Any] = {"state": state, "finished_at": now, "answer": answer,
                                  "questions": questions or [], "usage": usage}
        if error is not None:
            fields["error_code"], fields["error_message"] = error
        await self.db(self.store.update_job, job_id, **fields)
        await self.db(self.store.revoke_capabilities, job=job_id)
        await self.db(self.store.update, "sessions", job["session"], last_activity=now)
        job.update(fields)
        await self.db(self.store.audit, correlation_id=job_id, actor="gateway", action="job:state", outcome=state,
                      principal=job["principal"], job=job_id, root_job=job["root_job"], target=job_id,
                      detail={"error": error[0] if error else None})
        await self._notify_final(job)

    async def _notify_final(self, job: dict[str, Any]) -> list[asyncio.Task[None]]:
        """Call `on_final` of every listener in its own task, outside every lock; an error is only logged."""
        if not self.listeners:
            return []
        record = await self.record(job)
        tasks = []
        for listener in self.listeners:
            task = asyncio.get_running_loop().create_task(self._call_listener(listener, record))
            self.listener_tasks.add(task)
            task.add_done_callback(self.listener_tasks.discard)
            tasks.append(task)
        return tasks

    @staticmethod
    async def _call_listener(listener: JobListener, record: dict[str, Any]) -> None:
        try:
            await listener.on_final(record)
        except Exception:  # noqa: BLE001
            log.exception("job listener failed for job %s", record.get("job"))

    # ---- pause and maintenance ----------------------------------------------------------------

    async def _control_poller(self) -> None:
        while True:
            await asyncio.sleep(CONTROL_POLL_S)
            try:
                paused = await self._read_paused()
                if paused and not self._paused:
                    self._paused = True
                    await self._apply_pause()
                self._paused = paused
                for run in list(self.runs.values()):
                    job = await self.db(self.store.job, run.job)
                    if job is None:
                        continue
                    principal = await self.db(self.store.principal, job["principal"])
                    if principal and principal["disabled"] and run.reason is None:
                        await self.db(self.store.revoke_capabilities, principal=job["principal"])
                        asyncio.get_running_loop().create_task(self._interrupt_job(run.job, "interrupted"))
                stopping = {r["runtime"] for r in await self.db(self.store.runtime_checks)
                            if self._activity(r) == "stopping"}
                for run in list(self.runs.values()):
                    if run.runtime in stopping and run.reason is None:
                        asyncio.get_running_loop().create_task(self._interrupt_job(run.job, "updating"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("control poll failed")

    async def _apply_pause(self) -> None:
        log.warning("paused: revoking capability tokens and stopping every job")
        await self.db(self.store.revoke_capabilities)
        for job in await self.db(self.store.jobs_in_state, "queued"):
            if job["id"] not in self.runs:
                await self._finalize(job["id"], "interrupted", None, ("interrupted", "the gateway was paused"), {})
        await asyncio.gather(*(self._interrupt_job(job, "paused") for job in list(self.runs)),
                             return_exceptions=True)
        await self.db(self.store.audit, correlation_id=secrets.token_hex(8), actor="gateway", action="admin:pause",
                      outcome="ok", detail={"applied": True})

    async def _maintenance(self) -> None:
        last_cleanup = 0.0
        last_backup_day = ""
        while True:
            try:
                now = self.now()
                if now - last_cleanup >= 3600:
                    last_cleanup = now
                    await self.db(self.store.cleanup, self.settings.results["ttl_s"],
                                  self.settings.results["audit_retention_days"])
                    await self.clean_team_folders()
                if getattr(self.settings, "daily_check", False):
                    await self._daily_checks(now)
                stamp = iso(now)
                day = stamp[:10] if stamp else ""
                if day != last_backup_day:
                    last_backup_day = day
                    await self.db(self.store.backup)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("maintenance failed")
            await asyncio.sleep(60)


    async def clean_team_folders(self, *, team: str | None = None, force: bool = False,
                                 dry_run: bool = False) -> list[CleanResult]:
        """Remove the folders of teams idle for `[workspaces].idle_days` (see `gw_jobs.workspaces.clean`)."""
        root = self.workspace_root
        if root is None:
            return []
        idle_s = int(getattr(self.settings, "workspace_idle_s", 0))
        async with self.workspace_lock:
            results = await self.db(clean_workspaces, self.store, root, self.now(), idle_s, team=team,
                                    force=force, dry_run=dry_run)
        for result in results:
            if result.removed:
                log.info("removed the folder of idle team %s: %s", result.team, result.path)
                await self.db(self.store.audit, correlation_id=secrets.token_hex(8), actor="gateway",
                              action="workspace:clean", outcome="ok", target=result.team, detail=result.as_dict())
        return results

    async def _daily_checks(self, now: float) -> None:
        """`[runtimes].daily_check`: check each enabled runtime whose last check is a day old or missing."""
        for name in self.enabled_runtimes():
            row = await self.db(self.store.runtime_check, name)
            checked = (row or {}).get("checked_at")
            if name not in self.checks and not self._activity(row) and (
                    checked is None or now - float(checked) >= DAILY_CHECK_S):
                self._start_check(name)


def receipt_dict(receipt: Receipt) -> dict[str, Any]:
    """A receipt as plain JSON data."""
    return {"job": receipt.job, "session": receipt.session, "name": receipt.name, "cwd": receipt.cwd,
            "state": receipt.state, "label": receipt.label, "team": receipt.team,
            "team_opened": receipt.team_opened, "warnings": list(receipt.warnings)}
