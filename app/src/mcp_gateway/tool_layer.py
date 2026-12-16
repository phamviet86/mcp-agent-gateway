"""MCP tool face of contract 0602 version 6: the tools, tasks, receipts, rate limit, audit rows, and Codex message.

`ToolLayer` implements `gw_tooling.front.Backend`, so the MCP front calls only this class. Every job, team, and
session operation goes to the job engine of contract 0203 (`gw_jobs`) through its `JobEngine` interface; this
layer only builds the engine `Caller` from the verified principal, maps tool arguments onto engine calls, turns
an `EngineError` into a tool error, and owns what the engine does not: the `tasks` rows, the per-principal rate
limit, one `tool:<name>` audit row per call, the receipt's `next` and `notification`, and the Codex completion
message, which runs from a `JobListener`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import secrets
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from gw_auth import AuthFailure, Principal
from gw_jobs import Caller, EngineError, JobEngine, Receipt, SubmitRequest, receipt_dict
from gw_store import FINAL_STATES, Store, StoreBusy, iso, redact
from gw_tooling.front import REV_NEW, REV_OLD, CallContext, text_result, tool_error
from gw_tooling.tools import WAIT_DEFAULT_S, ToolDef, build_tools

from mcp_gateway.clock import Clock
from mcp_gateway.files import FileChannel
from mcp_gateway.notifications import NOTIFY_STATES, codex_cli, codex_thread, queue_argv, queue_codex
from mcp_gateway.settings import Settings

log = logging.getLogger("mcp_gateway.tool_layer")
T = TypeVar("T")

CATALOG_TTL_S = 60.0          # how long the disabled-runtime list from `catalog` hides runtime tools
ACTIVE = ("queued", "running")


def _retry_after(window: deque[float], now: float) -> int:
    return max(1, int(60 - (now - window[0])) + 1)


def caller_of(principal: Principal, correlation: str) -> Caller:
    """The engine `Caller`: scope `team` for a simple key and every worker, `principal` for a full key."""
    client = principal.kind == "client"
    return Caller(principal=principal.id, kind="client" if client else "worker",
                  scope="principal" if client and principal.tool_set == "full" else "team",
                  admin=client and "admin" in principal.scopes, key_id=principal.key_id, job=principal.job,
                  team=principal.team, correlation_id=correlation)


def internal_caller(principal: str, correlation: str = "tool-layer") -> Caller:
    """A principal-scope caller for the layer's own reads of a task's job (the task is bound to `principal`)."""
    return Caller(principal=principal, kind="client", scope="principal", admin=False, key_id=None, job=None,
                  team=None, correlation_id=correlation)


def status_for(revision: str, state: str) -> str:
    """Task status of a job state (contract 0602, Task behaviour)."""
    if state in ACTIVE:
        return "working"
    if revision == REV_NEW:
        return "input_required" if state == "needs_input" else "completed"
    if state in ("done", "needs_input"):
        return "completed"
    return "failed"


class ToolLayer:
    """The `Backend` of the MCP front; also the engine's `JobListener` for tasks and the Codex message."""

    def __init__(self, settings: Settings, store: Store, engine: JobEngine, runtime_names: list[str],
                 clock: Clock) -> None:
        self.settings = settings
        self.store = store
        self.engine = engine
        self.clock = clock
        self.files = FileChannel(settings, store, engine, clock)
        self.tools = build_tools(runtime_names, files=settings.files_enabled)
        self.by_name = {t.name: t for t in self.tools}
        self.rate: dict[tuple[str, str], deque[float]] = {}
        self.roots: dict[str, str] = {}                # worker job id -> its chain's client job (audit rows)
        self.notify: dict[str, str] = {}               # job id -> Codex thread id (memory only)
        self.disabled: set[str] = set()                # runtimes `catalog` listed as disabled
        self.disabled_at = float("-inf")
        self.refresh: asyncio.Task[None] | None = None
        self.db_ok = True
        engine.subscribe(self)

    # ---- plumbing ---------------------------------------------------------------------------

    async def db(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        try:
            result = await asyncio.to_thread(fn, *args, **kwargs)
        except StoreBusy:
            raise
        except OSError:
            self.db_ok = False
            raise
        self.db_ok = True
        return result

    def now(self) -> float:
        return self.clock.now()

    def limit(self, name: str) -> int:
        return self.settings.limit(name)

    async def health(self) -> bool:
        try:
            return await self.db(self.store.ping) and self.db_ok
        except Exception:  # noqa: BLE001
            return False

    def keepalive_s(self) -> int:
        return self.settings.keepalive_s

    async def audit_auth_failure(self, failure: AuthFailure, correlation: str, cf_ip: str | None) -> None:
        detail: dict[str, Any] = {"status": failure.status}
        if cf_ip:
            detail["cf_connecting_ip"] = cf_ip
        await self.db(self.store.audit, correlation_id=correlation, actor="client", action="auth:failure",
                      outcome=failure.error or "unauthorized", key_id=failure.key_id, detail=detail)

    # ---- tool registry ------------------------------------------------------------------------

    def tool(self, name: str) -> ToolDef | None:
        return self.by_name.get(name)

    def _note_catalog(self, catalog: Mapping[str, Any]) -> None:
        runtimes = catalog.get("runtimes") or {}
        self.disabled = {name for name, entry in runtimes.items() if entry.get("disabled")}
        self.disabled_at = self.now()

    async def _refresh_catalog(self) -> None:
        try:
            self._note_catalog(await self.engine.catalog())
        except Exception:  # noqa: BLE001
            log.exception("catalog refresh failed")

    def runtime_listed(self, name: str) -> bool:
        """Listed while enabled in configuration, with its CLI present, and not disabled in the last `catalog`."""
        conf = self.settings.runtimes.get(name)
        if conf is None or not conf.enabled or conf.missing:
            return False
        if self.now() - self.disabled_at >= CATALOG_TTL_S and (self.refresh is None or self.refresh.done()):
            try:
                self.refresh = asyncio.get_running_loop().create_task(self._refresh_catalog())
            except RuntimeError:
                pass
        return name not in self.disabled

    def visible_tools(self, principal: Principal) -> list[ToolDef]:
        """The caller's tool set, minus tools outside its scopes and runtime tools of disabled runtimes."""
        if principal.kind == "worker":
            tools = [t for t in self.tools if t.worker]
        else:
            tools = [t for t in self.tools if t.tool_set in (principal.tool_set, "both") and t.scope in principal.scopes]
        return [t for t in tools if t.runtime is None or self.runtime_listed(t.runtime)]

    # ---- rate limit ---------------------------------------------------------------------------

    def _check_rate(self, principal: Principal, tool: ToolDef) -> None:
        bucket = principal.id if principal.kind == "client" else f"worker:{principal.team}"
        kinds = [("calls", self.limit("calls_per_min"))]
        if tool.name == "assign" or tool.runtime is not None:   # assign and the runtime tools count together
            kinds.append(("assign", self.limit("assign_per_min")))
        current = asyncio.get_running_loop().time()
        for kind, per_min in kinds:
            window = self.rate.setdefault((bucket, kind), deque())
            while window and current - window[0] >= 60:
                window.popleft()
            if len(window) >= per_min:
                raise EngineError("rate_limited", f"more than {per_min} {kind} calls per minute",
                                  retry_after_s=_retry_after(window, current))
        for kind, _ in kinds:
            self.rate[(bucket, kind)].append(current)

    # ---- Backend: tools -----------------------------------------------------------------------

    async def call_tool(self, ctx: CallContext, tool: ToolDef, args: dict[str, Any]) -> dict[str, Any]:
        principal = ctx.principal
        caller = caller_of(principal, ctx.correlation)
        outcome = "ok"
        result: Any
        try:
            self._check_rate(principal, tool)
            if tool.runtime is not None:
                result = await self.t_runtime(ctx, caller, tool.runtime, args)
            else:
                result = await getattr(self, f"t_{tool.name}")(ctx, caller, args)
        except EngineError as failure:
            outcome = failure.code
            if failure.code == "disabled_runtime" and failure.fields.get("runtime"):
                self.disabled.add(str(failure.fields["runtime"]))
            result = tool_error(failure.code, failure.message, **failure.fields)
        except StoreBusy:
            outcome = "conflict"
            result = tool_error("conflict", "the database is busy; retry", reason="database busy")
        logged = args
        if isinstance(args.get("content"), str):       # never store a file's bytes in the audit table
            logged = {**args, "content": f"<{len(args['content'])} base64 characters>"}
        detail: dict[str, Any] = {"arguments": logged, "revision": ctx.revision}
        if ctx.cf_connecting_ip:
            detail["cf_connecting_ip"] = ctx.cf_connecting_ip
        target = args.get("session") or args.get("job")
        try:
            await self.db(self.store.audit, correlation_id=ctx.correlation,
                          actor="worker" if principal.kind == "worker" else "client", action=f"tool:{tool.name}",
                          outcome=outcome, principal=principal.id, key_id=principal.key_id, job=principal.job,
                          root_job=await self._root_of(principal), target=str(target) if target else None,
                          detail=detail)
        except Exception:  # noqa: BLE001
            log.exception("audit write failed correlation=%s", ctx.correlation)
        if isinstance(result, dict) and result.get("kind") in ("result", "task"):
            return result
        return {"kind": "result", "structured": result, "is_error": False}

    async def _root_of(self, principal: Principal) -> str | None:
        """The chain's client job of a worker, for its audit rows."""
        if principal.job is None:
            return None
        if principal.job not in self.roots:
            try:
                record = await self.engine.result(internal_caller(principal.id), job=principal.job)
            except EngineError:
                return None
            self.roots[principal.job] = str(record["root_job"])
        return self.roots[principal.job]

    # ---- submit: the runtime tools, assign, and receipts --------------------------------------

    async def t_runtime(self, ctx: CallContext, caller: Caller, runtime: str, args: dict[str, Any]) -> Any:
        """A runtime tool: `submit` with `runtime` fixed and `text` set to `task`, in a team of the caller."""
        req = SubmitRequest(text=str(args["task"]), runtime=runtime, session=args.get("session"),
                            name=args.get("name"), cwd=args.get("cwd"), model=args.get("model"),
                            effort=args.get("effort"), team=args.get("team"), timeout_s=args.get("timeout_s"))
        try:
            return await self._submit(ctx, caller, req)
        except EngineError as failure:
            if req.session and failure.code == "invalid_argument" and failure.fields.get("field") == "runtime":
                raise EngineError("invalid_argument", f"session {req.session} runs another runtime, not {runtime}",
                                  field="session") from failure
            raise

    async def t_assign(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        """Full-set `assign`: a follow-up joins its session's team; a new session opens a new team."""
        req = SubmitRequest(text=str(args["text"]), runtime=args.get("runtime"), session=args.get("session"),
                            name=args.get("name"), cwd=args.get("cwd"), model=args.get("model"),
                            effort=args.get("effort"), timeout_s=args.get("timeout_s"),
                            budget_s=args.get("budget_s"), caller_label=args.get("caller_label"))
        return await self._submit(ctx, caller, req)

    async def _submit(self, ctx: CallContext, caller: Caller, req: SubmitRequest) -> Any:
        thread = self._notify_thread(ctx)
        task_row: dict[str, Any] | None = None
        if ctx.tasks_requested:
            now = self.now()
            ttl_ms = self.settings.results["ttl_s"] * 1000
            task_row = {"id": f"tsk_{secrets.token_hex(16)}", "principal": caller.principal,
                        "revision": ctx.revision, "status": "working", "status_message": None, "result": None,
                        "error": None, "input_requests": None, "answered_keys": [],
                        "ttl_ms": min(ctx.task_ttl_ms or ttl_ms, ttl_ms),
                        "poll_interval_ms": self.settings.results["poll_interval_ms"], "created_at": now,
                        "updated_at": now}

        def in_transaction(conn: Any, job_id: str) -> None:
            # Runs inside the engine's job transaction: the task row commits with the job row.
            if task_row is not None:
                task_row["job"] = job_id
                self.store.insert_in(conn, "tasks", task_row)
            if thread is not None:
                self.notify[job_id] = thread

        hook = in_transaction if task_row is not None or thread is not None else None
        req = dataclasses.replace(req, in_transaction=hook)
        receipt = await self.engine.submit(caller, req)
        if task_row is not None:
            return {"kind": "task", "task": await self.task_payload(task_row)}
        return self.receipt(ctx, receipt, thread)

    def receipt(self, ctx: CallContext, receipt: Receipt | Mapping[str, Any], thread: str | None) -> dict[str, Any]:
        out = receipt_dict(receipt) if isinstance(receipt, Receipt) else dict(receipt)
        opened = bool(out.pop("team_opened", False))
        out["next"] = self._next_text(ctx.principal, out.get("team"), thread, opened)
        if thread is not None:
            out["notification"] = (f"A message will arrive in this Codex thread ({thread}) when the job is "
                                   "done, needs_input, or failed.")
        return out

    @staticmethod
    def _next_text(principal: Principal, team: str | None, thread: str | None, opened: bool) -> str:
        read = "result(job)" if principal.tool_set == "full" and principal.kind == "client" else "status(job)"
        if thread is not None:
            return (f"Wait for the gateway's message in this thread, or poll {read}, then call {read} for the "
                    "answer.")
        if principal.kind == "worker":
            return (f"The peer job runs in the background in your team {team}. Call wait(jobs: [job]) to block for "
                    "up to 110 s, or keep working and call status(job) later.")
        if principal.tool_set == "full":
            return (f"The job runs in the background in team {team}. Keep working and call {read} later for its "
                    "answer.")
        lead = f"Pass team: \"{team}\" in every later call of this session. " if opened else ""
        return (f"The job runs in the background in team {team}. {lead}Call wait(jobs: [job]) to block for up to "
                "110 s, or keep working and call status(job) later.")

    def _notify_thread(self, ctx: CallContext) -> str | None:
        """The Codex thread to message when this client job ends, or None (contract 0602, Codex message)."""
        if ctx.principal.kind != "client" or not self.settings.notify_codex or not ctx.local_host:
            return None
        codex = self.settings.runtimes.get("codex")
        if codex is None or codex_cli(codex.cli) is None:
            return None
        return codex_thread(ctx.meta, ctx.user_agent)

    # ---- the simple tools: wait, status, stop, reply ------------------------------------------

    async def t_wait(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.wait(caller, jobs=args.get("jobs"), team=args.get("team"),
                                      timeout_s=int(args.get("timeout_s", WAIT_DEFAULT_S)),
                                      mode=args.get("mode", "all"))

    async def t_status(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.status(caller, job=args.get("job"), team=args.get("team"))

    async def t_stop(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.stop(caller, job=args.get("job"), team=args.get("team"))

    async def t_reply(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        out = await self.engine.reply(caller, str(args["text"]), job=args.get("job"), session=args.get("session"))
        if out.get("method") != "assign":
            return out
        thread = self._notify_thread(ctx)
        if thread is not None:
            self.notify[str(out["job"])] = thread
        receipt = self.receipt(ctx, out, thread)
        receipt["method"] = "assign"
        return receipt

    # ---- the full set -------------------------------------------------------------------------

    async def t_steer(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.steer(caller, str(args["session"]), str(args["text"]))

    async def t_interrupt(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.interrupt(caller, str(args["session"]), cascade=bool(args.get("cascade", True)))

    async def t_list(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        sessions = await self.engine.sessions(caller, all=bool(args.get("all", False)),
                                              archived=bool(args.get("archived", False)), cwd=args.get("cwd"))
        return {"sessions": sessions}

    async def t_result(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.result(caller, job=args.get("job"), session=args.get("session"))

    async def t_transcript(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.transcript(caller, str(args["session"]), since=args.get("since"),
                                            limit=int(args.get("limit", 50)), job=args.get("job"))

    async def t_catalog(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        catalog = await self.engine.catalog()
        self._note_catalog(catalog)
        runtimes = catalog["runtimes"]
        return {"runtimes": runtimes, "limits": catalog["limits"], "peers": catalog["peers"],
                "allowed_roots": catalog["allowed_roots"], "workspace_root": catalog.get("workspace_root"),
                "revision": ctx.revision, "tasks": True,
                "paused": catalog["paused"], "warnings": catalog["warnings"]}

    async def t_runtimes(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        """The simple set's read-only runtime list (contract 0602 version 7): the catalog's runtime entries."""
        catalog = await self.engine.catalog()
        self._note_catalog(catalog)
        return {"runtimes": catalog["runtimes"], "warnings": catalog["warnings"]}

    async def t_peers(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.chain(caller, str(args["job"]))

    async def t_archive(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.archive(caller, str(args["session"]))

    async def t_unarchive(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.archive(caller, str(args["session"]), restore=True)

    async def t_delete(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.delete(caller, str(args["session"]))

    async def t_prune(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.engine.prune(caller, float(args.get("older_than", 24)))

    # ---- the file channel (a project addition to contract 0602) --------------------------

    async def t_upload(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.files.upload(ctx, caller, args)

    async def t_download(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.files.download(ctx, caller, args)

    async def t_files(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> Any:
        return await self.files.files(ctx, caller, args)

    # ---- JobListener: tasks and the Codex completion message ----------------------------------

    async def on_final(self, record: Mapping[str, Any]) -> None:
        job_id = str(record["job"])
        state = str(record["state"])
        for task in await self.db(self.store.tasks_of_job, job_id):
            if task["status"] != "cancelled":
                await self.db(self.store.update_task, task["id"], status=status_for(task["revision"], state))
        thread = self.notify.pop(job_id, None)
        codex = self.settings.runtimes.get("codex")
        cli = codex_cli(codex.cli) if codex is not None else None
        if thread is not None and state in NOTIFY_STATES and cli is not None:
            await self._notify_codex(record, state, thread, cli)

    async def _notify_codex(self, record: Mapping[str, Any], state: str, thread: str, cli: str) -> None:
        """Run `codex queue` once, outside every lock; a failure is a transcript event, never a job state."""
        argv = queue_argv(cli, thread, str(record.get("name") or ""), str(record["session"]), state)
        try:
            await queue_codex(argv)
            outcome, detail = "ok", None
        except Exception as exc:  # noqa: BLE001
            outcome, detail = "failed", str(redact(str(exc))) or type(exc).__name__
            log.warning("codex queue for job %s failed: %s", record["job"], detail)
            await self.db(self.store.add_event, str(record["job"]), "notification_error",
                          {"target": "codex", "thread": thread, "message": detail}, self.now())
        await self.db(self.store.audit, correlation_id=str(record["job"]), actor="gateway", action="notify:codex",
                      outcome=outcome, job=str(record["job"]), root_job=str(record["root_job"]), target=thread,
                      detail={"state": state, "error": detail})

    # ---- tasks --------------------------------------------------------------------------------

    async def _task_for(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None:
        task = await self.db(self.store.task, task_id)
        if task is None or task["principal"] != ctx.principal.id:
            return None
        if self.now() - float(task["created_at"]) > task["ttl_ms"] / 1000:
            return None
        return dict(task)

    async def _record(self, task: Mapping[str, Any]) -> dict[str, Any] | None:
        try:
            return await self.engine.result(internal_caller(str(task["principal"])), job=str(task["job"]))
        except EngineError:
            return None

    @staticmethod
    def _input_requests(record: Mapping[str, Any], answered: list[str]) -> dict[str, Any]:
        requests: dict[str, Any] = {}
        for n, question in enumerate(record.get("questions") or [], start=1):
            key = f"q-{record['job']}-{n}"
            if key in answered:
                continue
            requests[key] = {"method": "elicitation/create",
                             "params": {"mode": "form", "message": question,
                                        "requestedSchema": {"type": "object",
                                                            "properties": {"answer": {"type": "string"}},
                                                            "required": ["answer"]}}}
        return requests

    async def task_payload(self, task: Mapping[str, Any], record: Mapping[str, Any] | None = None
                           ) -> dict[str, Any]:
        record = record or await self._record(task) or {"job": task["job"], "state": "failed", "questions": []}
        revision = str(task["revision"])
        status = "cancelled" if task["status"] == "cancelled" else status_for(revision, str(record["state"]))
        out: dict[str, Any] = {"taskId": task["id"], "status": status, "createdAt": iso(task["created_at"]),
                               "lastUpdatedAt": iso(task["updated_at"])}
        if revision == REV_NEW:
            out["ttlMs"] = task["ttl_ms"]
            out["pollIntervalMs"] = task["poll_interval_ms"]
            if status == "working":
                message = record.get("latest_message") or record["state"]
                out["statusMessage"] = str(message)[:200]
            elif status == "input_required":
                out["inputRequests"] = self._input_requests(record, list(task.get("answered_keys") or []))
            elif status == "completed":
                out["result"] = text_result(dict(record), record["state"] in ("failed", "interrupted"))
        else:
            out["ttl"] = task["ttl_ms"]
            out["pollInterval"] = task["poll_interval_ms"]
            if status == "working":
                out["statusMessage"] = record["state"]
        return out

    async def task_get(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None:
        task = await self._task_for(ctx, task_id)
        return None if task is None else await self.task_payload(task)

    async def task_list(self, ctx: CallContext) -> list[dict[str, Any]]:
        out = []
        for task in await self.db(self.store.tasks_of_principal, ctx.principal.id, REV_OLD):
            record = await self._record(task)
            if record is not None:
                out.append(await self.task_payload(task, record))
        return out

    async def task_cancel(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None:
        task = await self._task_for(ctx, task_id)
        if task is None:
            return None
        await self.db(self.store.update_task, task_id, status="cancelled")
        try:
            await self.engine.stop_chain(internal_caller(str(task["principal"]), ctx.correlation), str(task["job"]))
        except EngineError:
            pass
        task["status"] = "cancelled"
        return await self.task_payload(task)

    async def task_update(self, ctx: CallContext, task_id: str, responses: dict[str, Any]) -> dict[str, Any] | None:
        task = await self._task_for(ctx, task_id)
        if task is None:
            return None
        record = await self._record(task)
        if record is None or record["state"] != "needs_input":
            return await self.task_payload(task, record)
        answered = list(task.get("answered_keys") or [])
        answers: dict[str, str] = {}
        for n, question in enumerate(record.get("questions") or [], start=1):
            key = f"q-{record['job']}-{n}"
            if key not in responses:
                continue
            value = responses[key]
            if isinstance(value, dict):
                content = value["content"] if isinstance(value.get("content"), dict) else value
                value = content.get("answer", "")
            answers[str(question)] = str(value)
            answered.append(key)
        try:
            receipt = await self.engine.answer(internal_caller(str(task["principal"]), ctx.correlation),
                                               str(task["job"]), answers)
        except EngineError:
            return await self.task_payload(task, record)
        await self.db(self.store.update_task, task_id, job=receipt.job, status="working", answered_keys=answered)
        task.update({"job": receipt.job, "status": "working", "answered_keys": answered})
        return await self.task_payload(task)

    async def task_wait(self, ctx: CallContext, task_id: str) -> dict[str, Any] | None:
        while True:
            task = await self._task_for(ctx, task_id)
            if task is None:
                return None
            record = await self._record(task)
            if record is None:
                return None
            status = "cancelled" if task["status"] == "cancelled" else status_for(task["revision"], record["state"])
            if status in ("completed", "failed", "cancelled") and record["state"] in FINAL_STATES:
                return text_result(record, record["state"] in ("failed", "interrupted"))
            await asyncio.sleep(0.25)
