"""Team rules of contract 0203: labels, scope, team placement, team limits, and the team forms of `status`.

The engine calls these helpers; they read and write the database only through the store layer (contract 0301).

- Labels: a team is `<client>.<team>`, such as `1.2`; a job is `<team label>/<job>`, such as `1.2/3`.
- Scope `team`: a client key reaches the teams it opened; a worker the one team of its job.
- Scope `principal`: every job of the caller's principal (the full tool set).
- Limits: `peer_jobs_per_hour` (peers only, rolling hour), `concurrent_per_team` (queued plus running, client
  jobs included), and `chain_budget_s` (wall time from the start of the chain's client job).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from gw_store import FINAL_STATES, Store, iso

from gw_jobs.interface import Caller, EngineError

PEER_WINDOW_S = 3600
BUDGET_FLOOR_S = 60
WAIT_POLL_S = 0.25
ACTIVE = ("queued", "running")
LABEL = re.compile(r"^[0-9]+\.[0-9]+$")
SUMMARY_CHARS = 80

Db = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class Placement:
    """Where a new job goes: an existing team, or a new team of `new_team_key`."""

    team_id: int | None
    new_team_key: str | None = None


def summary(text: str | None) -> str:
    """The first 80 characters of the task text on one line (`status` team form)."""
    flat = " ".join(str(text or "").split())
    return flat[:SUMMARY_CHARS]


def updated_at(job: dict[str, Any]) -> float:
    """The newest of the job's timestamps: finished, last runtime event, started, created."""
    stamps = [job.get(k) for k in ("finished_at", "last_runtime_event_at", "started_at", "created_at")]
    return max(float(s) for s in stamps if s is not None)


class TeamRules:
    def __init__(self, store: Store, db: Db, now: Callable[[], float], limit: Callable[[str], int]) -> None:
        self.store = store
        self.db = db
        self.now = now
        self.limit = limit
        self.labels: dict[int, str] = {}       # team id -> label; labels never change

    # ---- labels -------------------------------------------------------------------------------

    async def team_label(self, team_id: int | None) -> str | None:
        if team_id is None:
            return None
        if team_id not in self.labels:
            row = await self.db(self.store.team, team_id)
            if row is None:
                return None
            self.labels[team_id] = str(row["label"])
        return self.labels[team_id]

    async def job_label(self, job: dict[str, Any]) -> str | None:
        team = await self.team_label(job.get("team_id"))
        if team is None or job.get("number") is None:
            return None
        return f"{team}/{job['number']}"

    # ---- scope --------------------------------------------------------------------------------

    async def in_scope(self, caller: Caller, team_id: int | None, principal: str | None = None) -> bool:
        """True when the caller reaches the team (scope `team`) or the principal's job (scope `principal`)."""
        if caller.scope == "principal" and caller.kind == "client":
            return principal is not None and (principal == caller.principal)
        if team_id is None:
            return False
        if caller.kind == "worker":
            return caller.team == team_id
        row = await self.db(self.store.team, team_id)
        return row is not None and caller.key_id is not None and row["key_id"] == caller.key_id

    async def job(self, caller: Caller, job_id: str, *, read: bool = False) -> dict[str, Any]:
        """A job within the caller's reach, else `not_found` (never `forbidden`)."""
        job = await self.db(self.store.job, job_id)
        if job is not None and read and caller.admin and caller.scope == "principal":
            return dict(job)
        if job is None or not await self.in_scope(caller, job.get("team_id"), job.get("principal")):
            raise EngineError("not_found", f"no job {job_id} in your reach", handle=job_id)
        return dict(job)

    async def team(self, caller: Caller, label: str) -> int:
        """The team a label names, within the caller's reach, else `not_found`; a malformed label is invalid."""
        if not LABEL.match(label):
            raise EngineError("invalid_argument", f"team must look like 1.2, not {label}", field="team")
        if caller.kind == "worker":
            if caller.team is None or label != await self.team_label(caller.team):
                raise EngineError("not_found", f"no team {label} in your scope", handle=label)
            return caller.team
        row = await self.db(self.store.team_by_label, caller.key_id or "", label)
        if row is None:
            raise EngineError("not_found", f"no team {label} of this key", handle=label)
        self.labels[int(row["id"])] = label
        return int(row["id"])

    # ---- opening and joining a team -----------------------------------------------------------

    async def place(self, caller: Caller, *, team: str | None, session_team: int | None) -> Placement:
        """Pick the team of a new job (contract 0203, Teams and labels, steps 1 to 4)."""
        if team is not None and not LABEL.match(team):
            raise EngineError("invalid_argument", f"team must look like 1.2, not {team}", field="team")
        if caller.kind == "worker":
            if team is not None and team != await self.team_label(caller.team):
                raise EngineError("invalid_argument", "a worker starts jobs only in its own team", field="team")
            return Placement(caller.team)
        if session_team is not None:
            if team is not None and team != await self.team_label(session_team):
                raise EngineError("invalid_argument", "the session belongs to another team", field="team")
            return Placement(session_team)
        if team is not None:
            return Placement(await self.team(caller, team))
        if caller.key_id is None:
            raise EngineError("invalid_argument", "no client key to open a team with", field="team")
        return Placement(None, caller.key_id)

    # ---- limits -------------------------------------------------------------------------------

    async def chain_deadline(self, root_job: str) -> float | None:
        """Start of the chain's client job plus its `budget_s`; None before it starts."""
        root = await self.db(self.store.job, root_job)
        if root is None or not root.get("started_at") or not root.get("budget_s"):
            return None
        return float(root["started_at"]) + float(root["budget_s"])

    async def check_limits(self, team_id: int | None, *, peer: bool, root_job: str | None) -> None:
        """Refuse with `limit_exceeded` when the new job would pass a team or chain limit."""
        if team_id is None:
            return
        if peer:
            started = await self.db(self.store.peers_since, team_id, self.now() - PEER_WINDOW_S)
            if started + 1 > self.limit("peer_jobs_per_hour"):
                raise EngineError("limit_exceeded", "this team started its peer jobs for this hour",
                                  limit="peer_jobs_per_hour", value=started + 1, max=self.limit("peer_jobs_per_hour"))
        active = await self.db(self.store.active_in_team, team_id)
        if active + 1 > self.limit("concurrent_per_team"):
            raise EngineError("limit_exceeded", "too many queued or running jobs in this team",
                              limit="concurrent_per_team", value=active + 1, max=self.limit("concurrent_per_team"))
        if peer and root_job:
            deadline = await self.chain_deadline(root_job)
            if deadline is not None and deadline - self.now() < BUDGET_FLOOR_S:
                raise EngineError("limit_exceeded", "less than 60 seconds of the chain budget remain",
                                  limit="budget", value=int(max(0, deadline - self.now())), max=BUDGET_FLOOR_S)

    async def remaining(self, team_id: int | None, root_job: str) -> dict[str, Any]:
        """What is left of the team limits, for `chain`."""
        deadline = await self.chain_deadline(root_job)
        out: dict[str, Any] = {"peer_jobs_this_hour": None, "concurrent": None,
                               "budget_s": int(max(0, deadline - self.now())) if deadline else None}
        if team_id is not None:
            started = await self.db(self.store.peers_since, team_id, self.now() - PEER_WINDOW_S)
            active = await self.db(self.store.active_in_team, team_id)
            out["peer_jobs_this_hour"] = max(0, self.limit("peer_jobs_per_hour") - started)
            out["concurrent"] = max(0, self.limit("concurrent_per_team") - active)
        return out

    # ---- reads --------------------------------------------------------------------------------

    async def starter(self, job: dict[str, Any]) -> dict[str, Any] | None:
        """`{"job", "label"}` of the job that started this peer; None for a client job."""
        if not job.get("started_by"):
            return None
        starter = await self.db(self.store.job, job["started_by"])
        return {"job": job["started_by"], "label": await self.job_label(starter) if starter else None}

    async def peer_jobs(self, job_id: str, runtime_of: Callable[[str], Awaitable[str | None]]
                        ) -> list[dict[str, Any]]:
        """The peers this job started, with label, runtime, and state."""
        return [{"job": p["id"], "label": await self.job_label(p), "runtime": await runtime_of(p["session"]),
                 "state": p["state"]} for p in await self.db(self.store.started_by, job_id)]

    async def team_entry(self, job: dict[str, Any], session: dict[str, Any] | None) -> dict[str, Any]:
        """One job in the team form of `status`, with a short task `summary` and the last update time."""
        starter = await self.starter(job)
        return {"job": job["id"], "label": await self.job_label(job), "session": job["session"],
                "name": (session or {}).get("name"), "runtime": (session or {}).get("runtime"),
                "state": job["state"], "started_by": starter["label"] if starter else None,
                "summary": summary(job.get("text")), "created_at": iso(job["created_at"]),
                "updated_at": iso(updated_at(job))}

    async def team_form(self, team_id: int, sessions: Callable[[str], Awaitable[dict[str, Any] | None]]
                        ) -> dict[str, Any]:
        jobs = await self.db(self.store.jobs_of_team, team_id)
        return {"team": await self.team_label(team_id),
                "jobs": [await self.team_entry(j, await sessions(j["session"])) for j in jobs]}

    async def overview(self, key_id: str, sessions: Callable[[str], Awaitable[dict[str, Any] | None]]
                       ) -> dict[str, Any]:
        """`status` with no argument from a client: the key's teams, newest first, at most 50."""
        out = []
        for row in await self.db(self.store.teams_of_key, key_id, 50):
            self.labels[int(row["id"])] = str(row["label"])
            jobs = await self.db(self.store.jobs_of_team, int(row["id"]))
            runtimes: list[str] = []
            states: dict[str, int] = {}
            for job in jobs:
                session = await sessions(job["session"])
                runtime = (session or {}).get("runtime")
                if runtime and runtime not in runtimes:
                    runtimes.append(runtime)
                states[job["state"]] = states.get(job["state"], 0) + 1
            active = [await self.team_entry(j, await sessions(j["session"])) for j in jobs if j["state"] in ACTIVE]
            out.append({"team": row["label"], "created_at": iso(row["created_at"]), "runtimes": runtimes,
                        "states": states, "jobs": active})
        return {"teams": out}

    async def wait(self, *, jobs: Sequence[str] | None, team_id: int | None, timeout_s: float, mode: str
                   ) -> tuple[list[dict[str, Any]], list[str], bool]:
        """Block until the jobs (or every job of the team, new ones included) are final, or time runs out.

        Returns (finished job rows, running handles, timed_out). Reads only; never holds the writer.
        """
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout_s
        while True:
            if team_id is not None:
                rows = await self.db(self.store.jobs_of_team, team_id)
            else:
                rows = [r for r in [await self.db(self.store.job, j) for j in jobs or []] if r is not None]
            finished = [r for r in rows if r["state"] in FINAL_STATES]
            running = [r["id"] for r in rows if r["state"] not in FINAL_STATES]
            if not running or (mode == "any" and finished):
                return finished, running, False
            if loop.time() >= end:
                return finished, running, True
            await asyncio.sleep(min(WAIT_POLL_S, max(0.0, end - loop.time())))
