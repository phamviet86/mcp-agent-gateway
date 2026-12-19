"""Settings of contract 0903: where each folder lives, the file format, defaults, and validation (exit code 2).

Layout (MCP service layout v3, contract 0903, Install layout): eight data categories, each in its own folder on
Linux (XDG, created by the systemd unit's directory directives), on macOS (`~/Library`), and in the container
(variables `GW_*` point at the container paths). `config.toml` is config: `gw-admin setup` seeds it and the owner
edits it. The data folder holds what only the gateway writes and the owner backs up: the database with hashed
keys and the app-created team folders in `teams/`. Secrets are files, never environment values: `read_secret`
looks in `GW_<NAME>_FILE`, then `$CREDENTIALS_DIRECTORY` (systemd `LoadCredential=`), then the secrets folder.
`GW_PLATFORM` (`darwin` or `linux`) is a test seam that picks the folder branch (default: `sys.platform`).
"""

from __future__ import annotations

import os
import re
import stat
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Runtime name -> adapter class. The fakes resolve only when the dev group (gw-testkit) is installed.
REGISTRY = {
    "claude": "gw_runtime_claude:ClaudeRuntime",
    "codex": "gw_runtime_codex:CodexRuntime",
    "antigravity": "gw_runtime_antigravity:AntigravityRuntime",
    "opencode": "gw_runtime_opencode:OpenCodeRuntime",
    "fake": "gw_testkit.fake_runtime:FakeRuntime",
    "fake-bare": "gw_testkit.fake_runtime:FakeBareRuntime",
}
TOP_KEYS = {"port", "listen_host", "public_hostname", "public_path", "allowed_origins", "allowed_roots", "data_dir",
            "keepalive_s", "limits", "results", "runtimes", "notify_codex", "peers", "workspaces", "files"}
# Contract 0903 version 6 (stack 1.0.0): the team limits of contract 0203 replace the 0.5.0 delegation limits.
LIMIT_DEFAULTS = {"peer_jobs_per_hour": 12, "concurrent_per_team": 8, "job_timeout_s": 3600, "chain_budget_s": 7200,
                  "max_running": 4, "calls_per_min": 60, "assign_per_min": 10}
# The 0.5.0 limit keys: accepted, ignored, one warning each naming the team limit that replaced it.
OLD_LIMITS = {"depth": "peer_jobs_per_hour (peers run at level 1)", "fanout": "peer_jobs_per_hour",
              "concurrent_per_root": "concurrent_per_team", "root_budget_s": "chain_budget_s"}
RESULT_DEFAULTS = {"ttl_s": 604800, "poll_interval_ms": 10000, "audit_retention_days": 90}
RUNTIME_KEYS = {"enabled", "cli", "approvals", "connectors"}
# [workspaces]: one shared folder per team under `root`, the cwd of a new session that names none, removed after
# `idle_days` without activity (0 keeps it). The default root is `<data folder>/teams` (layout v3, ADR 0027).
WORKSPACE_KEYS = {"enabled", "root", "idle_days"}
WORKSPACE_DIR = "mcp-agent-gateway-workspaces"   # the layout v2 default name, for a root the owner sets
TEAMS_DIR = "teams"          # the default team-folder root `<data folder>/teams` (layout v3, ADR 0027)
DEFAULT_IDLE_DAYS = 7
# [files]: the file channel (upload, download, files tools and the one-time URLs beside the MCP endpoint).
FILES_KEYS = {"enabled", "max_upload_mb", "inline_max_kb", "ticket_ttl_s"}
FILES_DEFAULTS = {"max_upload_mb": 100, "inline_max_kb": 256, "ticket_ttl_s": 300}
FILES_BOUNDS = {"max_upload_mb": (1, 10240), "inline_max_kb": (1, 2048), "ticket_ttl_s": (10, 3600)}
# Contract 0903 version 7 (ADR 0024): keys of the [runtimes] table itself, beside the [runtimes.<name>] tables.
RUNTIMES_TABLE_KEYS = {"daily_check", "connectors"}
# Removed in 0.3.0 (stack decision 11): sandbox and network belong to each runtime CLI's own config.
RUNTIME_OWNED = "removed in 0.3.0; set sandbox and network access in each runtime CLI's own configuration"
# Stack decision 12 (2026-12-14): how each runtime CLI is launched and its permission requests answered.
APPROVAL_MODES = ("cli", "auto")
DEFAULT_APPROVALS = "auto"   # decision 13 (2026-12-14): workers run unattended unless a runtime says "cli"
# The one name of the project (MCP service layout v3): folders, service unit, launchd label, MCP server name.
INSTALL_NAME = "mcp-agent-gateway"
DEFAULT_PORT = 8766
# `listen_host`: the address the listener binds. Loopback by default; the Docker image binds all interfaces inside
# the container and publishes the port on the host's 127.0.0.1 only (deployment/README.md, Docker install).
DEFAULT_LISTEN_HOST = "127.0.0.1"
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
LISTEN_HOSTS = ("127.0.0.1", "::1", "0.0.0.0", "::")
DNS_NAME = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
PUBLIC_PATH = re.compile(r"^(/[A-Za-z0-9_-]+)+$")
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
    connectors: bool = False   # the runtime's own MCP servers and connectors reach workers; default off
    default_model: str | None = None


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
    listen_host: str = DEFAULT_LISTEN_HOST   # the bind address; loopback unless the gateway runs in a container
    notify_codex: bool = True   # decision 16 (2026-12-14): message a local Codex main session when its job ends
    peers_enabled: bool = True  # [peers].enabled: false gives no worker a capability token (version 4)
    public_path: str = ""       # a second endpoint path beside /mcp, for a front proxy that routes by path
    daily_check: bool = False   # [runtimes].daily_check: one contract check per runtime a day (ADR 0024)
    workspace_root: str | None = None   # [workspaces]: the folder that holds one folder per team; None when off
    workspace_idle_s: int = DEFAULT_IDLE_DAYS * 86400   # 0: team folders are never removed
    files_enabled: bool = True          # [files].enabled: false removes upload, download, and files
    files_max_upload_mb: int = FILES_DEFAULTS["max_upload_mb"]
    files_inline_max_kb: int = FILES_DEFAULTS["inline_max_kb"]
    files_ticket_ttl_s: int = FILES_DEFAULTS["ticket_ttl_s"]

    @property
    def config_dir(self) -> Path:
        return self.path.parent

    def limit(self, name: str) -> int:
        return self.limits[name]

    @property
    def loopback(self) -> bool:
        return self.listen_host in LOOPBACK_HOSTS

    @property
    def local_host(self) -> str:
        """The name a program on this host uses to reach the listener (a `Host` the guard treats as local)."""
        return "localhost" if self.listen_host == "::1" else "127.0.0.1"

    @property
    def check_root(self) -> str:
        """The folder the contract check works in: the first allowed root, else the team-folder root (made 0700)."""
        if self.allowed_roots:
            return self.allowed_roots[0]
        root = self.workspace_root or str(teams_dir(self.data_dir))
        os.makedirs(root, mode=0o700, exist_ok=True)
        return root

    @property
    def mcp_url(self) -> str:
        return f"http://{self.local_host}:{self.port}/mcp"


def host_platform() -> str:
    """`darwin` or `linux`: the folder branch of the install layout (`GW_PLATFORM` overrides `sys.platform`)."""
    value = os.environ.get("GW_PLATFORM") or sys.platform
    return "darwin" if value == "darwin" else "linux"


def _xdg(variable: str, *default: str) -> Path:
    """`$<variable>` when it is an absolute path (XDG Base Directory), else `~/<default>`."""
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else Path.home().joinpath(*default)


def mac_support_dir() -> Path:
    """`~/Library/Application Support/mcp-agent-gateway`, which holds config/, secrets/, data/, and state/ on macOS."""
    return Path.home() / "Library" / "Application Support" / INSTALL_NAME


def config_path() -> Path:
    """`$GW_CONFIG`, else on macOS `~/Library/Application Support/mcp-agent-gateway/config/config.toml`, else on Linux
    `$XDG_CONFIG_HOME/mcp-agent-gateway/config.toml` (default `~/.config/mcp-agent-gateway/config.toml`)."""
    if os.environ.get("GW_CONFIG"):
        return Path(os.environ["GW_CONFIG"])
    if host_platform() == "darwin":
        return mac_support_dir() / "config" / "config.toml"
    return _xdg("XDG_CONFIG_HOME", ".config") / INSTALL_NAME / "config.toml"


def secrets_dir() -> Path:
    """Category 3: `$GW_SECRETS_DIR` (the image sets /run/secrets), else on macOS
    `~/Library/Application Support/mcp-agent-gateway/secrets`, else on Linux `$XDG_CONFIG_HOME/mcp-agent-gateway/secrets`
    (default `~/.config/mcp-agent-gateway/secrets`)."""
    if os.environ.get("GW_SECRETS_DIR"):
        return Path(os.environ["GW_SECRETS_DIR"])
    if host_platform() == "darwin":
        return mac_support_dir() / "secrets"
    return _xdg("XDG_CONFIG_HOME", ".config") / INSTALL_NAME / "secrets"


def default_data_dir() -> Path:
    """Category 4: `$XDG_DATA_HOME/mcp-agent-gateway` (default `~/.local/share/...`), or `.../data` on macOS."""
    if host_platform() == "darwin":
        return mac_support_dir() / "data"
    return _xdg("XDG_DATA_HOME", ".local", "share") / INSTALL_NAME


def state_dir() -> Path:
    """Category 5, files worth keeping but not backing up; the gateway writes none in layout v3.

    `$GW_STATE_DIR`, else on macOS `~/Library/Application Support/mcp-agent-gateway/state` (not created), else on
    Linux `$XDG_STATE_HOME/mcp-agent-gateway` (default `~/.local/state/mcp-agent-gateway`, systemd `StateDirectory=`,
    made by `gw-admin service install`).
    """
    if os.environ.get("GW_STATE_DIR"):
        return Path(os.environ["GW_STATE_DIR"])
    if host_platform() == "darwin":
        return mac_support_dir() / "state"
    return _xdg("XDG_STATE_HOME", ".local", "state") / INSTALL_NAME


def cache_dir() -> Path:
    """Category 6, files the gateway can rebuild; it runs with the folder empty or missing (none in layout v3).

    `$GW_CACHE_DIR` (the image sets /cache), else on macOS `~/Library/Caches/mcp-agent-gateway` (not created), else on
    Linux `$XDG_CACHE_HOME/mcp-agent-gateway` (default `~/.cache/mcp-agent-gateway`, `CacheDirectory=`).
    """
    if os.environ.get("GW_CACHE_DIR"):
        return Path(os.environ["GW_CACHE_DIR"])
    if host_platform() == "darwin":
        return Path.home() / "Library" / "Caches" / INSTALL_NAME
    return _xdg("XDG_CACHE_HOME", ".cache") / INSTALL_NAME


def log_dir() -> Path:
    """Category 8 file logs: `$GW_LOG_DIR`, else on macOS `~/Library/Logs/mcp-agent-gateway` (where launchd writes
    `out.log` and `err.log`), else on Linux `$XDG_STATE_HOME/log/mcp-agent-gateway` (default
    `~/.local/state/log/mcp-agent-gateway`, `LogsDirectory=`; the gateway itself logs to standard error, so journald)."""
    if os.environ.get("GW_LOG_DIR"):
        return Path(os.environ["GW_LOG_DIR"])
    if host_platform() == "darwin":
        return Path.home() / "Library" / "Logs" / INSTALL_NAME
    return _xdg("XDG_STATE_HOME", ".local", "state") / "log" / INSTALL_NAME


def run_dir() -> Path | None:
    """Category 7, sockets and pid files (none in layout v3): `$GW_RUN_DIR`, else on macOS `$TMPDIR/mcp-agent-gateway`
    (or `/tmp/mcp-agent-gateway`, not created), else on Linux `$XDG_RUNTIME_DIR/mcp-agent-gateway` (`RuntimeDirectory=`;
    None when `XDG_RUNTIME_DIR` is unset or relative)."""
    if os.environ.get("GW_RUN_DIR"):
        return Path(os.environ["GW_RUN_DIR"])
    if host_platform() == "darwin":
        return Path(os.environ.get("TMPDIR") or "/tmp") / INSTALL_NAME
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    return Path(base) / INSTALL_NAME if os.path.isabs(base) else None


def runtime_dir() -> Path:
    """Category 1: the virtual environment and the copied service templates, `~/.mcp-agent-gateway`."""
    return Path.home() / f".{INSTALL_NAME}"


def teams_dir(data_dir: Path) -> Path:
    """The default team-folder root, `<data folder>/teams`: team folders are data the owner backs up."""
    return Path(data_dir) / TEAMS_DIR


# ---- secrets (category 3): files, never environment values ---------------------------------------------

SECRET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def secret_variable(name: str) -> str:
    """The variable that may hold the path of secret `name`, such as `GW_EXAMPLE_KEY_FILE` for `example-key`."""
    return "GW_" + name.upper().replace("-", "_") + "_FILE"


def secret_path(name: str) -> tuple[Path, str] | None:
    """Where secret `name` is, and its source: `GW_<NAME>_FILE`, `$CREDENTIALS_DIRECTORY` (systemd), the folder.

    Whether `LoadCredential=` works in a systemd user unit is unverified (MCP service layout v3), so the secrets
    folder stays the fallback that a native install always reaches.
    """
    if not SECRET_NAME.fullmatch(name):
        raise ConfigError(f"secret {name}", "a secret name is lower-case letters, digits, and '-'")
    candidates: list[tuple[str, str]] = []
    if os.environ.get(secret_variable(name)):
        candidates.append((os.environ[secret_variable(name)], "variable"))
    if os.path.isabs(os.environ.get("CREDENTIALS_DIRECTORY", "")):
        candidates.append((os.path.join(os.environ["CREDENTIALS_DIRECTORY"], name), "credentials"))
    candidates.append((str(secrets_dir() / name), "folder"))
    for path, source in candidates:
        if os.path.isfile(path):
            return Path(path), source
    return None


def check_secret_file(path: Path, source: str) -> None:
    """Refuse a secret file that a group or other users may read; systemd's own credential copies are exempt."""
    if source == "credentials":
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ConfigError(f"secret {path.name}", f"{path} has mode {mode:04o}; make it 0600 or 0400 (chmod 600)")


def read_secret(name: str) -> str | None:
    """The value of secret `name` with one trailing newline removed, or None when no file holds it. Never log it."""
    found = secret_path(name)
    if found is None:
        return None
    path, source = found
    check_secret_file(path, source)
    return path.read_text(encoding="utf-8").removesuffix("\n")


def secret_files() -> list[tuple[str, Path, str]]:
    """Each secret file the gateway can reach, by name: `$CREDENTIALS_DIRECTORY` first, then the secrets folder."""
    found: dict[str, tuple[str, Path, str]] = {}
    folders = []
    if os.path.isabs(os.environ.get("CREDENTIALS_DIRECTORY", "")):
        folders.append((Path(os.environ["CREDENTIALS_DIRECTORY"]), "credentials"))
    folders.append((secrets_dir(), "folder"))
    for folder, source in folders:
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir()):
            if entry.is_file() and SECRET_NAME.fullmatch(entry.name) and entry.name not in found:
                found[entry.name] = (entry.name, entry, source)
    return list(found.values())


def data_dir_of(raw: dict[str, Any]) -> Path:
    """The data folder: `$GW_DATA_DIR`, else `data_dir` of the configuration, else `default_data_dir()` (macOS or XDG)."""
    value = os.environ.get("GW_DATA_DIR") or raw.get("data_dir", "")
    key = "GW_DATA_DIR" if os.environ.get("GW_DATA_DIR") else "data_dir"
    if not isinstance(value, str):
        raise ConfigError(key, "must be a string")
    if value and not os.path.isabs(value):
        raise ConfigError(key, "must be an absolute path or empty")
    return Path(value) if value else default_data_dir()


def gateway_folders(data_dir: Path, config_dir: Path) -> list[tuple[str, str]]:
    """The folders no owner-chosen root may equal, contain, or lie in (MCP service layout v3, Work areas): data,
    configuration, secrets, runtime, state, cache, logs, and runtime files."""
    folders: list[tuple[str, Path | None]] = [
        ("data", data_dir), ("configuration", config_dir), ("secrets", secrets_dir()), ("runtime", runtime_dir()),
        ("state", state_dir()), ("cache", cache_dir()), ("logs", log_dir()), ("runtime files", run_dir())]
    return [(label, os.path.realpath(folder)) for label, folder in folders if folder is not None]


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


def check_roots(roots: list[str], folders: list[tuple[str, str]] | None = None) -> list[str]:
    """Validate `allowed_roots` (also `gw-admin setup --root`); return the resolved folders.

    `folders` (see `gateway_folders`) may neither lie inside a root nor contain one, so the gateway's own
    folders stay out of reach of the workers' working folders. The list may be empty since layout v3: clients then
    name no `cwd`, and every session works in its team folder (`parse_settings` requires team folders then).
    """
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
        for label, folder in folders or []:
            if _inside(real, folder) or _inside(folder, real):
                raise ConfigError("allowed_roots", f"{root} overlaps the gateway's {label} folder {folder}")
        resolved.append(real)
    return resolved


def parse_settings(raw: dict[str, Any], path: Path) -> Settings:
    for key in raw:
        if key == "policy":
            raise ConfigError(key, RUNTIME_OWNED)
        if key == "public":
            raise ConfigError(key, "the [public] table is gone in 1.0.0; the gateway listens on 127.0.0.1 only, "
                                   "and gw-admin connect claude-ai takes --url")
        if key not in TOP_KEYS:
            hint = "; use listen_host (default 127.0.0.1)" if key in ("host", "bind") else ""
            raise ConfigError(key, f"unknown key{hint}")
    port = _int(raw.get("port", DEFAULT_PORT), "port", 1024, 65535)
    listen_host = raw.get("listen_host", DEFAULT_LISTEN_HOST)
    if listen_host not in LISTEN_HOSTS:
        raise ConfigError("listen_host", f"must be one of {', '.join(LISTEN_HOSTS)}")
    public_hostname = raw.get("public_hostname", "")
    if not isinstance(public_hostname, str) or (public_hostname and not DNS_NAME.match(public_hostname.lower())):
        raise ConfigError("public_hostname", "must be empty or a DNS name with no scheme, port, or path")
    public_path = raw.get("public_path", "")
    if not isinstance(public_path, str) or (public_path and not PUBLIC_PATH.fullmatch(public_path)):
        raise ConfigError("public_path", "must be empty or a path such as /agents: a leading /, then letters, digits, "
                                         "'_' or '-', with no trailing /")
    if public_path == "/healthz":
        raise ConfigError("public_path", "may not be /healthz, the health check path")
    origins = _strings(raw.get("allowed_origins", []), "allowed_origins")
    for origin in origins:
        if not ORIGIN.match(origin):
            raise ConfigError("allowed_origins", f"{origin} is not https://<host> or http://<host>[:port]")
    data_dir = data_dir_of(raw)
    resolved = check_roots(_strings(raw.get("allowed_roots", []), "allowed_roots"),
                           gateway_folders(data_dir, path.parent))
    keepalive = _int(raw.get("keepalive_s", 15), "keepalive_s", 0, 25)
    notify_codex = raw.get("notify_codex", True)
    if not isinstance(notify_codex, bool):
        raise ConfigError("notify_codex", "must be true or false")
    peers_raw = _table(raw, "peers", {"enabled"})
    peers_enabled = peers_raw.get("enabled", True)
    if not isinstance(peers_enabled, bool):
        raise ConfigError("peers.enabled", "must be true or false")
    limits_raw = _table(raw, "limits", set(LIMIT_DEFAULTS) | set(OLD_LIMITS))
    limits = {k: _int(limits_raw.get(k, v), f"limits.{k}", 1) for k, v in LIMIT_DEFAULTS.items()}
    results_raw = _table(raw, "results", set(RESULT_DEFAULTS))
    results = {k: _int(results_raw.get(k, v), f"results.{k}", 1) for k, v in RESULT_DEFAULTS.items()}
    workspace_root, workspace_idle_s = parse_workspaces(_table(raw, "workspaces", WORKSPACE_KEYS), resolved,
                                                        data_dir, path.parent)
    if not resolved and workspace_root is None:
        raise ConfigError("allowed_roots", "must list at least one folder when [workspaces] is off")
    files_enabled, files_values = parse_files(_table(raw, "files", FILES_KEYS))
    runtimes_raw = raw.get("runtimes", {})
    if not isinstance(runtimes_raw, dict) or not runtimes_raw:
        raise ConfigError("runtimes", "must hold at least one [runtimes.<name>] table")
    runtimes: dict[str, RuntimeSettings] = {}
    warnings: list[str] = [f"limits.{old} is no longer used and is ignored; the team limit {new} replaces it"
                           for old, new in OLD_LIMITS.items() if old in limits_raw]
    daily_check = runtimes_raw.get("daily_check", False)
    if not isinstance(daily_check, bool):
        raise ConfigError("runtimes.daily_check", "must be true or false")
    connectors_default = runtimes_raw.get("connectors", False)
    if not isinstance(connectors_default, bool):
        raise ConfigError("runtimes.connectors", "must be true or false")
    for name, table in runtimes_raw.items():
        key = f"runtimes.{name}"
        if name in RUNTIMES_TABLE_KEYS:
            continue
        if name not in REGISTRY:
            raise ConfigError(key, f"unknown runtime; known: {', '.join(REGISTRY)}")
        if not isinstance(table, dict):
            raise ConfigError(key, "must be a table")
        for sub in table:
            if sub in ("network", "sandbox"):
                raise ConfigError(f"{key}.{sub}", RUNTIME_OWNED)
            if sub not in RUNTIME_KEYS and not (name == "opencode" and sub == "default_model"):
                raise ConfigError(f"{key}.{sub}", "unknown key")
        default_model = table.get("default_model")
        if default_model is not None and (not isinstance(default_model, str) or not default_model.strip()):
            raise ConfigError(f"{key}.default_model", "must be a non-empty model id")
        enabled = table.get("enabled", True)
        cli = table.get("cli", "")
        if not isinstance(enabled, bool):
            raise ConfigError(f"{key}.enabled", "must be true or false")
        if not isinstance(cli, str) or (enabled and not os.path.isabs(cli)):
            raise ConfigError(f"{key}.cli", "must be an absolute path")
        approvals = table.get("approvals", DEFAULT_APPROVALS)
        if approvals not in APPROVAL_MODES:
            raise ConfigError(f"{key}.approvals", 'must be "cli" or "auto"')
        connectors = table.get("connectors", connectors_default)
        if not isinstance(connectors, bool):
            raise ConfigError(f"{key}.connectors", "must be true or false")
        missing = bool(enabled and not os.path.isfile(cli))
        if missing:
            warnings.append(f"{name}: CLI not found at {cli}; the runtime is disabled")
        runtimes[name] = RuntimeSettings(name, enabled, cli, missing, approvals, connectors=connectors,
                                         default_model=default_model)
    if not runtimes:
        raise ConfigError("runtimes", "must hold at least one [runtimes.<name>] table")
    if listen_host not in LOOPBACK_HOSTS:
        warnings.append(f"listen_host {listen_host} is not loopback: the port must not be reachable from outside "
                        f"this host or container except through a TLS-terminating proxy; publish it on 127.0.0.1 "
                        f"only (Docker: -p 127.0.0.1:{port}:{port})")
    return Settings(path=path, port=port, public_hostname=public_hostname.lower(), allowed_origins=tuple(origins),
                    allowed_roots=tuple(resolved), data_dir=data_dir, keepalive_s=keepalive, limits=limits,
                    results=results, runtimes=runtimes, warnings=tuple(warnings), listen_host=listen_host,
                    notify_codex=notify_codex,
                    peers_enabled=peers_enabled, public_path=public_path, daily_check=daily_check,
                    workspace_root=workspace_root, workspace_idle_s=workspace_idle_s, files_enabled=files_enabled,
                    files_max_upload_mb=files_values["max_upload_mb"], files_inline_max_kb=files_values["inline_max_kb"],
                    files_ticket_ttl_s=files_values["ticket_ttl_s"])


def parse_files(table: dict[str, Any]) -> tuple[bool, dict[str, int]]:
    """Validate `[files]`; return `enabled` and the three limits."""
    enabled = table.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("files.enabled", "must be true or false")
    values = {}
    for key, default in FILES_DEFAULTS.items():
        low, high = FILES_BOUNDS[key]
        values[key] = _int(table.get(key, default), f"files.{key}", low, high)
    return enabled, values


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def parse_workspaces(table: dict[str, Any], roots: list[str], data_dir: Path, config_dir: Path
                     ) -> tuple[str | None, int]:
    """Validate `[workspaces]`; return the resolved root (None when off) and the idle time in seconds.

    Without `root` (the default since layout v3, ADR 0027) the team folders are data: `<data folder>/teams`, created by
    the gateway with mode 0700 and backed up with the database. A `root` the owner sets must lie strictly inside
    one allowed root, so the cleanup never scans an allowed root itself, and must not be `/` or the home
    directory, nor equal, contain, or lie inside any of the gateway's own folders (`gateway_folders`).
    """
    enabled = table.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("workspaces.enabled", "must be true or false")
    idle_days = _int(table.get("idle_days", DEFAULT_IDLE_DAYS), "workspaces.idle_days", 0)
    root_value = table.get("root", "")
    if not isinstance(root_value, str):
        raise ConfigError("workspaces.root", "must be a string")
    if root_value and not os.path.isabs(root_value):
        raise ConfigError("workspaces.root", "must be an absolute path or empty")
    if not enabled:
        return None, idle_days * 86400
    if not root_value:
        return os.path.realpath(teams_dir(data_dir)), idle_days * 86400
    root = os.path.realpath(root_value)
    if not any(_inside(root, r) and root != r for r in roots):
        raise ConfigError("workspaces.root", f"{root} must be a folder inside one of allowed_roots, not a root itself")
    if root == "/" or root == os.path.realpath(str(Path.home())):
        raise ConfigError("workspaces.root", f"{root} may not be / or the home directory")
    for label, gateway_dir in gateway_folders(data_dir, config_dir):
        if _inside(root, gateway_dir) or _inside(gateway_dir, root):
            raise ConfigError("workspaces.root", f"{root} overlaps the gateway's {label} folder {gateway_dir}")
    if os.path.exists(root) and not os.path.isdir(root):
        raise ConfigError("workspaces.root", f"{root} exists and is not a directory")
    return root, idle_days * 86400


def public_url_ok(url: str) -> bool:
    """True for an `https://` URL whose host is neither `127.0.0.1` nor `localhost` (`connect claude-ai --url`)."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and bool(host) and host not in ("127.0.0.1", "localhost")
