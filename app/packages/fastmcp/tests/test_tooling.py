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
from gw_tooling.tools import FILE_TOOLS, TOOL_ORDER, SchemaError, build_tools, full_tools, validate

pytestmark = pytest.mark.unit


def test_twelve_tools_in_fixed_order() -> None:
    tools = full_tools()
    assert len(tools) == 12 and [t.name for t in tools] == TOOL_ORDER and {t.tool_set for t in tools} == {"full"}
    assert not any(t.worker for t in tools)
    assert TOOL_ORDER[0] == "assign" and {"catalog", "peers", "prune"} <= set(TOOL_ORDER)
    assert {t.scope for t in tools} == {"read", "run"}
    for tool in tools:
        assert tool.input_schema["type"] == "object" and tool.input_schema.get("additionalProperties") is False


def test_file_tools_close_both_sets_and_can_be_left_out() -> None:
    tools = build_tools(["fake"])
    files = [t for t in tools if t.name in FILE_TOOLS]
    assert [t.name for t in files] == ["upload", "download", "files"] == [t.name for t in tools[-3:]]
    assert {t.tool_set for t in files} == {"both"} and not any(t.worker for t in files)
    assert {t.name: t.scope for t in files} == {"upload": "run", "download": "read", "files": "read"}
    upload = files[0]
    validate(upload.input_schema, {"team": "1.2", "path": "a/b.txt", "content": "eA==", "overwrite": True})
    for bad in ({"team": "1.2"}, {"path": "a"}, {"team": "x", "path": "a"}, {"team": "1.2", "path": "a", "x": 1}):
        with pytest.raises(SchemaError):
            validate(upload.input_schema, bad)
    assert not [t for t in build_tools(["fake"], files=False) if t.name in FILE_TOOLS]


def test_simple_set_in_contract_order() -> None:
    # contract 0602 version 7: one runtime tool per runtime in configuration order, then wait, status, stop, reply,
    # and runtimes, which workers do not get
    tools = [t for t in build_tools(["fake", "fake-bare"]) if t.tool_set == "simple"]
    assert [t.name for t in tools] == ["fake", "fake-bare", "wait", "status", "stop", "reply", "runtimes"]
    assert [t.name for t in tools if t.worker] == ["fake", "fake-bare", "wait", "status", "stop", "reply"]
    assert tools[-1].annotations == {"readOnlyHint": True} and tools[-1].scope == "read"
    assert [t.runtime for t in tools[:2]] == ["fake", "fake-bare"]
    fake = tools[0]
    assert fake.task_capable and fake.listing("2025-11-25")["execution"] == {"taskSupport": "optional"}
    assert fake.input_schema["required"] == ["task"] and "team" in fake.input_schema["properties"]
    assert "team" in fake.description and "wait" in fake.description
    wait = tools[2]
    validate(wait.input_schema, {"jobs": ["job_0123456789abcdef"], "timeout_s": 110, "mode": "any"})
    for bad in ({"timeout_s": 111}, {"jobs": ["job_0123456789abcdef"] * 9}, {"team": "x"}):
        with pytest.raises(SchemaError):
            validate(wait.input_schema, bad)
    assert {t.name: t.scope for t in tools[2:]} == {"wait": "read", "status": "read", "stop": "run", "reply": "run",
                                                    "runtimes": "read"}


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


async def test_public_path_is_served_beside_mcp() -> None:
    # both the guard and the inner routes accept /mcp and public_path, and nothing else
    import httpx
    from gw_auth import Principal
    from gw_tooling.guard import build_app
    from starlette.responses import PlainTextResponse

    class Verifier:
        async def verify(self, authorization, local_host):  # noqa: ANN001, ANN201
            return object.__new__(Principal)

    class Front:
        async def post_mcp(self, request):  # noqa: ANN001, ANN201
            return PlainTextResponse("served")

    async def health() -> bool:
        return True

    async def status(config: GuardConfig, method: str, path: str) -> int:
        app = build_app(Front(), config, Verifier(), health)  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765") as http:
            return (await http.request(method, path)).status_code

    extra = GuardConfig(port=8765, public_path="/agents")
    assert [await status(extra, "POST", p) for p in ("/mcp", "/agents", "/agents/", "/agents/x", "/other")] == [
        200, 200, 404, 404, 404]
    assert await status(extra, "GET", "/agents") == 405 and await status(extra, "GET", "/healthz") == 200
    assert await status(GuardConfig(port=8765), "POST", "/agents") == 404
    assert GuardConfig(port=8765, public_path="/mcp").mcp_paths == ("/mcp",)


async def test_guard_refuses_a_key_in_the_query_string() -> None:
    # contract 0602 version 5, step 5: 400 before the key check, with no WWW-Authenticate
    from gw_tooling.guard import GatewayGuard

    class Verifier:
        calls = 0

        async def verify(self, authorization, local_host):  # noqa: ANN001, ANN201
            Verifier.calls += 1
            raise AssertionError("the key check must not run")

    async def health() -> bool:
        return True

    guard = GatewayGuard(None, GuardConfig(port=8765), Verifier(), health)  # type: ignore[arg-type]
    for query in (b"key=x", b"token=x", b"api_key=x", b"access_token=x"):
        scope = {"type": "http", "path": "/mcp", "method": "POST", "query_string": query,
                 "headers": [(b"host", b"127.0.0.1:8765")]}
        response = await guard.check(scope)
        assert response.status_code == 400 and "www-authenticate" not in response.headers
    assert Verifier.calls == 0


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
                   McpServerEntry("agent-gateway-team", "http://127.0.0.1:8765/mcp", "GW_CAP_TOKEN"),
                   {"GW_CAP_TOKEN": "gwc_00000000_x"})
    env = child_env(spec, {"GW_CONFIG": "/c", "PATH": "/bin", "MCP_GATEWAY_API_KEY": "gwk_00000000_x",
                           "AGENT_GATEWAY_API_KEY": "gwk_00000001_y"})
    assert env["PATH"] == "/bin" and "GW_CONFIG" not in env and "MCP_GATEWAY_API_KEY" not in env
    assert "AGENT_GATEWAY_API_KEY" not in env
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
