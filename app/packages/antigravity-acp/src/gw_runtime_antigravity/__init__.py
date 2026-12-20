"""`AntigravityRuntime`: contract 0607 adapter for Antigravity `agy acp` through the ACP Python SDK.

Native launch: the adapter starts the configured `agy` CLI itself as `agy acp`, in `spec.cwd`, with
`start_new_session=True`, so the process leads its own process group, and wraps its stdio in an
`acp.ClientSideConnection` (package `agent-client-protocol` 1.1.0). The gateway MCP entry is an ACP
`HttpMcpServer` whose `Authorization` header carries the capability token.

MCP entries (contract 0607, Process launch): `session/new` carries only the job's own team entry,
`mcp-agent-gateway-team`, or an empty `mcpServers` list. The Antigravity CLI reads MCP servers from the global
`~/.gemini/config/mcp_config.json`, the workspace `<workspace>/.agents/mcp_config.json`, and enabled plugins
(https://antigravity.google/docs/mcp); that page does not say whether `agy acp` loads them in a session, so
whether a gateway entry the user added there reaches a worker is unverified (live case T0607-31 records it).
`gw-admin connect` never adds an Antigravity entry, and ACP offers no field that turns one off.

Connectors (`[runtimes] connectors`) are not enforced. The CLI reads MCP servers from
`~/.gemini/config/mcp_config.json`, `<workspace>/.agents/mcp_config.json`, and plugins
(https://antigravity.google/docs/settings?tab=cli); the only ways the docs give to turn a server off are
`agy mcp disable` and `agy plugin disable`, which rewrite the user's own files
(https://antigravity.google/docs/cli/reference), and `agy acp` takes no flag, environment variable, or `session/new`
field that limits them (https://antigravity.google/docs/cli/acp). The gateway does not edit `~/.gemini`, so with
connectors off the worker may still get the user's Antigravity MCP servers: `connectors_enforced` is False, the
catalog says `not enforced`, and the gateway logs a warning at start.

Runtime-owned safety (stack decision 11, 2026-12-13): no `--sandbox`, `--mode`, or full-access flag. The
user's `~/.gemini/antigravity-cli/settings.json` (`enableTerminalSandbox`, the deny, ask, and allow lists)
decides sandbox and approvals (https://antigravity.google/docs/sandbox,
https://antigravity.google/docs/permissions); that `agy acp` reads those settings is not documented
(unverified). A `session/request_permission` that still arrives is answered with the `cancelled` outcome
after a `session/cancel` (https://agentclientprotocol.com/protocol/prompt-turn), recorded as a `permission`
event, and turned into a lead question, so the job ends `needs_input`.

Optional auto approval (stack decision 12, 2026-12-14): with `approvals = "auto"` in `[runtimes.antigravity]`,
the adapter answers `session/request_permission` with the `selected` outcome of the option whose kind is
`allow_once` (https://agentclientprotocol.com/protocol/tool-calls#requesting-permission: "Clients MAY
automatically allow or reject permission requests according to the user settings"), records a `permission`
event with `decision: allow`, and the tool runs. The Antigravity deny list blocks an action before any request
(Deny > Ask > Allow, https://antigravity.google/docs/permissions), so it still applies.

Unrestricted workers (stack decision 14, 2026-12-14): under `auto` the gateway sets no limit of its own. When a
request offers no `allow_once` option, the adapter selects the `allow_always` option instead (both are ACP
`PermissionOptionKind` values, https://agentclientprotocol.com/protocol/tool-calls#permission-options); only a
request that offers no allow-kind option at all is declined as under `cli`.

Background work (stack decision 15, 2026-12-14): no `background` capability. An ACP prompt turn ends with a
`stopReason` and `session/cancel` cancels it (https://agentclientprotocol.com/protocol/prompt-turn); ACP has no
background task notion, so the job ends with the turn and the worker instructions keep the foreground rule.

Unverified vendor facts (contract 0607): the config option ids `model` and `thought_level`, and
`agy conversations clean -y <id>` for delete. The version command `agy --version` is named on the
getting-started page, and `agy login --status` (exit 0 signed in, 1 otherwise) on the CLI reference page
(https://antigravity.google/docs/getting-started?tab=cli, https://antigravity.google/docs/cli/reference, read
2026-12-15); `agy login --status` worked under launchd in a logged-in macOS session on 2026-12-16 (agy 1.5.32).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gw_tooling.acp import (
    AcpRun, ToolTracker, acp_argv, allow_option, cancelled_outcome, classify, first_prompt, mcp_entries,
    permission_args,
)
from gw_tooling.runtime_api import (
    Capability, InvalidOption, JobSpec, McpPlan, ModelSpec, RuntimeConfig, RuntimeFailed, RuntimeStatus,
    RuntimeUnavailable, UpdatePlan, check_cli, require, run_status_command,
)

EFFORTS = ("low", "medium", "high", "xhigh")


def models_argv(cli: str) -> list[str]:
    return [cli, "models"]


def delete_argv(cli: str, vendor_session_id: str) -> list[str]:
    if not vendor_session_id or vendor_session_id.startswith("-"):
        raise RuntimeFailed("invalid Antigravity conversation id")
    return [cli, "conversations", "clean", "-y", vendor_session_id]


def brain_dir(vendor_session_id: str, home: Path | None = None) -> Path | None:
    """`agy conversations clean` leaves `~/.gemini/antigravity-cli/brain/<id>/` (seen live on 2026-12-13)."""
    if not re.fullmatch(r"[0-9a-f-]{36}", vendor_session_id):
        return None
    return (home or Path.home()) / ".gemini" / "antigravity-cli" / "brain" / vendor_session_id


def login_status_argv(cli: str) -> list[str]:
    """`agy login --status`: exit 0 when signed in, 1 otherwise (https://antigravity.google/docs/cli/reference)."""
    return [cli, "login", "--status"]


def parse_login_status(code: int) -> tuple[bool | None, str]:
    if code == 0:
        return True, "ok"
    if code == 1:
        return False, "not logged in"
    return None, f"agy login --status exited with status {code}; login status unknown"


# `agy update` "Update Antigravity CLI to the latest version." (https://antigravity.google/docs/cli/reference);
# the installer is the one on https://antigravity.google/docs/cli/install. Both read 2026-12-15.
INSTALLER = "curl -fsSL https://antigravity.google/cli/install.sh | bash"


def update_plan(cli: str, method: str | None = None) -> UpdatePlan:
    if method not in (None, "native", "installer"):
        raise InvalidOption(f"antigravity has no install method {method}; use native or installer")
    if method == "installer":
        return UpdatePlan("installer", ("bash", "-c", INSTALLER), INSTALLER)
    return UpdatePlan("native", (cli, "update"), f"agy update; or rerun the installer: {INSTALLER}")


def model_lines(stdout: str) -> int:
    """How many `<id>\t<label>` lines `agy models` printed; 0 means the list did not parse."""
    return sum(1 for line in stdout.splitlines() if all(line.partition("\t")))


def parse_models(stdout: str) -> dict[str, ModelSpec]:
    """`agy models` lines are `<id>\\t<label>`; `-low` ... `-xhigh` suffixes group under the base model."""
    grouped: dict[str, set[str]] = {}
    for line in stdout.splitlines():
        model, tab, label = line.partition("\t")
        if not (model and tab and label):
            continue
        base, _, effort = model.rpartition("-")
        if effort in EFFORTS and base:
            grouped.setdefault(base, set()).add(effort)
        else:
            grouped.setdefault(model, set())
    models: dict[str, ModelSpec] = {"default": {"efforts": list(EFFORTS), "default": True, "default_effort": None}}
    for model, efforts in grouped.items():
        if model != "default":
            models[model] = {"efforts": [e for e in EFFORTS if e in efforts], "default": False,
                             "default_effort": None}
    return models


USAGE_WINDOW_MINUTES = {"Weekly Limit Remaining": 10080, "Five Hour Limit Remaining": 300}


def parse_usage_line(line: str) -> dict[str, object]:
    """One `<group>\\t<window>\\t<remaining>[\\t<reset ISO>]` line of `agy usage` as a usage window.

    A remaining value that is not a percentage, such as `disabled`, gives `percent_left: 0` and `state` set to
    that word in lower case. A missing or empty reset time gives `resets_at: None`, and an unknown window label
    gives `window_minutes: None`. Raises ValueError for a line with too few fields, an out-of-range percentage,
    or an unreadable reset time.
    """
    fields = [field.strip() for field in line.split("\t")]
    if len(fields) < 3 or not fields[0] or not fields[1] or not fields[2]:
        raise ValueError("usage line has too few fields")
    group, label, remaining = fields[:3]
    reset = fields[3] if len(fields) > 3 else ""
    window: dict[str, object] = {"label": f"{group} / {label}", "percent_left": 0.0, "resets_at": None,
                                 "window_minutes": USAGE_WINDOW_MINUTES.get(label)}
    if remaining.endswith("%"):
        left = float(remaining.removesuffix("%"))
        if not 0 <= left <= 100:
            raise ValueError("invalid usage percentage")
        window["percent_left"] = left
    else:
        window["state"] = remaining.lower()
    if reset:
        window["resets_at"] = datetime.fromisoformat(reset).astimezone(UTC).isoformat().replace("+00:00", "Z")
    return window


def parse_usage(output: str) -> dict[str, object]:
    """Every readable line of `agy usage` as a window; a line that cannot be read is skipped, not fatal.

    Raises ValueError only when no line gives a window.
    """
    windows = []
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            windows.append(parse_usage_line(line))
        except ValueError:
            continue
    if not windows:
        raise ValueError("empty usage report")
    return {"windows": windows}


class AntigravityRun(AcpRun):
    """Antigravity uses the thought_level config option for effort."""

    async def configure(self, session: Any) -> None:
        if self.spec.model and self.spec.model != "default":
            await self.set_option("model", self.spec.model)
        if self.spec.effort:
            await self.set_option("thought_level", self.spec.effort)


class AntigravityRuntime:
    """Antigravity CLI launched natively as `agy acp`, driven over ACP."""

    name = "antigravity"
    capabilities: frozenset[Capability] = frozenset({"interrupt", "delete", "resume", "delegate"})
    connectors_enforced = False   # no flag, variable, or ACP field limits the user's MCP servers (module docstring)

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.runs: set[AntigravityRun] = set()
        self.models_source = "cli"   # "fallback" when `agy models` printed no model line (contract 0607 v7)

    async def probe(self) -> RuntimeStatus:
        missing = check_cli(self.config.cli)
        if missing:
            return RuntimeStatus(self.config.cli, None, False, None, missing)
        code, output = await run_status_command([self.config.cli, "--version"])
        version = output.strip().split()[-1] if code == 0 and output.strip() else None
        code, _output = await run_status_command(login_status_argv(self.config.cli))
        logged_in, detail = parse_login_status(code)
        return RuntimeStatus(self.config.cli, version, logged_in, None, detail)

    async def usage(self) -> dict[str, object]:
        code, output = await run_status_command([self.config.cli, "usage"], stdout_only=True)
        if code:
            raise RuntimeUnavailable(f"agy usage exited with status {code}")
        return parse_usage(output)

    async def models(self) -> dict[str, ModelSpec]:
        code, output = await run_status_command(models_argv(self.config.cli), cwd=os.path.expanduser("~"),
                                                timeout=30)
        if code != 0:
            raise RuntimeUnavailable(output.strip() or f"agy models exited with status {code}")
        self.models_source = "cli" if model_lines(output) else "fallback"
        return parse_models(output)

    async def start(self, spec: JobSpec) -> AntigravityRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        run = AntigravityRun(self, spec)
        await run.open()
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        return run

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def delete(self, vendor_session_id: str) -> None:
        require(self, "delete")
        code, output = await run_status_command(delete_argv(self.config.cli, vendor_session_id), timeout=30)
        if code != 0:
            raise RuntimeFailed(output.strip() or f"agy conversations clean exited with status {code}")
        brain = brain_dir(vendor_session_id)
        if brain is not None and brain.is_dir() and not brain.is_symlink():
            shutil.rmtree(brain)

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        return update_plan(self.config.cli, method)

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        """`session/new` gets `mcp_entries(spec)`; what `agy acp` loads from its own MCP files is unverified."""
        names = tuple(entry.name for entry in mcp_entries(spec))
        return McpPlan(names, None, "unverified: what agy acp loads from the user's Antigravity MCP files; "
                                    "connectors not enforced")

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)
