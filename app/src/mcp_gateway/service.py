"""`gw-admin service install` and `gw-admin service uninstall` (contract 0903, MCP service layout v2).

`install` renders the launchd agent (macOS) or the systemd user unit (Linux) from the templates in the install
folder's `service/`, writes it, loads it with `launchctl` or `systemctl --user`, and waits up to 15 seconds for
`/healthz`. `uninstall` unloads and removes the service file and keeps the configuration file and `data_dir`.

There is no `--tunnel`: 1.0.0 listens on 127.0.0.1 unless `listen_host` says otherwise, and reaching it from beyond the host is the host's job
(ADR 0023). Every name is `mcp-agent-gateway`: unit `mcp-agent-gateway.service`, launchd label
`local.mcp-agent-gateway`. macOS logs go to `~/Library/Logs/mcp-agent-gateway.{out,err}.log` (rotate them with
`newsyslog`, deployment/README.md); Linux logs are in journald. The gateway writes no file log of its own.

Seams: `GW_INSTALL_DIR` names the install folder (default: the folder that holds the virtual environment), and
`GW_SERVICE_PLATFORM` (`darwin` or `linux`) picks the branch (default: `sys.platform`).
"""

from __future__ import annotations

import argparse
import os
import pwd
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, TextIO

from mcp_gateway.settings import Settings

LABEL = "local.mcp-agent-gateway"
UNIT = "mcp-agent-gateway"
PLIST_TEMPLATE = "local.mcp-agent-gateway.plist.template"
UNIT_TEMPLATE = "mcp-agent-gateway.service.template"
HEALTH_WAIT_S = 15.0
BASE_PATH = {"darwin": ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"],
             "linux": ["/usr/local/bin", "/usr/bin", "/bin"]}
EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2



def add_service_parser(subparsers: Any) -> None:
    svc = subparsers.add_parser("service", help="install or uninstall the launchd agent or systemd user unit")
    sub = svc.add_subparsers(dest="service_command", required=True)
    sub.add_parser("install", help="write and load the service, then wait for /healthz")
    sub.add_parser("uninstall", help="unload and remove the service; keep the configuration and data")


def platform() -> str:
    value = os.environ.get("GW_SERVICE_PLATFORM") or sys.platform
    return "darwin" if value == "darwin" else ("linux" if value.startswith("linux") else value)


def install_dir() -> Path:
    return Path(os.environ.get("GW_INSTALL_DIR") or Path(sys.prefix).parent)


def service_file(plat: str, home: Path) -> Path:
    if plat == "darwin":
        return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    return home / ".config" / "systemd" / "user" / f"{UNIT}.service"


def log_hint(plat: str, home: Path) -> str:
    if plat == "darwin":
        return f"{home}/Library/Logs/mcp-agent-gateway.err.log"
    return f"journalctl --user -u {UNIT}"


def service_path(settings: Settings, plat: str, home: Path) -> str:
    """`PATH` for the service: each configured CLI's folder, `~/.local/bin`, then the system folders."""
    folders = [os.path.dirname(rt.cli) for rt in settings.runtimes.values() if rt.cli and os.path.isabs(rt.cli)]
    folders += [str(home / ".local" / "bin"), *BASE_PATH.get(plat, BASE_PATH["linux"])]
    seen: list[str] = []
    for folder in folders:
        if folder and folder not in seen:
            seen.append(folder)
    return ":".join(seen)


def render(template: Path, *, home: Path, project: Path, path: str) -> str:
    return (template.read_text(encoding="utf-8").replace("{{HOME}}", str(home))
            .replace("{{PROJECT_DIR}}", str(project)).replace("{{PATH}}", path))


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _unload(plat: str, uid: int) -> None:
    if plat == "darwin":
        _run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"])
    else:
        _run(["systemctl", "--user", "disable", "--now", UNIT])


def _load(plat: str, uid: int, file: Path) -> tuple[int, str, str]:
    if plat == "darwin":
        argv = ["launchctl", "bootstrap", f"gui/{uid}", str(file)]
        code, output = _run(argv)
        return code, output, " ".join(argv)
    for argv in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", UNIT]):
        code, output = _run(argv)
        if code != 0:
            return code, output, " ".join(argv)
    return 0, "", ""


def healthy(port: int, wait_s: float = HEALTH_WAIT_S, host: str = "127.0.0.1") -> bool:
    end = time.monotonic() + wait_s
    url = f"http://{host}:{port}/healthz"
    while True:
        try:
            req = urllib.request.Request(url, headers={"Host": f"{host}:{port}"})
            with urllib.request.urlopen(req, timeout=2) as resp:  # noqa: S310 - fixed loopback URL
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)


def install(args: argparse.Namespace, settings: Settings, out: TextIO, err: TextIO) -> int:
    plat = platform()
    if plat not in ("darwin", "linux"):
        print(f"error: unsupported platform {plat}; the service runs on macOS (launchd) or Linux (systemd)", file=err)
        return EXIT_USAGE
    home = Path.home()
    project = install_dir()
    template = project / "service" / (PLIST_TEMPLATE if plat == "darwin" else UNIT_TEMPLATE)
    if not template.is_file():
        print(f"error: template {template} not found; run from the install folder or set GW_INSTALL_DIR",
              file=err)
        return EXIT_USAGE
    uid = os.getuid()
    file = service_file(plat, home)
    if file.exists():
        _unload(plat, uid)
    text = render(template, home=home, project=project, path=service_path(settings, plat, home))
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    print(f"wrote {file}", file=out)
    code, output, command = _load(plat, uid, file)
    result = EXIT_OK
    if code != 0:
        print(f"error: `{command}` exited with status {code}" + (f": {output}" if output else ""), file=err)
        print(f"log: {log_hint(plat, home)}", file=err)
        result = EXIT_FAIL
    else:
        if plat == "linux":
            user = pwd.getpwuid(uid).pw_name
            if not Path(f"/var/lib/systemd/linger/{user}").exists():
                print(f"linger is off: run `loginctl enable-linger {user}` once, so the service starts at boot "
                      "and keeps running after you log out", file=out)
        if healthy(settings.port, host=settings.local_host):
            print(f"ok service healthy on http://{settings.local_host}:{settings.port}/healthz", file=out)
        else:
            print(f"error: /healthz did not answer 200 within {int(HEALTH_WAIT_S)} s; log: {log_hint(plat, home)}",
                  file=err)
            result = EXIT_FAIL
    return result


def uninstall(out: TextIO) -> int:
    plat = platform()
    home = Path.home()
    file = service_file(plat, home)
    _unload(plat, os.getuid())
    if file.exists():
        file.unlink()
        print(f"removed {file}; the configuration and the data folder are kept", file=out)
        if plat == "linux":
            _run(["systemctl", "--user", "daemon-reload"])
    else:
        print(f"no service file at {file}; nothing to remove", file=out)
    return EXIT_OK


def in_container() -> bool:
    """True inside the Docker image, which sets `GW_IN_CONTAINER=1` (deployment/docker/Dockerfile)."""
    return os.environ.get("GW_IN_CONTAINER") == "1"


def service(args: argparse.Namespace, settings: Settings, out: TextIO, err: TextIO) -> int:
    if in_container():
        print("error: gw-admin service is for a native install; in the Docker image, Docker keeps the gateway "
              "running: use `docker compose up -d`, `restart`, and `down` (deployment/README.md, Docker install)",
              file=err)
        return EXIT_USAGE
    if args.service_command == "install":
        return install(args, settings, out, err)
    return uninstall(out)
