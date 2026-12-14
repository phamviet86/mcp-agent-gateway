"""Unit tests of gw_tooling (contracts 0602 and 0607): tool table, schema check, guard hosts, permission requests, helpers."""

from __future__ import annotations

import pytest
from gw_tooling.front import text_result, tool_error
from gw_tooling.guard import GuardConfig
from gw_tooling.runtime_api import (
    JobSpec,
    McpServerEntry,
    RuntimeConfig,
    child_env,
    parse_questions,
    permission_allowed,
    permission_request,
    with_questions,
)
from gw_tooling.tools import TOOL_ORDER, SchemaError, build_tools, validate

pytestmark = pytest.mark.unit


def test_twelve_tools_in_fixed_order() -> None:
    tools = build_tools()
    assert len(tools) == 12 and [t.name for t in tools] == TOOL_ORDER
    assert TOOL_ORDER[0] == "assign" and {"catalog", "peers", "prune"} <= set(TOOL_ORDER)
    assert {t.scope for t in tools} == {"read", "run"}
    for tool in tools:
        assert tool.input_schema["type"] == "object" and tool.input_schema.get("additionalProperties") is False


def test_schema_validation_names_field() -> None:
    assign = next(t for t in build_tools() if t.name == "assign")
    validate(assign.input_schema, {"text": "echo hi", "name": "s1", "cwd": "/work"})
    with pytest.raises(SchemaError) as info:
        validate(assign.input_schema, {"text": "x", "bogus": 1})
    assert info.value.field == "bogus"
    with pytest.raises(SchemaError) as bad_name:
        validate(assign.input_schema, {"text": "x", "name": "Bad Name"})
    assert bad_name.value.field == "name"


def test_guard_hosts() -> None:
    config = GuardConfig(port=8765, public_hostname="GW.Example.Test")
    assert config.local_hosts == {"127.0.0.1:8765", "localhost:8765"}
    assert "gw.example.test" in config.allowed_hosts
    assert GuardConfig(port=8765).allowed_hosts == config.local_hosts


def test_permission_request_is_declined_with_a_question() -> None:
    event, question = permission_request("codex", command="make build")
    assert event == {"kind": "permission", "decision": "deny", "command": "make build"}
    assert question.startswith("May I run `make build`?") and "codex CLI configuration" in question
    event, question = permission_request("claude", path="/w/a.txt", tool="Write")
    assert event == {"kind": "permission", "decision": "deny", "tool": "Write", "path": "/w/a.txt"}
    assert question.startswith("May I change /w/a.txt?")
    _, question = permission_request("antigravity", tool="browser")
    assert question.startswith("May I use the tool browser?")
    answer = with_questions("Stopped.", [question])
    assert parse_questions(answer) == [question] and with_questions("Done.", []) == "Done."
    assert not hasattr(RuntimeConfig("/bin/x"), "policy") and not hasattr(RuntimeConfig("/bin/x"), "network")
    assert 'approvals = "auto"' in permission_request("codex", command="x")[1]


def test_approvals_mode_and_allowed_event() -> None:
    # decisions 12 and 13: `auto` is the default and records an allowed request; `cli` is opt-in
    assert RuntimeConfig("/bin/x").approvals == "auto" and RuntimeConfig("/bin/x", "cli").approvals == "cli"
    assert permission_allowed(command="make") == {"kind": "permission", "decision": "allow", "command": "make"}
    assert permission_allowed(path="/w/a", tool="Write") == {"kind": "permission", "decision": "allow",
                                                             "tool": "Write", "path": "/w/a"}
    event, question = permission_request("codex", command="curl x", approvals="auto")
    assert event["decision"] == "deny" and "beyond its unattended mode" in question


def test_child_env_strips_gateway_variables() -> None:
    spec = JobSpec("job_0000000000000001", "ses_1", None, "/w", "t", "", "m", None,
                   McpServerEntry("gateway", "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN"),
                   {"GW_CAP_TOKEN": "gwc_00000000_x"})
    env = child_env(spec, {"GW_CONFIG": "/c", "PATH": "/bin"})
    assert env["PATH"] == "/bin" and "GW_CONFIG" not in env
    assert env["GW_INSIDE"] == env["WORKER_HUB_INSIDE"] == "1"
    assert env["GW_MCP_URL"].endswith("/mcp") and env["GW_CAP_TOKEN"] == "gwc_00000000_x"
    bare = child_env(JobSpec("j", "s", None, "/w", "t", "", "m", None, None, {"GW_CAP_TOKEN": "x"}), {})
    assert "GW_CAP_TOKEN" not in bare and "GW_MCP_URL" not in bare


def test_parse_questions() -> None:
    text = "Done part.\n\n## Questions for the lead\n\n- Which port?\n1. Keep the cache?\n\nThanks"
    assert parse_questions(text) == ["Which port?", "Keep the cache?"]
    assert parse_questions("```\n## Questions for the lead\n- no\n```") is None
    assert parse_questions("no heading") is None


def test_result_helpers() -> None:
    assert text_result({"a": 1}, False)["content"][0]["text"] == '{"a": 1}'
    err = tool_error("not_found", "missing", job="job_1")
    assert err["is_error"] and err["structured"]["error"] == {"code": "not_found", "message": "missing", "job": "job_1"}


def test_background_capability_and_event() -> None:
    # stack decision 15: "background" is the seventh capability; its event names the task and status
    from gw_tooling.runtime_api import BACKGROUND_STOP_S, CAPABILITIES, background_event

    assert CAPABILITIES == ("steer", "interrupt", "archive", "delete", "resume", "delegate", "background")
    assert background_event("t1", "running", "build") == {"kind": "background", "text": "build",
                                                           "data": {"task": "t1", "status": "running"}}
    assert background_event("t1", "stopped") == {"kind": "background", "data": {"task": "t1", "status": "stopped"}}
    assert 0 < BACKGROUND_STOP_S <= 10
