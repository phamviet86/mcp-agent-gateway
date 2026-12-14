"""Build the runtime adapters named in the configuration file (contract 0607, Provides)."""

from __future__ import annotations

import importlib

from gw_tooling.runtime_api import AgentRuntime, RuntimeConfig

from mcp_gateway.settings import REGISTRY, ConfigError, Settings


def build_runtimes(settings: Settings) -> dict[str, AgentRuntime]:
    """One adapter per `[runtimes.<name>]` table, in configuration order."""
    runtimes: dict[str, AgentRuntime] = {}
    for name, entry in settings.runtimes.items():
        module_name, _, class_name = REGISTRY[name].partition(":")
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError) as exc:
            raise ConfigError(f"runtimes.{name}", f"the adapter {REGISTRY[name]} is not installed") from exc
        config = RuntimeConfig(cli=entry.cli, approvals=entry.approvals)  # type: ignore[arg-type]
        runtime = cls(config)
        if name.startswith("fake"):
            runtime.name = name
        runtimes[name] = runtime
    return runtimes
