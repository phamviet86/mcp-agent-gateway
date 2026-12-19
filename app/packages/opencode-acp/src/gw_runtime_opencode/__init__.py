"""OpenCode V2 over stdio ACP. Each job has its own process and team credentials."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

from gw_tooling.acp import AcpRun, allowed_outcome, cancelled_outcome, classify, mcp_entries
from gw_tooling.runtime_api import (
    TEAM_ENTRY, AdapterError, Capability, InvalidOption, JobSpec, McpPlan, ModelSpec, RuntimeConfig,
    RuntimeFailed, RuntimeStatus, RuntimeUnavailable, UnsupportedOperation, UpdatePlan, check_cli,
    child_env, require, resolved_cli, run_status_command,
)


def environment(config: RuntimeConfig, spec: JobSpec | None = None) -> dict[str, str]:
    env = child_env(spec)
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
    if not config.connectors:
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"policies": [
            {"action": "mcp.use", "resource": "*", "effect": "deny"},
            {"action": "mcp.use", "resource": TEAM_ENTRY, "effect": "allow"},
        ]})
    return env


def version_of(output: str) -> str:
    fields = output.split()
    version = fields[-1].removeprefix("v") if fields else ""
    if not re.fullmatch(r"2\.\d+(?:\.\d+)?(?:[-+][\w.+-]+)?", version):
        raise RuntimeUnavailable(f"OpenCode 2.x required, got {version or 'no agent version'}")
    return version


def has_provider(output: str) -> bool:
    try:
        providers = json.loads(output)
    except ValueError:
        return False
    if not isinstance(providers, list):
        return False
    for provider in providers:
        if not isinstance(provider, dict):
            continue
        for connection in provider.get("connections") or []:
            if not isinstance(connection, dict):
                continue
            status = connection.get("status")
            if isinstance(status, dict):
                status = status.get("status")
            if status != "needs_auth":
                return True
    return False


def model_ids(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if re.fullmatch(r"[^/\s]+/\S+", line.strip())]


def update_plan(cli: str, method: str | None = None) -> UpdatePlan:
    if method is None:
        path = resolved_cli(cli)
        if "/node_modules/" in path:
            method = "npm"
        elif "/Cellar/" in path or "/Caskroom/" in path or "/homebrew/" in path:
            method = "brew"
        elif "/.opencode/bin/" in path:
            method = "curl"
        else:
            return UpdatePlan("unknown", None, "Run opencode upgrade --method curl, npm or brew for this install")
    if method not in ("curl", "npm", "brew"):
        raise InvalidOption(f"opencode has no install method {method}, use curl, npm or brew")
    return UpdatePlan(method, (cli, "upgrade", "--method", method), f"opencode upgrade --method {method}")


class OpenCodeRun(AcpRun):
    runtime: OpenCodeRuntime
    steering = False
    cost: dict[str, Any] | None = None

    def environment(self) -> dict[str, str]:
        return environment(self.runtime.config, self.spec)

    def handshake(self, response: Any) -> None:
        if response.protocol_version != 1:
            raise RuntimeUnavailable("OpenCode must support ACP protocol version 1")
        version_of(response.agent_info.version if response.agent_info else "")
        self.steering = (response.field_meta or {}).get("steering", {}).get("supported") is True

    async def configure(self, session: Any) -> None:
        # Changing the model replaces the available effort variants.
        from acp import RequestError

        try:
            response = await self.set_option("model", self.spec.model)
            options = response.config_options if response.config_options is not None else session.config_options or []
            effort = next((item for item in options if item.id == "effort"), None)
            values = [choice.value for group in (effort.options if effort else [])
                      for choice in getattr(group, "options", [group])]
            self.runtime.efforts.setdefault(self.spec.model, [])[:] = values
            if self.spec.effort is not None:
                if self.spec.effort not in values:
                    raise InvalidOption(f"OpenCode model {self.spec.model} does not offer effort {self.spec.effort}")
                await self.set_option("effort", self.spec.effort)
        except RequestError as exc:
            if exc.code == -32602:
                raise InvalidOption(str(exc)) from exc
            raise

    @staticmethod
    def allow_option(options: list[Any]) -> str | None:
        return "once" if any(o.option_id == "once" and o.kind == "allow_once" for o in options) else None

    def decline(self, options: list[Any]) -> Any:
        if any(o.option_id == "reject" and o.kind == "reject_once" for o in options):
            return allowed_outcome("reject")
        return cancelled_outcome()

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        from acp.schema import UsageUpdate

        if session_id == self.vendor_session_id and isinstance(update, UsageUpdate) and update.cost:
            # The latest reading includes earlier turns and children. Never add readings.
            self.cost = update.cost.model_dump(by_alias=True, exclude_none=True)
        await super().session_update(session_id, update, **kwargs)

    def turn_usage(self, response: Any) -> dict[str, int | float]:
        if self.cost is not None:
            self.queue.put({"kind": "usage", "data": {"session_cost": self.cost}})
        if response.usage is None:
            return {}
        return {k: v for k, v in response.usage.model_dump(by_alias=True).items() if isinstance(v, int)}

    async def steer(self, text: str) -> None:
        if not self.steering:
            raise UnsupportedOperation("This OpenCode agent did not advertise steering")
        if self.done.done():
            raise RuntimeFailed("no running turn")
        try:
            # ext_method supplies the leading underscore.
            result = await self.conn.ext_method("session/steering", {
                "sessionId": self.vendor_session_id, "prompt": [{"type": "text", "text": text}]})
        except Exception as exc:
            raise classify(exc) from exc
        if result.get("promptRequired") is True or "promptRequired" in result.values():
            # The engine's reply path queues a follow-up if the running turn cannot accept input.
            raise RuntimeFailed("OpenCode requires a new prompt")


class OpenCodeRuntime:
    name = "opencode"
    capabilities: frozenset[Capability] = frozenset({"interrupt", "resume", "delete", "delegate", "steer"})
    connectors_enforced = False  # The policy still needs a live check against a configured user MCP server.

    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.runs: set[OpenCodeRun] = set()
        # The engine caches models. Keep the offered lists current as sessions discover variants.
        self.efforts: dict[str, list[str]] = {}

    async def _command(self, *args: str, timeout: float = 5) -> tuple[int, str]:
        return await run_status_command([self.config.cli, *args], cwd=os.path.expanduser("~"),
                                        env=environment(self.config), timeout=timeout, stdout_only=True)

    async def probe(self) -> RuntimeStatus:
        cli = self.config.cli
        missing = check_cli(cli)
        if missing:
            return RuntimeStatus(cli, None, False, None, missing)
        code, output = await self._command("--version")
        try:
            version = version_of(output if code == 0 else "")
        except RuntimeUnavailable as exc:
            return RuntimeStatus(cli, None, False, None, str(exc))
        code, auth = await self._command("auth", "list", "--format", "json", "--standalone")
        if code == 0 and has_provider(auth):
            return RuntimeStatus(cli, version, True, "provider", "ok")
        code, output = await self._command("models", "--standalone")
        if code == 0 and model_ids(output):
            return RuntimeStatus(cli, version, True, "opencode-free", "ok")
        return RuntimeStatus(cli, version, False, None, "no provider connection or available models")

    async def models(self) -> dict[str, ModelSpec]:
        code, output = await self._command("models", "--standalone", timeout=30)
        if code:
            raise RuntimeUnavailable(f"opencode models exited with status {code}")
        ids = model_ids(output)
        if not ids:
            return {}
        # A model that costs money is never the silent default: prefer OpenCode's free models.
        free = [model for model in ids if model.startswith("opencode/")]
        default = self.config.default_model or (free[0] if free else ids[0])
        if default not in ids:
            raise InvalidOption(f"OpenCode default_model {default} is not listed by opencode models")
        return {model: {"efforts": self.efforts.setdefault(model, []), "default": model == default,
                        "default_effort": None} for model in ids}

    async def usage(self) -> None:
        return None

    async def start(self, spec: JobSpec) -> OpenCodeRun:
        missing = check_cli(self.config.cli)
        if missing:
            raise RuntimeUnavailable(missing)
        run = OpenCodeRun(self, spec)
        await run.open()
        self.runs.add(run)
        run.done.add_done_callback(lambda _f: self.runs.discard(run))
        return run

    async def delete(self, vendor_session_id: str) -> None:
        if not vendor_session_id:
            raise RuntimeFailed("missing OpenCode session id")
        # Open an initialized client only. Do not attach to the session or grant any team tools.
        spec = JobSpec("", "", vendor_session_id, os.path.expanduser("~"), "", "", "", None, None)
        client = OpenCodeRun(self, spec)
        try:
            await client.connect()
            await asyncio.wait_for(client.conn.delete_session(session_id=vendor_session_id), 30)
        except AdapterError:
            raise
        except Exception as exc:
            raise classify(exc) from exc
        finally:
            await client.close()

    async def archive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    async def unarchive(self, vendor_session_id: str) -> None:
        require(self, "archive")

    def update_plan(self, method: str | None = None) -> UpdatePlan:
        return update_plan(self.config.cli, method)

    def mcp_plan(self, spec: JobSpec) -> McpPlan:
        detail = "connectors on" if self.config.connectors else "mcp.use policy sent, isolation not enforced"
        return McpPlan(tuple(entry.name for entry in mcp_entries(spec)), None, detail)

    async def close(self) -> None:
        await asyncio.gather(*(run.interrupt() for run in list(self.runs)), return_exceptions=True)
