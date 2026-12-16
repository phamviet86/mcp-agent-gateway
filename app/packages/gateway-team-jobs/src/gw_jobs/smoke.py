"""The smoke run of contract 0607 (section Smoke run): one job that proves a runtime works unattended.

The adapter is driven directly with the contract's `JobSpec` (text asking for `ok`, a new temporary folder under
the first allowed root, else `<data folder>/teams` when `allowed_roots` is empty, `mcp` None, 120 seconds), without the store: `gw-admin setup` runs it before any
configuration file, database, or service exists (contract 0903, gw-admin setup). Pass and fail follow the
engine's own end rules: the run must complete without a lead question and with no denied permission request.
`TeamJobEngine.smoke_run` uses the same function.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid

from gw_tooling.runtime_api import AgentRuntime, JobSpec, RuntimeEvent, parse_questions

SMOKE_TEXT = "Reply with the single word ok."
SMOKE_TIMEOUT_S = 120.0
MODELS_TIMEOUT_S = 30.0


async def smoke_run(runtime: AgentRuntime, root: str, timeout: float = SMOKE_TIMEOUT_S,
                    model: str | None = None) -> tuple[bool, str]:
    """One smoke job in a new temporary folder under `root`; returns (passed, reason).

    With `model` the run uses it and skips the model list; the contract check passes the default it read.
    """
    if model is None:
        try:
            models = await asyncio.wait_for(runtime.models(), MODELS_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001
            return False, f"model list failed: {exc}"
        model = next((m for m, spec in models.items() if spec.get("default")), next(iter(models), ""))
    folder = tempfile.mkdtemp(prefix="gw-setup-", dir=root)
    denied: list[RuntimeEvent] = []
    try:
        tag = uuid.uuid4().hex[:12]
        spec = JobSpec(job_id=f"setup-{tag}", session_id=f"setup-{tag}", vendor_session_id=None, cwd=folder,
                       text=SMOKE_TEXT, instructions="", model=model, effort=None, mcp=None)
        run = await runtime.start(spec)

        async def watch() -> None:
            async for event in run.events():
                if event.get("kind") == "permission" and event.get("decision") == "deny":
                    denied.append(event)

        watcher = asyncio.create_task(watch())
        try:
            result = await asyncio.wait_for(run.result(), timeout)
        except TimeoutError:
            await run.interrupt()
            return False, f"timeout: no result within {int(timeout)} s"
        finally:
            await asyncio.sleep(0)
            watcher.cancel()
        if denied:
            first = denied[0]
            return False, f"denied request: {first.get('command') or first.get('tool') or first.get('path')}"
        if result.status != "completed":
            return False, f"run ended {result.status}"
        if parse_questions(result.answer) is not None:
            return False, "the run ended with a question for the lead"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc) or type(exc).__name__
    finally:
        shutil.rmtree(folder, ignore_errors=True)
