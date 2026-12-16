#!/usr/bin/env python3
"""fake-agent: the program of the fake runtimes `fake` and `fake-bare` (contract 0607, "Fake runtimes").

Standard library only. It runs as a native subprocess of the gateway, in the job's `cwd`, in its own
process group, and speaks one JSON object per line on stdin and stdout:

  adapter -> agent: {"type": "turn", "job", "session", "text", "cwd", "resume", "capabilities"}
                    {"type": "steer", "text"}   {"type": "interrupt"}
                    {"type": "permission_response", "id", "decision"}   {"type": "stop_task", "task_id"}
  agent -> adapter: {"type": "started", "vendor_session_id"}   {"type": "activity"}
                    {"type": "event", "event": {...}}
                    {"type": "permission_request", "id", "command" | "path", "tool"}
                    {"type": "task_started", "task_id", "description"}
                    {"type": "task_notification", "task_id", "status"}
                    {"type": "result", "status", "answer", "usage"}   {"type": "error", "code", "message"}

Directives of the contract: echo, wait, sleep, events, ask, fail, write, run, request-write, request-run,
spawn-child, ignore-term, peer, peer-detach, probe-env, probe-cwd, probe-connectors, background. `write` and `run` act at once, as a vendor CLI does
when the user's own configuration allows the action; `request-write` and `request-run` first send a
permission request, as a vendor CLI does when its configuration says to ask, act only on `allow`, and
otherwise end the turn (stack decisions 11 and 12: the adapter answers `allow` only under `approvals = "auto"`).
`peer <runtime> <text>` calls the runtime tool `<runtime>` with the capability token, waits with `wait` until
the peer is final, and answers `peer: <answer>` (or `peer: error <code>`, or `peer: <state> <code>`);
`peer-detach <runtime> <text>` answers `started <job>` at once (contract 0607 version 5; they replace the 0.5.0
`delegate`). The turn message may carry `ask_first` (one permission request for that command before the
first directive) and `sleep_first` (seconds to sleep first); the fake adapter fills them from
`GW_FAKE_ASK_FIRST` and `GW_FAKE_SLEEP_FIRST`, because the child environment carries no `GW_*` variable.
Fake-only extensions for contract tests: `spawn <runtime> <text>` (same as `peer-detach`), `token-file <name>` (write GW_MCP_URL and GW_CAP_TOKEN to a file in cwd, so
a test can act as this worker), and `call <tool> <json>` (any gateway tool with the capability token).

`background <seconds> <name>` (stack decision 15) simulates a Claude Code background task: it starts
`sleep <seconds>` in a new session, so the agent's process-group kill does not reach it, writes its pid to
`<name>.pid` in cwd, and sends `task_started`. Like Claude Code, the agent sends its `result` while the task
still runs; when every task has ended it sends `task_notification` for each and, unless interrupted, a
second `result` with the final answer `background: <name> exit <code>` per task (the continuation turn). A
`stop_task` message kills the task and reports it `stopped`; an `interrupt` does not stop background tasks,
as the Claude Code interrupt does not.

`probe-connectors` answers `on` or `off`, the `[runtimes] connectors` value the fake
adapter launched the agent with, or `unset` when no adapter set it.

`fake-agent --version` prints the version; `fake-agent --delete <vendor_session_id>` removes a session.

Runtime management (contract 0607 version 7): when `FAKE_AGENT_VERSION_FILE` names a file, its content is the
version (`VERSION` when the file is missing or empty). `fake-agent update` prints the command, then writes
`FAKE_AGENT_NEXT_VERSION`, or the version with its last number raised by one, to that file and prints
`updated <old> -> <new>`; with `FAKE_AGENT_UPDATE_FAIL=1` it prints an error and exits 1 without a change. A
version that ends in `-broken` fails every turn with `runtime_failed`, so a contract check fails. These names
carry no `GW_` prefix, because the child environment drops every `GW_*` variable.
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

VERSION = "0.6.0"
QUESTION_HEADING = "Questions for the lead"
SESSION_DIR = ".fake-sessions"
INDEX = Path(os.environ.get("HOME", "/tmp")) / ".fake-agent-index"
OUT_LOCK = threading.Lock()
KNOWN = ("echo", "wait", "sleep", "events", "ask", "fail", "write", "run", "request-write", "request-run",
         "spawn-child", "ignore-term", "peer", "peer-detach", "probe-env", "probe-cwd", "probe-connectors", "spawn",
         "token-file",
         "call", "background")
WAIT_SLICE_S = 5          # one `wait` call per slice, so an interrupt is noticed between calls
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


class Background:
    """Background tasks of the turn: processes in their own session, watched by one thread each."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.procs: dict[str, subprocess.Popen[bytes]] = {}
        self.outcomes: dict[str, tuple[str, str, int | None]] = {}   # task id -> (name, status, exit code)
        self.names: dict[str, str] = {}
        self.stopping: set[str] = set()
        self.idle = threading.Event()
        self.idle.set()

    def start(self, name: str, seconds: str, cwd: str) -> str:
        task_id = f"bg-{secrets.token_hex(4)}"
        proc = subprocess.Popen(["sleep", seconds or "1"], cwd=cwd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        (Path(cwd) / f"{name}.pid").write_text(str(proc.pid))
        with self.lock:
            self.procs[task_id] = proc
            self.names[task_id] = name
            self.idle.clear()
        send({"type": "task_started", "task_id": task_id, "description": f"background {name}"})
        threading.Thread(target=self._watch, args=(task_id, proc), daemon=True).start()
        return task_id

    def _watch(self, task_id: str, proc: subprocess.Popen[bytes]) -> None:
        code = proc.wait()
        with self.lock:
            status = "stopped" if task_id in self.stopping else ("completed" if code == 0 else "failed")
            self.outcomes[task_id] = (self.names[task_id], status, code)
            # the notification goes out before the turn may answer, as Claude Code sends it first
            send({"type": "task_notification", "task_id": task_id, "status": status})
            self.procs.pop(task_id, None)
            if not self.procs:
                self.idle.set()

    def stop(self, task_id: str) -> None:
        with self.lock:
            proc = self.procs.get(task_id)
            if proc is None:
                return
            self.stopping.add(task_id)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


BACKGROUND = Background()


class Inbox:
    """Reads stdin on a thread so long directives notice steer and interrupt messages."""

    def __init__(self) -> None:
        self.messages: queue.Queue[dict | None] = queue.Queue()
        self.steers: list[str] = []
        self.interrupted = threading.Event()
        self.released = threading.Event()
        self.closed = threading.Event()      # stdin reached EOF: the adapter is gone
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
            elif kind == "stop_task":
                BACKGROUND.stop(str(message.get("task_id", "")))
            elif kind == "permission_response":
                with self.cond:
                    self.permissions[int(message.get("id", 0))] = str(message.get("decision", "deny"))
                    self.cond.notify_all()
            else:
                self.messages.put(message)
        self.messages.put(None)
        self.closed.set()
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


def parse_body(raw: bytes, content_type: str) -> dict:
    """A JSON-RPC response from a JSON body or from the last `data:` line of an SSE stream."""
    if "text/event-stream" not in content_type:
        return json.loads(raw)
    payload: dict = {}
    for line in raw.decode(errors="replace").splitlines():
        if line.startswith("data:"):
            payload = json.loads(line[5:].strip())
    return payload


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
        with opener.open(request, timeout=150) as resp:
            data = parse_body(resp.read(), resp.headers.get("Content-Type", ""))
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


def current_version() -> str:
    path = os.environ.get("FAKE_AGENT_VERSION_FILE")
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            return text
    return VERSION


def next_version(version: str) -> str:
    head, _, last = version.partition("-")[0].rpartition(".")
    return f"{head}.{int(last) + 1}" if head and last.isdigit() else f"{version}.1"


def update() -> int:
    """`fake-agent update`: the stand-in for `claude update`, `codex update`, and `agy update`."""
    path = os.environ.get("FAKE_AGENT_VERSION_FILE")
    old = current_version()
    if os.environ.get("FAKE_AGENT_UPDATE_FAIL") == "1":
        print(f"fake-agent {old}: update failed (FAKE_AGENT_UPDATE_FAIL=1)", file=sys.stderr)
        return 1
    if not path:
        print(f"fake-agent is up to date ({old})")
        return 0
    new = os.environ.get("FAKE_AGENT_NEXT_VERSION") or next_version(old)
    Path(path).write_text(new + "\n", encoding="utf-8")
    print(f"updated {old} -> {new}")
    return 0


def run_turn(turn: dict, inbox: Inbox) -> None:
    cwd = os.getcwd()
    if current_version().endswith("-broken"):
        send({"type": "started", "vendor_session_id": f"fake-{secrets.token_hex(8)}"})
        send({"type": "error", "code": "runtime_failed", "message": f"fake-agent {current_version()} is broken"})
        return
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
        if turn.get("sleep_first"):
            end = time.time() + float(turn["sleep_first"])
            while time.time() < end:
                inbox.tick(min(1.0, max(0.05, end - time.time())))
        if turn.get("ask_first"):
            request_id += 1
            command = str(turn["ask_first"])
            if inbox.ask(request_id, command=command) == "allow":
                code = run_command(inbox, cwd, command)
                event("command", command=command, exit_code=code)
                answer.append(f"run: {command} exit {code}")
            else:
                answer.append(f"request-run: {command} not approved")
                lines = []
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
            elif word in ("peer", "peer-detach", "spawn"):
                runtime, _, peer_text = rest.partition(" ")
                if not os.environ.get("GW_CAP_TOKEN"):
                    answer.append("unset token")
                    continue
                res = mcp_call(runtime, {"name": f"{runtime}-{secrets.token_hex(3)}",
                                         "task": peer_text.replace("\\n", "\n")})
                if res.get("isError"):
                    answer.append(f"peer: error {error_code(res)}")
                    continue
                peer_job = (res.get("structuredContent") or {}).get("job")
                event("tool_call", tool=f"gateway/{runtime}", data={"peer_job": peer_job})
                if word != "peer":
                    answer.append(f"started {peer_job}")
                    continue
                record: dict = {}
                while True:
                    final = mcp_call("wait", {"jobs": [peer_job], "timeout_s": WAIT_SLICE_S})
                    out = final.get("structuredContent") or {}
                    if final.get("isError") or out.get("finished"):
                        record = (out.get("finished") or [{}])[0]
                        break
                    inbox.tick(0.05)
                if final.get("isError"):
                    answer.append(f"peer: error {error_code(final)}")
                elif record.get("state") == "done":
                    answer.append(f"peer: {record.get('answer', '')}")
                else:
                    answer.append(f"peer: {record.get('state')} {(record.get('error') or {}).get('code')}")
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
            elif word == "probe-connectors":
                # what the fake adapter launched this process with: the runtime's own
                # connectors "on" or "off", from FAKE_AGENT_CONNECTORS, which carries no GW_ prefix
                answer.append(os.environ.get("FAKE_AGENT_CONNECTORS", "unset"))
            elif word == "background":
                seconds, _, name = rest.partition(" ")
                BACKGROUND.start(name.strip() or "bg", seconds, cwd)
                answer.append(f"background: {name.strip() or 'bg'} started")
    except Interrupted:
        send({"type": "result", "status": "interrupted", "answer": "\n".join(answer),
              "usage": {"input_tokens": 1, "output_tokens": 1}})
        finish_background(inbox)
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
    finish_background(inbox)


def finish_background(inbox: Inbox) -> None:
    """Stay alive until every background task ended; then, unless interrupted, answer in a continuation turn.

    Claude Code sends its turn's result while background tasks still run and wakes the model for a new turn
    when they end; this mirrors that, so the adapter must keep the turn open (stack decision 15).
    """
    with BACKGROUND.lock:
        started = bool(BACKGROUND.procs or BACKGROUND.outcomes)
    if not started:
        return
    while not BACKGROUND.idle.wait(1.0):
        if inbox.closed.is_set():   # the adapter stopped listening: the task is left running, as work is lost
            return
        send({"type": "activity"})
    if inbox.interrupted.is_set():
        return
    with BACKGROUND.lock:
        lines = [f"background: {name} exit {code}" for name, _status, code in BACKGROUND.outcomes.values()]
    final_text = "\n".join(lines)
    event("agent_message", text=final_text)
    send({"type": "result", "status": "completed", "answer": final_text,
          "usage": {"input_tokens": 1, "output_tokens": 1}})


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--version":
        print(f"fake-agent {current_version()}")
        return 0
    if len(sys.argv) == 2 and sys.argv[1] == "update":
        return update()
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
