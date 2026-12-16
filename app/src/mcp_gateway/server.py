"""`mcp-gateway serve | check | --version` (contract 0903, Commands).

`serve` validates the configuration, migrates the database, recovers unfinished jobs, and listens on
`listen_host` (127.0.0.1 unless the configuration says otherwise). On SIGTERM it interrupts every running job, kills each job's process group, marks those
jobs `interrupted`, and exits within 30 seconds.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from gw_auth import ApiKeyVerifier
from gw_jobs import TeamJobEngine
from gw_store import IntegrityFailure, LegacyDatabase, MigrationError, Store
from gw_tooling.front import McpFront
from gw_tooling.guard import GatewayGuard, GuardConfig, build_app
from gw_tooling.runtime_api import AgentRuntime

from mcp_gateway import __version__
from mcp_gateway.clock import Clock
from mcp_gateway.notifications import codex_cli
from mcp_gateway.registry import build_runtimes
from mcp_gateway.settings import (
    ConfigError,
    Settings,
    check_secret_file,
    load_settings,
    secret_files,
    secrets_dir,
)
from mcp_gateway.tool_layer import ToolLayer

log = logging.getLogger("mcp_gateway")
SHUTDOWN_S = 30
EXIT_OK, EXIT_RUNTIME, EXIT_CONFIG = 0, 1, 2


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def create_app(settings: Settings, runtimes: dict[str, AgentRuntime], clock: Clock | None = None,
               store: Store | None = None) -> tuple[GatewayGuard, TeamJobEngine]:
    """The gateway: the store (0301), the job engine (0203), and the tool face (0602) behind the guard.

    The tool layer subscribes to the engine before `start()`, so it sees every job that restart recovery ends.
    """
    clock = clock or Clock()
    store = store or Store(settings.data_dir, clock=clock.now)
    engine = TeamJobEngine(settings, store, runtimes, clock.now)
    tools = ToolLayer(settings, store, engine, list(runtimes), clock)
    verifier = ApiKeyVerifier(store, clock=clock.now)
    front = McpFront(tools, server_version=__version__)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        await engine.start()
        log.info("listening on http://%s:%d/mcp", _bracket(settings.listen_host), settings.port)
        try:
            yield
        finally:
            log.info("stopping: interrupting running jobs")
            try:
                await asyncio.wait_for(engine.close(), SHUTDOWN_S - 2)
            except TimeoutError:
                log.error("shutdown did not finish in time")
            store.close()

    guard = GuardConfig(port=settings.port, public_hostname=settings.public_hostname,
                        public_path=settings.public_path,
                        allowed_origins=frozenset(settings.allowed_origins))
    app = build_app(front, guard, verifier, tools.health, tools.audit_auth_failure, lifespan=lifespan,
                    files=tools.files if settings.files_enabled else None)
    return app, engine


def _absorb(sig: int, frame: object) -> None:
    log.info("signal %s received after shutdown", sig)


def _serve(settings: Settings) -> int:
    runtimes = build_runtimes(settings)
    for warning in settings.warnings:
        log.warning("%s", warning)
    for name, runtime in runtimes.items():
        conf = settings.runtimes[name]
        if conf.enabled and not conf.connectors and not runtime.connectors_enforced:
            log.warning("%s: connectors are off in the configuration, but %s has no way to limit its own MCP "
                        "servers; its workers may still reach them (set connectors = true to silence this)",
                        name, name)
    try:
        app, _ = create_app(settings, runtimes)
    except (MigrationError, IntegrityFailure) as exc:
        log.error("database error: %s", exc)
        return EXIT_RUNTIME
    config = uvicorn.Config(app, host=settings.listen_host, port=settings.port, log_level="info", access_log=False,
                            timeout_graceful_shutdown=5, lifespan="on", proxy_headers=False, server_header=False)
    server = uvicorn.Server(config)
    # Uvicorn re-raises a captured SIGTERM or SIGINT after its graceful shutdown, which would end the process
    # by the signal; contract 0903 wants exit 0 after a clean stop, so the re-raised signal lands in a no-op.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _absorb)
    try:
        server.run()
    except SystemExit as exc:
        return int(exc.code or EXIT_RUNTIME)
    if not server.started:
        return EXIT_RUNTIME
    return EXIT_OK


def _check_secrets() -> bool:
    """Print the `secrets` line: each reachable secret file by name and source, never a value; True on a failure.

    No gateway item reads a secret in layout v3; the line shows that the layout v3 mechanism finds the files that
    `LoadCredential=` or Compose `secrets` pass, and that each has mode 0600 or stricter (contract 0903).
    """
    try:
        files = secret_files()
        for _name, path, source in files:
            check_secret_file(path, source)
    except (OSError, ConfigError) as exc:
        print(f"fail secrets: {exc}")
        return True
    names = ", ".join(f"{name} ({source})" for name, _path, source in files) or "none"
    print(f"ok secrets {secrets_dir()}: {names}")
    return False


async def _check(settings: Settings) -> int:
    failed = False
    print(f"ok config {settings.path}")
    for warning in settings.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    try:
        store = Store(settings.data_dir)
        version = store.schema_version()
        store.close()
        print(f"ok database {settings.data_dir} schema {version}")
    except LegacyDatabase as exc:
        print(f"fail database {exc}")
        return EXIT_RUNTIME
    except Exception as exc:  # noqa: BLE001
        print(f"fail database {settings.data_dir}: {exc}")
        failed = True
    codex = settings.runtimes.get("codex")
    if not settings.notify_codex:
        print("ok notify_codex false")
    elif codex is not None and codex_cli(codex.cli):
        print(f"ok notify_codex true (codex queue through {codex.cli})")
    else:
        print("ok notify_codex true (no message is sent: [runtimes.codex].cli is not an executable file)")
    failed = _check_secrets() or failed
    runtimes = build_runtimes(settings)
    for name, runtime in runtimes.items():
        conf = settings.runtimes[name]
        if not conf.enabled:
            print(f"skip runtime {name}: disabled in configuration (approvals {conf.approvals})")
            continue
        try:
            status = await asyncio.wait_for(runtime.probe(), 30)
        except Exception as exc:  # noqa: BLE001
            print(f"fail runtime {name}: {exc}")
            failed = True
            continue
        problems = []
        if status.version is None:
            problems.append(status.detail or "CLI not found")
        if status.logged_in is False:
            problems.append("not logged in")
        line = (f"runtime {name}: version {status.version} logged_in {status.logged_in} auth {status.auth_method} "
                f"approvals {conf.approvals}")
        if problems:
            print(f"fail {line} ({'; '.join(problems)})")
            failed = True
        else:
            print(f"ok {line}")
    await asyncio.gather(*(r.close() for r in runtimes.values()), return_exceptions=True)
    return EXIT_RUNTIME if failed else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mcp-gateway", description="MCP agent gateway")
    parser.add_argument("--version", action="store_true", help="print the package version")
    parser.add_argument("--config", help="configuration file path (default: $GW_CONFIG, else the platform default of docs/configuration.md)")
    parser.add_argument("command", nargs="?", choices=["serve", "check"])
    args = parser.parse_args(argv)
    if args.version:
        print(f"mcp-gateway {__version__}")
        return EXIT_OK
    if args.command is None:
        parser.print_usage(sys.stderr)
        return EXIT_CONFIG
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = load_settings(args.config)
        if args.command == "check":
            return asyncio.run(_check(settings))
        return _serve(settings)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    except (MigrationError, IntegrityFailure) as exc:
        print(f"database error: {exc}", file=sys.stderr)
        return EXIT_RUNTIME


if __name__ == "__main__":
    sys.exit(main())
