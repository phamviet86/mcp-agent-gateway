"""The tools of contract 0602 version 7: the simple set and the full set, with names, scopes, schemas,
annotations, and descriptions, in the fixed `tools/list` order.

Contract: stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md

The simple set (ADR 0020) is one runtime tool per configured runtime, named after its `[runtimes.<name>]`
table, then `wait`, `status`, `stop`, `reply`, and, for client keys only, `runtimes` (ADR 0024). The full set
is the 12 tools of ADR 0007. A key sees one set; a worker's capability token always sees the simple set
without `runtimes`. The descriptions explain the lead workflow to the
client model: the gateway is a pool of workers, the client session is the team lead.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

NAME = r"^[a-z0-9][a-z0-9-]{0,39}$"
JOB = r"^job_[0-9a-f]{16}$"
TEAM = r"^[0-9]+\.[0-9]+$"
PRODUCTION_RUNTIMES = ("claude", "codex", "antigravity", "opencode")
SIMPLE_TOOLS = ("wait", "status", "stop", "reply", "runtimes")   # `runtimes`: client keys only (ADR 0024)
RUNTIME_TITLES = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "opencode": "OpenCode",
                  "fake": "the fake test agent", "fake-bare": "the bare fake test agent"}
WAIT_MAX_S = 90   # one call stays well under 100 s: proxies cap a request (MCP service layout v2)
WAIT_DEFAULT_S = 60


def obj(properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": properties or {}}
    if required:
        schema["required"] = required
    return schema


ERROR = {"type": "object", "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
         "required": ["code", "message"]}
JOB_RECORD_PROPS = {
    "job": {"type": "string"}, "session": {"type": "string"}, "name": {"type": ["string", "null"]},
    "state": {"type": "string"}, "answer": {"type": ["string", "null"]}, "questions": {"type": "array"},
    "error": {"type": ["object", "null"]}, "runtime": {"type": ["string", "null"]},
    "model": {"type": ["string", "null"]}, "effort": {"type": ["string", "null"]}, "cwd": {"type": ["string", "null"]},
    "label": {"type": ["string", "null"]}, "team": {"type": ["string", "null"]},
    "started_by": {"type": ["object", "null"]}, "peer_jobs": {"type": "array"},
    "root_job": {"type": "string"}, "parent_job": {"type": ["string", "null"]},
    "created_at": {"type": ["string", "null"]}, "started_at": {"type": ["string", "null"]},
    "finished_at": {"type": ["string", "null"]}, "deadline_at": {"type": ["string", "null"]},
    "seconds_since_last_event": {"type": ["number", "null"]}, "latest_message": {"type": ["string", "null"]},
    "usage": {"type": "object"}, "jobs": {"type": "array", "items": {"type": "string"}},
    "warnings": {"type": "array"}, "next": {"type": "string"}, "notification": {"type": "string"},
    "method": {"type": "string"},
}
TEAM_JOB_PROPS = {"job": {"type": "string"}, "label": {"type": ["string", "null"]}, "session": {"type": "string"},
                  "name": {"type": ["string", "null"]}, "runtime": {"type": ["string", "null"]},
                  "state": {"type": "string"}, "started_by": {"type": ["string", "null"]},
                  "summary": {"type": "string", "maxLength": 80},
                  "created_at": {"type": ["string", "null"]}, "updated_at": {"type": ["string", "null"]}}


def out(props: dict[str, Any]) -> dict[str, Any]:
    """Output schemas allow the error shape too, because business failures return `structuredContent.error`."""
    return {"type": "object", "properties": {**props, "error": {"type": ["object", "null"]}}}


@dataclass(frozen=True)
class ToolDef:
    name: str
    scope: str            # read | run
    task_capable: bool
    worker: bool          # a capability token may call it (exactly the simple set)
    annotations: dict[str, Any]
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    tool_set: str = "full"            # simple | full (contract 0602 version 5, ADR 0020) | both (the file tools)
    runtime: str | None = None        # set on a runtime tool: the runtime it starts

    def listing(self, revision: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": self.name, "description": self.description,
                                 "inputSchema": self.input_schema, "outputSchema": self.output_schema,
                                 "annotations": self.annotations}
        if self.task_capable and revision == "2025-11-25":
            entry["execution"] = {"taskSupport": "optional"}
        return entry


def runtime_tool(name: str) -> ToolDef:
    """The runtime tool `name`: `assign` with `runtime` fixed and `text` named `task`."""
    title = RUNTIME_TITLES.get(name, name)
    team = {"type": "string", "pattern": TEAM,
            "description": "Team label from the first receipt of this session, such as 1.2; omit on the first "
                           "call to open a team"}
    description = (
        f"Give a task to a {title} worker. The gateway is your pool of coding workers on its host and you are "
        "the team lead: give each task to the worker that suits it, and run independent tasks in parallel, "
        "one session per task. "
        "First call of this conversation: omit team, and give name (a short kebab-case session name); the "
        "receipt opens your team and names its label, such as 1.2. Give cwd (an absolute project folder) to work "
        "on an existing project; later new sessions of the team without cwd keep working in that folder until "
        "you name another, such as the team folder to go back. A team that never named one works in its shared folder, which the receipt's cwd names and every worker of "
        "the team shares, and which the gateway deletes some days after the team's last job. "
        "Pass team with that label in every later call of this conversation. "
        "Continue a worker's session with session instead of name. "
        "The call returns at once with a job handle and a label such as 1.2/3, while the worker runs in the "
        "background: call wait(jobs) to block for the result, or keep working and read it later with "
        "status(job). Send a running or finished worker more text with reply. "
        "A worker that calls this tool starts a peer in its own team; its cwd defaults to the worker's.")
    return ToolDef(name, "run", True, True, {"openWorldHint": True}, description,
                   obj({
                       "task": {"type": "string", "minLength": 1, "maxLength": 100000,
                                "description": "What the worker should do; it sees nothing else of this "
                                               "conversation, so include the context it needs"},
                       "cwd": {"type": "string", "minLength": 1, "maxLength": 4096,
                               "description": "Absolute project folder of a new session; omit it to use the "
                                              "team's current folder: the last one named, else its shared folder"},
                       "name": {"type": "string", "pattern": NAME},
                       "session": {"type": "string",
                                   "description": "Name or id of an existing session of this runtime; makes this "
                                                  "a follow-up"},
                       "model": {"type": "string", "maxLength": 100},
                       "effort": {"type": "string", "maxLength": 20},
                       "timeout_s": {"type": "integer", "minimum": 60},
                       "team": team,
                   }, ["task"]),
                   out(JOB_RECORD_PROPS), tool_set="simple", runtime=name)


def simple_tools() -> list[ToolDef]:
    """`wait`, `status`, `stop`, `reply`, and `runtimes` (not for workers), in contract order."""
    job = {"type": "string", "pattern": JOB}
    team = {"type": "string", "pattern": TEAM, "description": "Team label"}
    return [
        ToolDef("wait", "read", False, True, {"readOnlyHint": True},
                "Block until jobs end, for up to timeout_s seconds (default 60, at most 90). Give jobs (1 to 8 "
                "job handles) or team (a team label: every job of the team, including jobs that start while you "
                "wait). mode all returns when every job is final, mode any when the first one is. Returns the "
                "finished job records with their answers, the handles still running, and timed_out. Call it "
                "again while running is not empty, or work on and check later with status.",
                obj({"jobs": {"type": "array", "minItems": 1, "maxItems": 8, "items": job},
                     "team": team,
                     "timeout_s": {"type": "integer", "minimum": 1, "maximum": WAIT_MAX_S,
                                   "default": WAIT_DEFAULT_S},
                     "mode": {"type": "string", "enum": ["all", "any"], "default": "all"}}),
                out({"finished": {"type": "array", "items": {"type": "object"}},
                     "running": {"type": "array", "items": {"type": "string"}},
                     "timed_out": {"type": "boolean"}}),
                tool_set="simple"),
        ToolDef("status", "read", False, True, {"readOnlyHint": True},
                "Read jobs without waiting. job: that job's record with its answer, questions, error, and the "
                "peers it started. team: every job of the team, oldest first, with label, runtime, state, and "
                "who started it. Neither: your teams, newest first, with their queued and running jobs, so you "
                "can find a team label again.",
                obj({"job": job, "team": team}),
                out({**JOB_RECORD_PROPS, "team": {"type": ["string", "null"]},
                     "jobs": {"type": "array", "items": {"type": ["object", "string"]}},
                     "teams": {"type": "array", "items": {"type": "object"}}}),
                tool_set="simple"),
        ToolDef("stop", "run", False, True, {"destructiveHint": True},
                "End one job (job), or every queued and running job of a team (team, client only). A queued job "
                "is dropped and a running one interrupted; other jobs keep running. A worker can stop only the "
                "peers it started.",
                obj({"job": job, "team": team}),
                out({"method": {"type": "string"}, "interrupted": {"type": "array", "items": {"type": "string"}},
                     "dropped": {"type": "array", "items": {"type": "string"}}}),
                tool_set="simple"),
        ToolDef("reply", "run", False, True, {"destructiveHint": False},
                "Send text to a worker: steer its running job when its runtime can steer, else queue a follow-up "
                "turn in the same session, which keeps its context. Use it to answer a worker's questions, pass "
                "one worker's result to another, or correct course. Give job or session.",
                obj({"job": job, "session": {"type": "string"},
                     "text": {"type": "string", "minLength": 1, "maxLength": 20000}}, ["text"]),
                out(JOB_RECORD_PROPS),
                tool_set="simple"),
        ToolDef("runtimes", "read", False, False, {"readOnlyHint": True},
                "List the worker runtimes: CLI path, installed version, login, whether each is enabled and why "
                "not, the result of its contract check with the gateway (contract_state ok, failed, or "
                "unchecked, when it ran, on which CLI version, and why it failed), and its models with their "
                "efforts and default, plus usage windows when available. Use it to pick a runtime and model before you "
                "start a worker.",
                obj(),
                out({"runtimes": {"type": "object"}, "warnings": {"type": "array"}}),
                tool_set="simple"),
    ]


def full_tools(runtime_names: Sequence[str] = PRODUCTION_RUNTIMES) -> list[ToolDef]:
    """The 12 tools of the full set in contract order; the `runtime` enum lists the configured runtimes."""
    runtimes = list(runtime_names) or list(PRODUCTION_RUNTIMES)
    session = {"type": "string", "minLength": 1, "maxLength": 100}
    return [
        ToolDef("assign", "run", True, False, {"openWorldHint": True},
                "Submit a job to a new session (name required; opens a new team; without cwd it works in "
                "the team's shared folder) or to an existing "
                "session (session; joins its team). Returns a receipt or a task at once; poll result(job) until "
                "the state is done, needs_input, failed, or interrupted.",
                obj({
                    "text": {"type": "string", "minLength": 1, "maxLength": 100000},
                    "session": {**session, "description": "Name or id of an existing session; makes this a follow-up"},
                    "name": {"type": "string", "pattern": NAME},
                    "cwd": {"type": "string", "minLength": 1, "maxLength": 4096},
                    "runtime": {"type": "string", "enum": runtimes},
                    "model": {"type": "string", "maxLength": 100},
                    "effort": {"type": "string", "maxLength": 20},
                    "timeout_s": {"type": "integer", "minimum": 60},
                    "budget_s": {"type": "integer", "minimum": 60},
                    "caller_label": {"type": "string", "maxLength": 80},
                }, ["text"]),
                out(JOB_RECORD_PROPS)),
        ToolDef("steer", "run", False, False, {"destructiveHint": False},
                "Add a message to the running turn of a session.",
                obj({"session": session, "text": {"type": "string", "minLength": 1, "maxLength": 20000}},
                    ["session", "text"]),
                out({"job": {"type": "string"}, "method": {"type": "string"}})),
        ToolDef("interrupt", "run", False, False, {"destructiveHint": True},
                "Stop the running turn of a session and, with cascade, every running peer it started, directly or "
                "through other peers; queued jobs stay.",
                obj({"session": session, "cascade": {"type": "boolean", "default": True}}, ["session"]),
                out({"job": {"type": "string"}, "method": {"type": "string"},
                     "interrupted": {"type": "array", "items": {"type": "string"}}})),
        ToolDef("list", "read", False, False, {"readOnlyHint": True},
                "List your sessions, newest activity first. Filter by cwd; archived lists archived sessions.",
                obj({"all": {"type": "boolean", "default": False}, "archived": {"type": "boolean", "default": False},
                     "cwd": {"type": "string", "maxLength": 4096}}),
                out({"sessions": {"type": "array", "items": {"type": "object"}}})),
        ToolDef("result", "read", False, False, {"readOnlyHint": True},
                "Return a job record by job id, or a session's latest job with all its job ids. Never waits.",
                obj({"job": {"type": "string", "pattern": JOB}, "session": session}),
                out(JOB_RECORD_PROPS)),
        ToolDef("transcript", "read", False, False, {"readOnlyHint": True},
                "Read a session's events, redacted; page with since.",
                obj({"session": session, "since": {"type": "integer", "minimum": 0},
                     "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                     "job": {"type": "string", "pattern": JOB}}, ["session"]),
                out({"events": {"type": "array"}, "next": {"type": ["integer", "null"]}, "more": {"type": "boolean"}})),
        ToolDef("archive", "run", False, False, {"idempotentHint": True, "destructiveHint": False},
                "Hide an idle session.",
                obj({"session": session}, ["session"]),
                out({"session": {"type": "string"}, "method": {"type": "string"}, "warning": {"type": "string"}})),
        ToolDef("unarchive", "run", False, False, {"idempotentHint": True, "destructiveHint": False},
                "Restore an archived session.",
                obj({"session": session}, ["session"]),
                out({"session": {"type": "string"}, "method": {"type": "string"}, "warning": {"type": "string"}})),
        ToolDef("delete", "run", False, False, {"destructiveHint": True},
                "Remove an idle session with its jobs and events; files in cwd are never touched.",
                obj({"session": session}, ["session"]),
                out({"session": {"type": "string"}, "method": {"type": "string"}, "warning": {"type": "string"}})),
        ToolDef("prune", "run", False, False, {"destructiveHint": False},
                "Archive sessions idle longer than older_than hours and stop leftover process groups; never deletes.",
                obj({"older_than": {"type": "number", "minimum": 0, "default": 24}}),
                out({"archived": {"type": "array"}, "stopped_process_groups": {"type": "array"},
                     "warnings": {"type": "array"}})),
        ToolDef("catalog", "read", False, False, {"readOnlyHint": True},
                "List runtimes with version, login status, contract check state, capabilities, models, efforts, usage, "
                "team limits, whether peers are on, allowed roots, the folder of the team folders, and the revision "
                "in use.",
                obj(),
                out({"runtimes": {"type": "object"}, "limits": {"type": "object"}, "peers": {"type": "boolean"},
                     "allowed_roots": {"type": "array"}, "workspace_root": {"type": ["string", "null"]},
                     "revision": {"type": "string"}, "tasks": {"type": "boolean"},
                     "paused": {"type": "boolean"}, "warnings": {"type": "array"}})),
        ToolDef("peers", "read", False, False, {"readOnlyHint": True},
                "List the jobs of the peer chain that job belongs to, with who started each, and the remaining "
                "team limits.",
                obj({"job": {"type": "string", "pattern": JOB}}, ["job"]),
                out({"root_job": {"type": "string"}, "team": {"type": ["string", "null"]},
                     "jobs": {"type": "array"}, "remaining": {"type": "object"}})),
    ]

FILE_TOOLS = ("upload", "download", "files")   # the file channel: in both tool sets, for client keys only


def file_tools() -> list[ToolDef]:
    """`upload`, `download`, and `files`: the file channel beside the 12 and the simple tools; tool set `both`.

    They are left out of the list when `[files].enabled` is false. A worker never has them: it reads and writes
    the team folder directly.
    """
    team = {"type": "string", "pattern": TEAM, "description": "Team label, such as 1.2"}
    path = {"type": "string", "minLength": 1, "maxLength": 1024,
            "description": "Path relative to the team's current folder, such as input/data.csv; no .. segments"}
    return [
        ToolDef("upload", "run", False, False, {"destructiveHint": True, "idempotentHint": False},
                "Put a file into a team's current folder, where its workers read it: the folder of the newest "
                "project the team works in, else its shared team folder. With content (base64, small files "
                "only) the file is written at once and the result names path, size, and digest. Without content "
                "the result is a one-time ticket: send the raw file with HTTP PUT to its url, or open form_url "
                "in a browser to pick the file there. A ticket works once, until expiresAt, up to maxSize "
                "bytes. An existing file is refused unless overwrite is true.",
                obj({"team": team, "path": path,
                     "content": {"type": "string", "description": "Base64 of the file, for a small file; omit it "
                                                                  "to get an upload ticket instead"},
                     "overwrite": {"type": "boolean", "default": False}}, ["team", "path"]),
                out({"path": {"type": "string"}, "size": {"type": "integer"}, "digest": {"type": "string"},
                     "url": {"type": "string"}, "method": {"type": "string"}, "form_url": {"type": "string"},
                     "expiresAt": {"type": "string"}, "maxSize": {"type": "integer"}}),
                tool_set="both"),
        ToolDef("download", "read", False, False, {"readOnlyHint": True},
                "Fetch a file from a team's current folder, such as a worker's output. The result names path, "
                "size, digest (sha256:<hex>), and a one-time url to GET with HTTP before expiresAt. With inline "
                "true and a small file, the result carries the file as base64 in content as well.",
                obj({"team": team, "path": path, "inline": {"type": "boolean", "default": False}},
                    ["team", "path"]),
                out({"path": {"type": "string"}, "size": {"type": "integer"}, "digest": {"type": "string"},
                     "url": {"type": "string"}, "expiresAt": {"type": "string"},
                     "content": {"type": "string"}}),
                tool_set="both"),
        ToolDef("files", "read", False, False, {"readOnlyHint": True},
                "List the files of a team's current folder, one level deep: path, size, modified time, and type "
                "(file, dir, or link). Give path to list a subfolder.",
                obj({"team": team,
                     "path": {"type": "string", "maxLength": 1024,
                              "description": "Subfolder relative to the team's current folder; omit it for the "
                                             "folder itself"}}, ["team"]),
                out({"folder": {"type": "string"}, "entries": {"type": "array", "items": {"type": "object"}},
                     "truncated": {"type": "boolean"}}),
                tool_set="both"),
    ]


def build_tools(runtime_names: Sequence[str] = PRODUCTION_RUNTIMES, files: bool = True) -> list[ToolDef]:
    """Every tool in contract order: the runtime tools, the rest of the simple set, the full set, the file tools."""
    runtimes = list(runtime_names) or list(PRODUCTION_RUNTIMES)
    return ([runtime_tool(name) for name in runtimes] + simple_tools() + full_tools(runtimes)
            + (file_tools() if files else []))


TOOL_ORDER = [t.name for t in full_tools()]          # the full set, as in 0.5.0
SIMPLE_ORDER = list(SIMPLE_TOOLS)                     # after the runtime tools


class SchemaError(Exception):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def _type_ok(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_type_ok(value, t) for t in expected)
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }.get(expected, True)


def validate(schema: dict[str, Any], value: Any, path: str = "") -> None:
    """Validate the JSON Schema subset these tool schemas use; raise SchemaError naming the field."""
    where = path or "arguments"
    if isinstance(value, dict) and schema.get("type") == "object":
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    raise SchemaError(key, f"unknown field {key}")
        for key in schema.get("required", []):
            if key not in value:
                raise SchemaError(key, f"missing required field {key}")
        for key, item in value.items():
            if key in props:
                validate(props[key], item, key)
        return
    if "type" in schema and not _type_ok(value, schema["type"]):
        raise SchemaError(where, f"{where} must be of type {schema['type']}")
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaError(where, f"{where} must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise SchemaError(where, f"{where} needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise SchemaError(where, f"{where} takes at most {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            for item in value:
                validate(schema["items"], item, where)
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise SchemaError(where, f"{where} is too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise SchemaError(where, f"{where} is too long")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise SchemaError(where, f"{where} does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise SchemaError(where, f"{where} must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise SchemaError(where, f"{where} must be at most {schema['maximum']}")
