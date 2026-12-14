"""Configuration file of contract 0903: location, format, defaults, and validation (exit code 2 on error)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Runtime name -> adapter class. The fakes resolve only when the dev group (gw-testkit) is installed.
REGISTRY = {
    "claude": "gw_runtime_claude:ClaudeRuntime",
    "codex": "gw_runtime_codex:CodexRuntime",
    "antigravity": "gw_runtime_antigravity:AntigravityRuntime",
    "fake": "gw_testkit.fake_runtime:FakeRuntime",
    "fake-bare": "gw_testkit.fake_runtime:FakeBareRuntime",
}
TOP_KEYS = {"port", "public_hostname", "allowed_origins", "allowed_roots", "data_dir", "keepalive_s", "limits",
            "results", "runtimes", "notify_codex"}
LIMIT_DEFAULTS = {"depth": 2, "fanout": 4, "concurrent_per_root": 8, "job_timeout_s": 3600, "root_budget_s": 7200,
                  "max_running": 4, "calls_per_min": 60, "assign_per_min": 10}
RESULT_DEFAULTS = {"ttl_s": 604800, "poll_interval_ms": 10000, "audit_retention_days": 90}
RUNTIME_KEYS = {"enabled", "cli", "approvals"}
# Removed in 0.3.0 (stack decision 11): sandbox and network belong to each runtime CLI's own config.
RUNTIME_OWNED = "removed in 0.3.0; set sandbox and network access in each runtime CLI's own configuration"
# Stack decision 12 (2026-12-14): how each runtime CLI is launched and its permission requests answered.
APPROVAL_MODES = ("cli", "auto")
DEFAULT_APPROVALS = "auto"   # decision 13 (2026-12-14): workers run unattended unless a runtime says "cli"
DNS_NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
ORIGIN = re.compile(r"^(https://[a-z0-9.-]+|http://[a-z0-9.-]+(:\d{1,5})?)$")


class ConfigError(Exception):
    """Invalid configuration; the command exits with code 2 and names the key."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(f"configuration error in {key}: {message}")
        self.key = key


@dataclass(frozen=True)
class RuntimeSettings:
    name: str
    enabled: bool
    cli: str
    missing: bool          # the configured CLI file does not exist; the runtime is disabled with a warning
    approvals: str = DEFAULT_APPROVALS   # "cli" or "auto" (decision 12)


@dataclass(frozen=True)
class Settings:
    path: Path
    port: int
    public_hostname: str
    allowed_origins: tuple[str, ...]
    allowed_roots: tuple[str, ...]
    data_dir: Path
    keepalive_s: int
    limits: dict[str, int]
    results: dict[str, int]
    runtimes: dict[str, RuntimeSettings] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    notify_codex: bool = True   # decision 16 (2026-12-14): message a local Codex main session when its job ends

    @property
    def config_dir(self) -> Path:
        return self.path.parent

    def limit(self, name: str) -> int:
        return self.limits[name]

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"


def config_path() -> Path:
    if os.environ.get("GW_CONFIG"):
        return Path(os.environ["GW_CONFIG"])
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "mcp-gateway" / "config.toml"


def default_data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "mcp-gateway"


def _int(value: Any, key: str, low: int, high: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < low or (high is not None and value > high):
        bound = f"from {low} to {high}" if high is not None else f"at least {low}"
        raise ConfigError(key, f"must be an integer {bound}")
    return value


def _strings(value: Any, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(key, "must be a list of strings")
    return list(value)


def _table(raw: dict[str, Any], name: str, allowed: set[str]) -> dict[str, Any]:
    table = raw.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(name, "must be a table")
    for key in table:
        if key not in allowed:
            raise ConfigError(f"{name}.{key}", "unknown key")
    return table


def load_settings(path: Path | None = None) -> Settings:
    path = Path(path) if path is not None else config_path()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(str(path), "configuration file not found") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(str(path), f"not valid TOML: {exc}") from exc
    return parse_settings(raw, path)


def parse_settings(raw: dict[str, Any], path: Path) -> Settings:
    for key in raw:
        if key == "policy":
            raise ConfigError(key, RUNTIME_OWNED)
        if key not in TOP_KEYS:
            hint = "; the listener is always 127.0.0.1" if key in ("host", "bind") else ""
            raise ConfigError(key, f"unknown key{hint}")
    port = _int(raw.get("port", 8765), "port", 1024, 65535)
    public_hostname = raw.get("public_hostname", "")
    if not isinstance(public_hostname, str) or (public_hostname and not DNS_NAME.match(public_hostname.lower())):
        raise ConfigError("public_hostname", "must be empty or a DNS name with no scheme, port, or path")
    origins = _strings(raw.get("allowed_origins", []), "allowed_origins")
    for origin in origins:
        if not ORIGIN.match(origin):
            raise ConfigError("allowed_origins", f"{origin} is not https://<host> or http://<host>[:port]")
    roots = _strings(raw.get("allowed_roots", []), "allowed_roots")
    if not roots:
        raise ConfigError("allowed_roots", "must list at least one folder")
    home = os.path.realpath(str(Path.home()))
    resolved: list[str] = []
    for root in roots:
        if not os.path.isabs(root):
            raise ConfigError("allowed_roots", f"{root} is not an absolute path")
        real = os.path.realpath(root)
        if not os.path.isdir(real):
            raise ConfigError("allowed_roots", f"{root} is not an existing directory")
        if real == "/" or real == home:
            raise ConfigError("allowed_roots", f"{root} may not be / or the home directory")
        resolved.append(real)
    data_dir_value = raw.get("data_dir", "")
    if not isinstance(data_dir_value, str):
        raise ConfigError("data_dir", "must be a string")
    if data_dir_value and not os.path.isabs(data_dir_value):
        raise ConfigError("data_dir", "must be an absolute path or empty")
    data_dir = Path(data_dir_value) if data_dir_value else default_data_dir()
    keepalive = _int(raw.get("keepalive_s", 15), "keepalive_s", 0, 25)
    notify_codex = raw.get("notify_codex", True)
    if not isinstance(notify_codex, bool):
        raise ConfigError("notify_codex", "must be true or false")
    limits_raw = _table(raw, "limits", set(LIMIT_DEFAULTS))
    limits = {k: _int(limits_raw.get(k, v), f"limits.{k}", 1) for k, v in LIMIT_DEFAULTS.items()}
    results_raw = _table(raw, "results", set(RESULT_DEFAULTS))
    results = {k: _int(results_raw.get(k, v), f"results.{k}", 1) for k, v in RESULT_DEFAULTS.items()}
    runtimes_raw = raw.get("runtimes", {})
    if not isinstance(runtimes_raw, dict) or not runtimes_raw:
        raise ConfigError("runtimes", "must hold at least one [runtimes.<name>] table")
    runtimes: dict[str, RuntimeSettings] = {}
    warnings: list[str] = []
    for name, table in runtimes_raw.items():
        key = f"runtimes.{name}"
        if name not in REGISTRY:
            raise ConfigError(key, f"unknown runtime; known: {', '.join(REGISTRY)}")
        if not isinstance(table, dict):
            raise ConfigError(key, "must be a table")
        for sub in table:
            if sub in ("network", "sandbox"):
                raise ConfigError(f"{key}.{sub}", RUNTIME_OWNED)
            if sub not in RUNTIME_KEYS:
                raise ConfigError(f"{key}.{sub}", "unknown key")
        enabled = table.get("enabled", True)
        cli = table.get("cli", "")
        if not isinstance(enabled, bool):
            raise ConfigError(f"{key}.enabled", "must be true or false")
        if not isinstance(cli, str) or (enabled and not os.path.isabs(cli)):
            raise ConfigError(f"{key}.cli", "must be an absolute path")
        approvals = table.get("approvals", DEFAULT_APPROVALS)
        if approvals not in APPROVAL_MODES:
            raise ConfigError(f"{key}.approvals", 'must be "cli" or "auto"')
        missing = bool(enabled and not os.path.isfile(cli))
        if missing:
            warnings.append(f"{name}: CLI not found at {cli}; the runtime is disabled")
        runtimes[name] = RuntimeSettings(name, enabled, cli, missing, approvals)
    return Settings(path=path, port=port, public_hostname=public_hostname.lower(), allowed_origins=tuple(origins),
                    allowed_roots=tuple(resolved), data_dir=data_dir, keepalive_s=keepalive, limits=limits,
                    results=results, runtimes=runtimes, warnings=tuple(warnings), notify_codex=notify_codex)
