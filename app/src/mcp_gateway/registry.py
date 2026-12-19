"""Build the runtime adapters named in the configuration file (contract 0607, Provides)."""

from __future__ import annotations

import importlib

from gw_tooling.runtime_api import AgentRuntime, RuntimeConfig

from mcp_gateway.settings import REGISTRY, ConfigError, Settings


def build_adapter(name: str, cli: str, approvals: str, adapter: str | None = None,
                  connectors: bool = False, default_model: str | None = None) -> AgentRuntime:
    """One adapter for runtime `name`; `adapter` (`module:Class`) overrides the registry entry."""
    target = adapter or REGISTRY[name]
    module_name, _, class_name = target.partition(":")
    try:
        cls = getattr(importlib.import_module(module_name), class_name)
    except (ImportError, AttributeError) as exc:
        raise ConfigError(f"runtimes.{name}", f"the adapter {target} is not installed") from exc
    runtime = cls(RuntimeConfig(cli=cli, approvals=approvals, connectors=connectors,
                                default_model=default_model))  # type: ignore[arg-type]
    if name.startswith("fake") or adapter:
        runtime.name = name
    return runtime  # type: ignore[no-any-return]


def build_runtimes(settings: Settings) -> dict[str, AgentRuntime]:
    """One adapter per `[runtimes.<name>]` table, in configuration order."""
    return {name: build_adapter(name, entry.cli, entry.approvals, None, entry.connectors, entry.default_model)
            for name, entry in settings.runtimes.items()}
