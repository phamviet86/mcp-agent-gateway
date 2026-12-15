"""Stand-in `codex` for the Codex adapter tests: fails like codex 0.174.0 on an MCP override of a missing entry.

Standard library only. `install(folder)` writes an executable `codex` into `folder` that runs this file with
the test interpreter. The stand-in reads `$CODEX_HOME/config.toml` (default `~/.codex/config.toml`) and every
`-c mcp_servers.<name>.<key>=<value>` override, merges them per server name, and refuses to start when a
merged entry has no transport (`url` or `command`), with the message codex 0.174.0 printed in live run 7 on
2026-12-14 for `codex -c 'mcp_servers.gateway.enabled=false' mcp list` on a configuration without `gateway`:
"Error: failed to load bootstrap configuration ... invalid transport in `mcp_servers.gateway`", exit 1.

Commands:

- `--version`: `codex-cli 0.174.0-stand-in`. `login status`: "Logged in using ChatGPT", exit 0.
- `mcp list`: the enabled server names, one per line.
- `app-server`: JSON-RPC 2.0, one JSON per line. `initialize` answers `{}`; `model/list` one default model
  `stand-in-model`; `thread/start` and `thread/resume` a thread `th_stand_in`; `turn/start` a turn, then an
  `agentMessage` with phase `final_answer` whose text is `ok <enabled server names>` and `turn/completed`;
  `thread/archive`, `thread/unarchive`, and `thread/delete` answer `{}`.

When `STAND_IN_CODEX_LOG` names a file, each start appends its argv as one JSON line.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path


def install(folder: Path) -> Path:
    """Write the executable stand-in `folder/codex` and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "codex"
    script.write_text(f"#!{os.path.realpath(sys.executable)}\nimport runpy, sys\n"
                      f"sys.argv[0] = {str(script)!r}\nrunpy.run_path({__file__!r}, run_name='__main__')\n")
    script.chmod(0o755)
    return script


def merged_servers(argv: list[str]) -> dict[str, dict[str, object]]:
    """The user's `[mcp_servers]` tables with the `-c mcp_servers.*` overrides of `argv` applied."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        config = tomllib.loads((home / "config.toml").read_text())
    except OSError:
        config = {}
    servers = {str(k): dict(v) for k, v in (config.get("mcp_servers") or {}).items() if isinstance(v, dict)}
    for flag, value in zip(argv, argv[1:]):
        if flag != "-c" or "=" not in value:
            continue
        key, raw = value.split("=", 1)
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != "mcp_servers":
            continue
        try:
            parsed: object = tomllib.loads(f"v = {raw}")["v"]
        except tomllib.TOMLDecodeError:
            parsed = raw
        servers.setdefault(parts[1], {})[parts[2]] = parsed
    return servers


def check(servers: dict[str, dict[str, object]]) -> list[str]:
    """Exit 1 like codex 0.174.0 when an entry has no transport; return the enabled names."""
    for name, entry in servers.items():
        if "url" not in entry and "command" not in entry:
            print(f"Error: failed to load bootstrap configuration: invalid transport in `mcp_servers.{name}`",
                  file=sys.stderr)
            raise SystemExit(1)
    return sorted(name for name, entry in servers.items() if entry.get("enabled", True) is not False)


def send(message: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def app_server(enabled: list[str]) -> None:
    for line in sys.stdin:
        message = json.loads(line)
        method, rid = message.get("method"), message.get("id")
        if rid is None:
            continue
        if method == "model/list":
            send({"id": rid, "result": {"data": [{"id": "stand-in-model", "isDefault": True,
                                                  "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                                                  "defaultReasoningEffort": "low"}]}})
        elif method in ("thread/start", "thread/resume"):
            send({"id": rid, "result": {"thread": {"id": "th_stand_in"}}})
        elif method == "turn/start":
            thread = "th_stand_in"
            send({"id": rid, "result": {"turn": {"id": "tu_stand_in"}}})
            send({"method": "item/completed", "params": {"threadId": thread, "item": {
                "type": "agentMessage", "phase": "final_answer", "text": " ".join(["ok", *enabled])}}})
            send({"method": "turn/completed", "params": {"threadId": thread, "turn": {"status": "completed"}}})
        else:
            send({"id": rid, "result": {}})


def main() -> None:
    argv = sys.argv[1:]
    log = os.environ.get("STAND_IN_CODEX_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
    if argv[:1] == ["--version"]:
        print("codex-cli 0.174.0-stand-in")
        return
    if argv[:2] == ["login", "status"]:
        print("Logged in using ChatGPT")
        return
    commands = [a for i, a in enumerate(argv) if a != "-c" and (i == 0 or argv[i - 1] != "-c")]
    enabled = check(merged_servers(argv))
    if commands[:2] == ["mcp", "list"]:
        print("\n".join(enabled))
    elif commands[:1] == ["app-server"]:
        app_server(enabled)
    else:
        print(f"stand-in codex: unknown command {commands}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
