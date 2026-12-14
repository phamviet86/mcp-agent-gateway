#!/usr/bin/env python3
"""fake-agent: the program of the fake runtimes `fake` and `fake-bare` (contract 0607, "Fake runtimes").

Standard library only. It runs as a native subprocess of the gateway, in the job's `cwd`, in its own
process group, and speaks one JSON object per line on stdin and stdout:

  adapter -> agent: {"type": "turn", "job", "session", "text", "cwd", "resume", "capabilities"}
                    {"type": "steer", "text"}   {"type": "interrupt"}
                    {"type": "permission_response", "id", "decision"}
  agent -> adapter: {"type": "started", "vendor_session_id"}   {"type": "activity"}
                    {"type": "event", "event": {...}}
                    {"type": "permission_request", "id", "command" | "path", "tool"}
                    {"type": "result", "status", "answer", "usage"}   {"type": "error", "code", "message"}

Directives of the contract: echo, wait, sleep, events, ask, fail, write, run, request-write, request-run,
spawn-child, ignore-term, delegate, probe-env, probe-cwd. `write` and `run` act at once, as a vendor CLI does
when the user's own configuration allows the action; `request-write` and `request-run` first send a
permission request, as a vendor CLI does when its configuration says to ask, act only on `allow`, and
otherwise end the turn (stack decisions 11 and 12: the adapter answers `allow` only under `approvals = "auto"`). Fake-only extensions for contract tests: `spawn <runtime> <text>`
(delegate without waiting), `token-file <name>` (write GW_MCP_URL and GW_CAP_TOKEN to a file in cwd, so
a test can act as this worker), and `call <tool> <json>` (any gateway tool with the capability token).

`fake-agent --version` prints the version; `fake-agent --delete <vendor_session_id>` removes a session.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.4.0"
QUESTION_HEADING = "Questions for the lead"
SESSION_DIR = ".fake-sessions"
INDEX = Path(os.environ.get("HOME", "/tmp")) / ".fake-agent-index"
OUT_LOCK = threading.Lock()
KNOWN = ("echo", "wait", "sleep", "events", "ask", "fail", "write", "run", "request-write", "request-run",
         "spawn-child", "ignore-term", "delegate", "probe-env", "probe-cwd", "spawn", "token-file", "call")
FINAL = ("done", "needs_input", "failed", "interrupted")


def send(message: dict) -> None:
    with OUT_LOCK:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def event(kind: str, **fields: object) -> None:
    send({"type": "event", "event": {"kind": kind, **fields}})


class Interrupted(Exception):
    pass


class TurnFailed(Exception):
    pass


class Inbox:
    """Reads stdin on a thread so long directives notice steer and interrupt messages."""

    def __init__(self) -> None:
        self.messages: queue.Queue[dict | None] = queue.Queue()
        self.steers: list[str] = []
        self.interrupted = threading.Event()
        self.released = threading.Event()
        self.permissions: dict[int, str] = {}
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            kind = message.get("type")
            if kind == "steer":
                text = str(message.get("text", ""))
                self.steers.append(text)
                if text.strip() == "release":
                    self.released.set()
            elif kind == "interrupt":
                self.interrupted.set()
            elif kind == "permission_response":
                with self.cond:
                    self.permissions[int(message.get("id", 0))] = str(message.get("decision", "deny"))
                    self.cond.notify_all()
            else:
                self.messages.put(message)
        self.messages.put(None)
        self.interrupted.set()

    def tick(self, seconds: float = 1.0) -> None:
        if self.interrupted.wait(seconds):
            raise Interrupted()
        send({"type": "activity"})

    def ask(self, request_id: int, **fields: str) -> str:
        send({"type": "permission_request", "id": request_id, **fields})
        with self.cond:
            while request_id not in self.permissions:
                if self.interrupted.is_set():
                    raise Interrupted()
                self.cond.wait(0.2)
            return self.permissions.pop(request_id)


def mcp_call(tool: str, arguments: dict) -> dict:
    """Call a gateway tool on GW_MCP_URL with GW_CAP_TOKEN, revision 2026-07-28."""
    url, token = os.environ.get("GW_MCP_URL"), os.environ.get("GW_CAP_TOKEN")
    body = {"jsonrpc": "2.0", "id": secrets.randbelow(10**9), "method": "tools/call",
            "params": {"name": tool, "arguments": arguments,
                       "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                 "io.modelcontextprotocol/clientCapabilities": {},
                                 "io.modelcontextprotocol/clientInfo": {"name": "fake-agent", "version": VERSION}}}}
    request = urllib.request.Request(str(url), data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return {"isError": True, "structuredContent": {"error": {"code": f"http_{exc.code}", "message": ""}}}
    except OSError as exc:
        return {"isError": True, "structuredContent": {"error": {"code": "unreachable", "message": str(exc)}}}
    if "error" in data:
        return {"isError": True, "structuredContent": {"error": {"code": str(data["error"].get("code")),
                                                                   "message": data["error"].get("message")}}}
    return data.get("result", {})


def error_code(res: dict) -> str:
    return str(((res.get("structuredContent") or {}).get("error") or {}).get("code", "error"))


def run_command(inbox: Inbox, cwd: str, command: str) -> int:
    proc = subprocess.Popen(["sh", "-c", command], cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while proc.poll() is None:
        if inbox.interrupted.wait(0.1):
            proc.kill()
            proc.wait()
            raise Interrupted()
    return int(proc.returncode)


def session_file(cwd: str, vendor: str) -> Path:
    return Path(cwd) / SESSION_DIR / f"{vendor}.json"


def delete_session(vendor: str) -> None:
    pointer = INDEX / vendor
    if pointer.exists():
        session_file(pointer.read_text().strip(), vendor).unlink(missing_ok=True)
        pointer.unlink(missing_ok=True)


def run_turn(turn: dict, inbox: Inbox) -> None:
    cwd = os.getcwd()
    text = str(turn.get("text", ""))
    capabilities = set(turn.get("capabilities") or [])
    vendor = turn.get("resume") if "resume" in capabilities else None
    turns = 1
    answer: list[str] = []
    if vendor and session_file(cwd, vendor).exists():
        state = json.loads(session_file(cwd, vendor).read_text())
        turns = int(state.get("turns", 0)) + 1
        answer.append(f"resumed: {turns}")
    else:
        vendor = f"fake-{secrets.token_hex(8)}"
    session_file(cwd, vendor).parent.mkdir(parents=True, exist_ok=True)
    session_file(cwd, vendor).write_text(json.dumps({"turns": turns}))
    INDEX.mkdir(parents=True, exist_ok=True)
    (INDEX / vendor).write_text(cwd)
    send({"type": "started", "vendor_session_id": vendor})

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not any(line.split(" ", 1)[0] in KNOWN for line in lines):
        lines = [f"echo {text}"]
    request_id = 0
    try:
        for line in lines:
            word, _, rest = line.partition(" ")
            if word == "echo":
                event("agent_message", text=f"echo: {rest}")
                answer.append(f"echo: {rest}")
            elif word == "wait":
                while not inbox.released.is_set():
                    inbox.tick(1.0)
            elif word == "sleep":
                end = time.time() + float(rest or "1")
                while time.time() < end:
                    inbox.tick(min(1.0, max(0.05, end - time.time())))
            elif word == "events":
                for n in range(int(rest or "1")):
                    event("agent_message", text=f"event {n + 1}")
                answer.append(f"events: {rest}")
            elif word == "ask":
                answer.append(f"## {QUESTION_HEADING}\n\n- {rest}")
            elif word == "fail":
                raise TurnFailed(rest or "failed")
            elif word in ("write", "request-write"):
                path, _, content = rest.partition(" ")
                if word == "request-write":
                    request_id += 1
                    if inbox.ask(request_id, path=path, tool="Write") != "allow":
                        answer.append(f"request-write: {path} not approved")
                        break
                target = Path(cwd) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
                event("file_change", path=path, change="add")
                answer.append(f"write: {path}")
            elif word in ("run", "request-run"):
                if word == "request-run":
                    request_id += 1
                    if inbox.ask(request_id, command=rest) != "allow":
                        answer.append(f"request-run: {rest} not approved")
                        break
                code = run_command(inbox, cwd, rest)
                event("command", command=rest, exit_code=code)
                answer.append(f"run: {rest} exit {code}")
            elif word == "spawn-child":
                child = subprocess.Popen(["sleep", rest or "600"], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
                answer.append(f"spawn-child: {child.pid}")
                event("tool_call", tool="spawn-child", data={"pid": child.pid})
            elif word == "ignore-term":
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                answer.append("ignore-term")
            elif word in ("delegate", "spawn"):
                runtime, _, child_text = rest.partition(" ")
                if not os.environ.get("GW_CAP_TOKEN"):
                    answer.append("unset token")
                    continue
                res = mcp_call("assign", {"runtime": runtime, "name": f"{runtime}-{secrets.token_hex(3)}",
                                          "text": child_text.replace("\\n", "\n")})
                if res.get("isError"):
                    answer.append(f"{word}: error {error_code(res)}")
                    continue
                child_job = (res.get("structuredContent") or {}).get("job")
                event("tool_call", tool="gateway/assign", data={"child_job": child_job})
                if word == "spawn":
                    answer.append(f"spawn: {child_job}")
                    continue
                while True:
                    final = mcp_call("result", {"job": child_job})
                    record = final.get("structuredContent") or {}
                    if final.get("isError") or record.get("state") in FINAL:
                        break
                    inbox.tick(0.5)
                if final.get("isError"):
                    answer.append(f"delegate: error {error_code(final)}")
                elif record.get("state") == "done":
                    answer.append(f"delegate: {record.get('answer', '')}")
                else:
                    answer.append(f"delegate: {record.get('state')} {(record.get('error') or {}).get('code')}")
            elif word == "token-file":
                target = Path(cwd) / (rest or "token.json")
                target.write_text(json.dumps({"url": os.environ.get("GW_MCP_URL"),
                                              "token": os.environ.get("GW_CAP_TOKEN")}))
                answer.append(f"token-file: {rest}")
            elif word == "call":
                tool, _, args = rest.partition(" ")
                if not os.environ.get("GW_CAP_TOKEN"):
                    answer.append("unset token")
                    continue
                res = mcp_call(tool, json.loads(args or "{}"))
                answer.append(f"call {tool}: " + (f"error {error_code(res)}" if res.get("isError")
                                                  else json.dumps(res.get("structuredContent"), sort_keys=True)))
            elif word == "probe-env":
                answer.append("set" if os.environ.get(rest) else "unset")
            elif word == "probe-cwd":
                answer.append(cwd)
    except Interrupted:
        send({"type": "result", "status": "interrupted", "answer": "\n".join(answer),
              "usage": {"input_tokens": 1, "output_tokens": 1}})
        return
    except TurnFailed as exc:
        send({"type": "error", "code": "runtime_failed", "message": str(exc)})
        return
    for steered in inbox.steers:
        answer.append(f"steered: {steered}")
    final_text = "\n".join(answer)
    event("agent_message", text=final_text)
    event("usage", usage={"input_tokens": 1, "output_tokens": 1})
    send({"type": "result", "status": "completed", "answer": final_text,
          "usage": {"input_tokens": 1, "output_tokens": 1}})


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        print(f"fake-agent {VERSION}")
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--delete":
        delete_session(sys.argv[2])
        return 0
    inbox = Inbox()
    turn = inbox.messages.get()
    if not turn or turn.get("type") != "turn":
        return 2
    run_turn(turn, inbox)
    return 0


if __name__ == "__main__":
    sys.exit(main())
