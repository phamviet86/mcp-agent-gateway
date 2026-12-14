"""Completion message for a local interactive Codex main session (stack decision 16, ADR 0015).

Ported from worker-hub `hub/notifications.py`. When a Codex CLI session assigns a top-level job over the
local listener, the gateway remembers the Codex thread id. After the job is stored `done`, `needs_input`, or
`failed`, it runs `codex queue --thread <id> --message <text>` once, so Codex starts a turn in that thread
and the lead calls `result`. The command is documented at https://learn.chatgpt.com/docs/cli/reference
("codex queue"). The `_meta` keys come from what Codex sends on a tool call; the gateway reads them as data:

- `io.modelcontextprotocol/clientInfo`: `{"name": "codex-mcp-client", ...}` (the MCP 2026-07-28 key).
- `x-codex-turn-metadata`: an object with `thread_id` (or a top-level `threadId`) and `turn_trigger`;
  `turn_trigger = "exec"` marks a non-interactive `codex exec` run, which gets no message.

Unverified: no official Codex page documents `x-codex-turn-metadata` or that Codex puts its client info in
a tool call's `_meta`; worker-hub observed both. Live case T0602-70 checks them against a real Codex.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from typing import Any

CODEX_CLIENT = "codex-mcp-client"
CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
TURN_METADATA = "x-codex-turn-metadata"
QUEUE_TIMEOUT_S = 5.0
NOTIFY_STATES = ("done", "needs_input", "failed")


def codex_thread(meta: dict[str, Any]) -> str | None:
    """The Codex thread id of an interactive Codex turn, or None for any other client or an `exec` run."""
    client = meta.get(CLIENT_INFO)
    name = client.get("name") if isinstance(client, dict) else meta.get(f"{CLIENT_INFO}.name")
    turn = meta.get(TURN_METADATA)
    if isinstance(turn, str):
        with suppress(ValueError):
            turn = json.loads(turn)
    if name != CODEX_CLIENT or not isinstance(turn, dict):
        return None
    trigger = turn.get("turn_trigger")
    thread = meta.get("threadId") or turn.get("thread_id")
    if isinstance(trigger, str) and trigger and trigger != "exec" and isinstance(thread, str) and thread.strip():
        return thread.strip()
    return None


def codex_cli(path: str | None) -> str | None:
    """The configured `[runtimes.codex].cli` when it is an absolute path to an executable file."""
    if path and os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return None


def queue_message(name: str, session_id: str, state: str) -> str:
    return (f"MCP gateway session {name} ({session_id}) is {state}. "
            "Call the gateway result tool for this session.")


def queue_argv(cli: str, thread: str, name: str, session_id: str, state: str) -> list[str]:
    return [cli, "queue", "--thread", thread, "--message", queue_message(name, session_id, state)]


async def queue_codex(argv: list[str], env: dict[str, str] | None = None) -> None:
    """Run `codex queue` once with a 5 s limit; raise RuntimeError on a timeout or a non-zero exit."""
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, env=env, start_new_session=True)
    try:
        code = await asyncio.wait_for(process.wait(), QUEUE_TIMEOUT_S)
    except TimeoutError as exc:
        raise RuntimeError(f"codex queue timed out after {QUEUE_TIMEOUT_S:g} s") from exc
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if code:
        raise RuntimeError(f"codex queue exited with status {code}")
