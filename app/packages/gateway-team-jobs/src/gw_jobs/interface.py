"""The `JobEngine` interface of contract 0203 version 1, section Interface, with its data types and error.

The tool face (contract 0602) and `gw-admin` call the engine only through these names. Every method that
takes a `Caller` applies the scope rules first, raises `EngineError` for a business failure, and returns plain
JSON data.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

JobState = Literal["queued", "running", "done", "needs_input", "failed", "interrupted"]
FINAL_STATES: frozenset[JobState] = frozenset({"done", "needs_input", "failed", "interrupted"})


@dataclass(frozen=True)
class Caller:
    principal: str
    kind: Literal["client", "worker"]
    scope: Literal["team", "principal"]   # "team" for the simple tool set and every worker; "principal" for the full set
    admin: bool                           # key scope "admin"
    key_id: str | None                    # client key
    job: str | None                       # worker: the job its capability token belongs to
    team: int | None                      # worker: teams.id of that job
    correlation_id: str


@dataclass(frozen=True)
class SubmitRequest:
    text: str
    runtime: str | None = None            # None: the default runtime
    session: str | None = None            # id or name; a follow-up when set
    name: str | None = None
    cwd: str | None = None
    model: str | None = None
    effort: str | None = None
    team: str | None = None               # team label such as "1.2"
    timeout_s: int | None = None
    budget_s: int | None = None           # full set only; the chain budget of a client job
    caller_label: str | None = None
    # Runs inside the transaction that inserts the job, with the new job id; the tool face inserts its task row here.
    in_transaction: Callable[[Any, str], None] | None = None


@dataclass(frozen=True)
class Receipt:
    job: str
    session: str
    name: str
    cwd: str
    state: JobState
    label: str
    team: str
    team_opened: bool                     # True when this call opened the team
    warnings: list[str] = field(default_factory=list)


class JobListener(Protocol):
    async def on_final(self, record: Mapping[str, Any]) -> None: ...   # called once per job, after the final state is stored


class JobEngine(Protocol):
    async def start(self) -> None: ...                     # restart recovery, then the scheduler
    async def close(self) -> None: ...                     # SIGTERM path, see "Kill switch"
    def subscribe(self, listener: JobListener) -> None: ...

    async def submit(self, caller: Caller, req: SubmitRequest) -> Receipt: ...
    async def wait(self, caller: Caller, *, jobs: list[str] | None = None, team: str | None = None,
                   timeout_s: int = 100, mode: Literal["all", "any"] = "all") -> dict[str, Any]: ...
    async def status(self, caller: Caller, *, job: str | None = None, team: str | None = None) -> dict[str, Any]: ...
    async def stop(self, caller: Caller, *, job: str | None = None, team: str | None = None) -> dict[str, Any]: ...
    async def reply(self, caller: Caller, text: str, *, job: str | None = None,
                    session: str | None = None) -> dict[str, Any]: ...
    async def steer(self, caller: Caller, session: str, text: str) -> dict[str, Any]: ...
    async def interrupt(self, caller: Caller, session: str, *, cascade: bool = True) -> dict[str, Any]: ...
    async def stop_chain(self, caller: Caller, job: str) -> list[str]: ...           # tasks/cancel
    async def answer(self, caller: Caller, job: str, answers: Mapping[str, str]) -> Receipt: ...   # tasks/update
    async def result(self, caller: Caller, *, job: str | None = None, session: str | None = None) -> dict[str, Any]: ...
    async def sessions(self, caller: Caller, *, all: bool = False, archived: bool = False,
                       cwd: str | None = None) -> list[dict[str, Any]]: ...
    async def transcript(self, caller: Caller, session: str, *, since: int | None = None, limit: int = 50,
                         job: str | None = None) -> dict[str, Any]: ...
    async def archive(self, caller: Caller, session: str, *, restore: bool = False) -> dict[str, Any]: ...
    async def delete(self, caller: Caller, session: str) -> dict[str, Any]: ...
    async def prune(self, caller: Caller, older_than_h: float = 24) -> dict[str, Any]: ...
    async def chain(self, caller: Caller, job: str) -> dict[str, Any]: ...            # the full-set tool peers
    async def team_files_folder(self, caller: Caller, label: str) -> str: ...   # the file channel's folder
    async def catalog(self) -> dict[str, Any]: ...
    async def smoke_run(self, runtime: str, root: str) -> dict[str, Any]: ...
    async def check_runtime(self, runtime: str) -> dict[str, Any]: ...       # contract check, stored (v2)
    async def pause(self) -> None: ...
    async def resume(self) -> None: ...
    @property
    def paused(self) -> bool: ...


class EngineError(Exception):
    """A business failure of the engine; the tool face copies `code` and `fields` into `structuredContent.error`.

    Codes: `invalid_argument`, `not_found`, `conflict`, `cwd_not_allowed`, `no_running_job`, `unsupported`,
    `disabled_runtime`, `runtime_updating`, `limit_exceeded`, `paused` (contract 0203, Errors).
    """

    def __init__(self, code: str, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fields = fields
