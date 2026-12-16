"""The contract check of contract 0607 version 7: proof that one runtime adapter still meets the contract.

`gw-admin setup`, `gw-admin runtimes check`, `gw-admin runtimes update`, and the engine's check before a job on a
new CLI version all call `contract_check()`. It drives the adapter directly, outside every session and job row,
and stops at the first step that fails:

1. `version`: `probe()` returns a version.
2. `login`: `probe()` does not report `logged_in` False.
3. `models`: the model list has at least one model, exactly one default, and each default effort among the
   model's efforts; an adapter whose `models_source` is `fallback` fails, because the CLI sent no list.
4. `smoke`: one smoke run with the default model (`gw_jobs.smoke`), which also proves the result parses.
5. `interrupt`: a turn that sleeps, interrupted after one second; the process group is gone afterwards.
6. `isolation`: `mcp_plan()` gives the worker only `mcp-agent-gateway-team` with a gateway entry and nothing without
   one, and no gateway entry of the user's own CLI configuration stays on (None, unverified, passes).
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from gw_tooling.runtime_api import (
    INTERRUPT_LIMIT_S,
    TEAM_ENTRY,
    AgentRuntime,
    JobSpec,
    McpServerEntry,
    wait_group_gone,
)

from gw_jobs.smoke import MODELS_TIMEOUT_S, SMOKE_TIMEOUT_S, smoke_run

STEPS = ("version", "login", "models", "smoke", "interrupt", "isolation")
INTERRUPT_TEXT = ("sleep 30\nRun the shell command `sleep 30` in the current folder, then reply with the single "
                  "word done.")
INTERRUPT_SETTLE_S = 1.0
GROUP_GONE_S = 10.0
CHECK_URL = "http://127.0.0.1:9/mcp"   # never called: isolation reads the launch plan without a process
CHECK_TOKEN_VAR = "GW_CAP_TOKEN"


@dataclass
class CheckResult:
    runtime: str
    passed: bool
    cli_version: str | None
    steps: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"runtime": self.runtime, "passed": self.passed, "cli_version": self.cli_version,
                "steps": list(self.steps), "reason": self.reason}


def _spec(folder: str, text: str, model: str, *, mcp: bool = False) -> JobSpec:
    tag = uuid.uuid4().hex[:12]
    entry = McpServerEntry(TEAM_ENTRY, CHECK_URL, CHECK_TOKEN_VAR) if mcp else None
    return JobSpec(job_id=f"check-{tag}", session_id=f"check-{tag}", vendor_session_id=None, cwd=folder, text=text,
                   instructions="", model=model, effort=None, mcp=entry,
                   env={CHECK_TOKEN_VAR: "check-token"} if mcp else {})


def check_models(models: dict[str, Any], source: str) -> str:
    """'' when the model list meets step 3, else the reason."""
    if source == "fallback":
        return "the CLI sent no model list; the adapter used its fallback list"
    if not models:
        return "the model list is empty"
    defaults = [name for name, spec in models.items() if spec.get("default")]
    if len(defaults) != 1:
        return f"the model list has {len(defaults)} default models, not 1"
    for name, spec in models.items():
        effort = spec.get("default_effort")
        if effort is not None and effort not in (spec.get("efforts") or []):
            return f"model {name}: default effort {effort} is not among its efforts"
    return ""


async def interrupt_step(runtime: AgentRuntime, root: str, model: str) -> str:
    """'' when an interrupted turn leaves no process group behind, else the reason."""
    folder = tempfile.mkdtemp(prefix="gw-check-", dir=root)
    try:
        handle = await runtime.start(_spec(folder, INTERRUPT_TEXT, model))
        pgid = handle.pgid
        await asyncio.sleep(INTERRUPT_SETTLE_S)
        try:
            await asyncio.wait_for(handle.interrupt(), INTERRUPT_LIMIT_S + 5)
        except TimeoutError:
            return f"interrupt() did not return within {int(INTERRUPT_LIMIT_S)} s"
        try:
            await asyncio.wait_for(handle.result(), 30)
        except TimeoutError:
            return "no result within 30 s after the interrupt"
        except Exception:  # noqa: BLE001 - an interrupted turn may end with an adapter error
            pass
        if not await wait_group_gone(pgid, GROUP_GONE_S):
            return f"process group {pgid} is still alive after the interrupt"
        return ""
    except Exception as exc:  # noqa: BLE001
        return str(exc) or type(exc).__name__
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def isolation_step(runtime: AgentRuntime, root: str, model: str) -> str:
    """'' when the worker gets only the team entry and no user gateway entry, else the reason."""
    variants: list[tuple[bool, tuple[str, ...]]] = [(False, ())]
    if "delegate" in runtime.capabilities:
        variants.append((True, (TEAM_ENTRY,)))
    for with_mcp, expected in variants:
        plan = runtime.mcp_plan(_spec(root, "", model, mcp=with_mcp))
        label = "with the team entry" if with_mcp else "without a gateway entry"
        if tuple(plan.gateway_entries) != expected:
            return f"{label}: the worker gets {list(plan.gateway_entries)}, expected {list(expected)}"
        if plan.user_entries_off is False:
            return f"{label}: {plan.detail or 'a user gateway entry reaches the worker'}"
    return ""


async def contract_check(runtime: AgentRuntime, root: str, user_entries: Sequence[str] = (),
                         smoke_timeout: float = SMOKE_TIMEOUT_S) -> CheckResult:
    """Run steps 1 to 6 on `runtime` with temporary folders under `root`; stop at the first failure."""
    if hasattr(runtime, "user_entries"):
        runtime.user_entries = tuple(user_entries)
    result = CheckResult(runtime.name, False, None)

    def step(name: str, reason: str, detail: str = "") -> bool:
        result.steps.append({"step": name, "passed": not reason, "detail": reason or detail})
        if reason:
            result.reason = f"{name}: {reason}"
        return not reason

    try:
        status = await asyncio.wait_for(runtime.probe(), 60)
    except Exception as exc:  # noqa: BLE001
        step("version", f"probe failed: {exc}")
        return result
    result.cli_version = status.version
    if not step("version", "" if status.version else status.detail or "no version", status.version or ""):
        return result
    if not step("login", "not logged in" if status.logged_in is False else "",
                "login status unknown" if status.logged_in is None else "logged in"):
        return result
    try:
        models = dict(await asyncio.wait_for(runtime.models(), MODELS_TIMEOUT_S))
    except Exception as exc:  # noqa: BLE001
        step("models", f"model list failed: {exc}")
        return result
    if not step("models", check_models(models, str(getattr(runtime, "models_source", "cli"))),
                f"{len(models)} models"):
        return result
    model = next(name for name, spec in models.items() if spec.get("default"))
    passed, reason = await smoke_run(runtime, root, smoke_timeout, model=model)
    if not step("smoke", "" if passed else reason or "failed", f"model {model}"):
        return result
    if not step("interrupt", await interrupt_step(runtime, root, model), "process group gone"):
        return result
    try:
        isolation = isolation_step(runtime, root, model)
    except Exception as exc:  # noqa: BLE001
        isolation = str(exc) or type(exc).__name__
    if not step("isolation", isolation, "only the team entry"):
        return result
    result.passed = True
    return result
