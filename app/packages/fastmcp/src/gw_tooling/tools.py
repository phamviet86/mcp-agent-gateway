"""The 12 tools of contract 0602: names, scopes, schemas, annotations, in the fixed `tools/list` order.

Contract: https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

NAME = r"^[a-z0-9][a-z0-9-]{0,39}$"
JOB = r"^job_[0-9a-f]{16}$"
PRODUCTION_RUNTIMES = ("claude", "codex", "antigravity")
WORKER_ASSIGN_FIELDS = ("text", "session", "name", "cwd", "runtime", "model", "effort", "timeout_s")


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
    "root_job": {"type": "string"}, "parent_job": {"type": ["string", "null"]}, "depth": {"type": "integer"},
    "created_at": {"type": ["string", "null"]}, "started_at": {"type": ["string", "null"]},
    "finished_at": {"type": ["string", "null"]}, "deadline_at": {"type": ["string", "null"]},
    "seconds_since_last_event": {"type": ["number", "null"]}, "latest_message": {"type": ["string", "null"]},
    "usage": {"type": "object"}, "jobs": {"type": "array", "items": {"type": "string"}},
    "warnings": {"type": "array"}, "next": {"type": "string"}, "notification": {"type": "string"},
}


def out(props: dict[str, Any]) -> dict[str, Any]:
    """Output schemas allow the error shape too, because business failures return `structuredContent.error`."""
    return {"type": "object", "properties": {**props, "error": {"type": ["object", "null"]}}}


@dataclass(frozen=True)
class ToolDef:
    name: str
    scope: str            # read | run
    task_capable: bool
    worker: bool          # a capability token may call it
    annotations: dict[str, Any]
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]

    def listing(self, revision: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"name": self.name, "description": self.description,
                                 "inputSchema": self.input_schema, "outputSchema": self.output_schema,
                                 "annotations": self.annotations}
        if self.task_capable and revision == "2025-11-25":
            entry["execution"] = {"taskSupport": "optional"}
        return entry


def build_tools(runtime_names: Sequence[str] = PRODUCTION_RUNTIMES) -> list[ToolDef]:
    """The 12 tools in contract order; the `runtime` enum lists the configured runtimes."""
    runtimes = list(runtime_names) or list(PRODUCTION_RUNTIMES)
    session = {"type": "string", "minLength": 1, "maxLength": 100}
    return [
        ToolDef("assign", "run", True, True, {"openWorldHint": True},
                "Submit a job to a new session (name and cwd required) or to an existing session (session). "
                "Returns a receipt or a task at once; poll result(job) until the state is done, needs_input, "
                "failed, or interrupted.",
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
        ToolDef("steer", "run", False, True, {"destructiveHint": False},
                "Add a message to the running turn of a session.",
                obj({"session": session, "text": {"type": "string", "minLength": 1, "maxLength": 20000}},
                    ["session", "text"]),
                out({"job": {"type": "string"}, "method": {"type": "string"}})),
        ToolDef("interrupt", "run", False, True, {"destructiveHint": True},
                "Stop the running turn of a session and, with cascade, every running descendant; queued jobs stay.",
                obj({"session": session, "cascade": {"type": "boolean", "default": True}}, ["session"]),
                out({"job": {"type": "string"}, "method": {"type": "string"},
                     "interrupted": {"type": "array", "items": {"type": "string"}}})),
        ToolDef("list", "read", False, False, {"readOnlyHint": True},
                "List your sessions, newest activity first. Filter by cwd; archived lists archived sessions.",
                obj({"all": {"type": "boolean", "default": False}, "archived": {"type": "boolean", "default": False},
                     "cwd": {"type": "string", "maxLength": 4096}}),
                out({"sessions": {"type": "array", "items": {"type": "object"}}})),
        ToolDef("result", "read", False, True, {"readOnlyHint": True},
                "Return a job record by job id, or a session's latest job with all its job ids. Never waits.",
                obj({"job": {"type": "string", "pattern": JOB}, "session": session}),
                out(JOB_RECORD_PROPS)),
        ToolDef("transcript", "read", False, True, {"readOnlyHint": True},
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
        ToolDef("catalog", "read", False, True, {"readOnlyHint": True},
                "List runtimes with version, login status, capabilities, models, efforts, limits, budget, "
                "allowed roots, and the revision in use.",
                obj(),
                out({"runtimes": {"type": "object"}, "limits": {"type": "object"}, "budget": {"type": "object"},
                     "allowed_roots": {"type": "array"}, "revision": {"type": "string"}, "tasks": {"type": "boolean"},
                     "paused": {"type": "boolean"}, "warnings": {"type": "array"}})),
        ToolDef("peers", "read", False, True, {"readOnlyHint": True},
                "List the jobs of a root tree and the remaining delegation limits.",
                obj({"job": {"type": "string", "pattern": JOB}}),
                out({"root_job": {"type": "string"}, "jobs": {"type": "array"}, "remaining": {"type": "object"}})),
    ]


TOOL_ORDER = [t.name for t in build_tools()]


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
