"""Completion message for a local interactive Codex main session (stack decision 16, ADR 0015).

Ported from worker-hub `hub/notifications.py`. When a Codex CLI session assigns a top-level job over the
local listener, the gateway remembers the Codex thread id. After the job is stored `done`, `needs_input`, or
`failed`, it runs `codex queue --thread <id> --message <text>` once, so Codex starts a turn in that thread
and the lead calls `result`. The command is documented at https://learn.chatgpt.com/docs/cli/reference
("codex queue").

What Codex 0.174.0 sends over Streamable HTTP, seen in live run 6 on 2026-12-14 (the gateway reads it as data):

- Every request has the header `User-Agent: codex-mcp-client/<version>`.
- A `tools/call` `_meta` holds `x-codex-turn-metadata`, an object with `session_id`, `thread_id`, `turn_id`,
  `turn_trigger`, `thread_source`, `model`, and more, plus a top-level `threadId`.
- `turn_trigger` was `user` for a turn the user typed, `queue` for a turn that `codex queue` started, and
  `exec` for a `codex exec` run. `exec` has no one to message; `user` and `queue` are interactive turns.
- The `_meta` holds no `io.modelcontextprotocol/clientInfo`: Codex sends `{"name": "codex-mcp-client"}` only
  in `initialize`, which the stateless gateway does not keep. The key is still accepted when present.

Rule: a call is from Codex when `x-codex-turn-metadata` is an object with a non-empty `thread_id` and either
the `User-Agent` starts with `codex-mcp-client/` or the `_meta` client info is named `codex-mcp-client`.
It is eligible when its `turn_trigger` is a non-empty string other than `exec`.

Unverified: no official Codex page documents `x-codex-turn-metadata`, its `turn_trigger` values, or the
`User-Agent`; the rule rests on live run 6 and may change with a Codex release.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from typing import Any

CODEX_CLIENT = "codex-mcp-client"
CODEX_USER_AGENT = f"{CODEX_CLIENT}/"
CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
TURN_METADATA = "x-codex-turn-metadata"
SKIPPED_TRIGGERS = ("exec",)
QUEUE_TIMEOUT_S = 5.0
NOTIFY_STATES = ("done", "needs_input", "failed")


def _client_name(meta: dict[str, Any]) -> Any:
    client = meta.get(CLIENT_INFO)
    return client.get("name") if isinstance(client, dict) else meta.get(f"{CLIENT_INFO}.name")


def codex_thread(meta: dict[str, Any], user_agent: str | None = None) -> str | None:
    """The Codex thread id of an interactive Codex turn, or None for any other client or an `exec` run."""
    turn = meta.get(TURN_METADATA)
    if isinstance(turn, str):
        with suppress(ValueError):
            turn = json.loads(turn)
    if not isinstance(turn, dict):
        return None
    thread = turn.get("thread_id")
    if not isinstance(thread, str) or not thread.strip():
        return None
    from_codex = (user_agent or "").strip().startswith(CODEX_USER_AGENT) or _client_name(meta) == CODEX_CLIENT
    trigger = turn.get("turn_trigger")
    if not from_codex or not isinstance(trigger, str) or not trigger or trigger in SKIPPED_TRIGGERS:
        return None
    return thread.strip()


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
