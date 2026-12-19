"""Exercise the real adapters and HTTP tool sets against local CLI stand-ins."""

import json
import os
import tomllib
import shutil
from dataclasses import replace

import pytest
from conftest import ROOT, err, run
from gw_runtime_opencode import OpenCodeRuntime
from gw_tooling.runtime_api import (
    TEAM_ENTRY, InvalidOption, JobSpec, McpServerEntry, RuntimeConfig, RuntimeUnavailable,
    UnsupportedOperation, group_alive, parse_questions,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def cli(tmp_path):
    path = tmp_path / "opencode"
    shutil.copyfile(ROOT / "tests/harness_samples/opencode.py", path)
    path.chmod(0o755)
    return path


@pytest.fixture
def job(tmp_path):
    return JobSpec("job", "session", None, str(tmp_path), "permission", "Instructions", "opencode/free",
                   None, McpServerEntry(TEAM_ENTRY, "http://localhost/mcp", "GW_CAP_TOKEN"),
                   {"GW_CAP_TOKEN": "test-only"})


def messages(cli, method):
    frames = map(json.loads, cli.with_suffix(".jsonl").read_text().splitlines())
    return [m["params"] for m in frames if m.get("method") == method]


async def test_t0607_42_version_and_models(cli, job, monkeypatch):
    runtime = OpenCodeRuntime(RuntimeConfig(str(cli)))
    probe = await runtime.probe()
    assert probe.version == "2.6.4" and probe.logged_in and probe.auth_method == "opencode-free"
    monkeypatch.setenv("TEST_AUTH", '[{"connections":[{"method":"key"}]}]')
    assert (await runtime.probe()).auth_method == "provider"
    models = await runtime.models()
    assert models["opencode/free"]["default"] and not models["opencode/free"]["efforts"]
    variant = replace(job, model="test/variants", text="hello")
    assert (await (await runtime.start(variant)).result()).answer == "answer hello"
    assert models["test/variants"]["efforts"] == ["default", "high"]
    await (await runtime.start(replace(variant, effort="high"))).result()
    assert messages(cli, "session/set_config_option")[-1]["configId"] == "effort"
    with pytest.raises(InvalidOption):
        await runtime.start(replace(job, effort="high"))
    monkeypatch.setenv("TEST_AGENT_VERSION", "1.19.6")
    with pytest.raises(RuntimeUnavailable, match="OpenCode 2.x"):
        await runtime.start(job)
    monkeypatch.setenv("TEST_CLI_VERSION", "1.19.6")
    assert "2.x" in (await runtime.probe()).detail


async def test_t0607_43_session_and_permissions(cli, job):
    runtime = OpenCodeRuntime(RuntimeConfig(str(cli)))
    assert not runtime.connectors_enforced and runtime.mcp_plan(job).user_entries_off is None
    handle = await runtime.start(job)
    result = await handle.result()
    assert result.answer == "answer once" and result.usage["cachedReadTokens"] == 1
    events = [e async for e in handle.events()]
    assert any(e.get("decision") == "allow" for e in events)
    assert [e["data"]["session_cost"]["amount"] for e in events if "data" in e] == [2]
    other = OpenCodeRuntime(RuntimeConfig(str(cli), approvals="cli"))
    handle = await other.start(replace(job, vendor_session_id=result.vendor_session_id))
    denied = await handle.result()
    assert denied.answer.startswith("answer reject") and parse_questions(denied.answer)
    assert any(e.get("decision") == "deny" for e in [e async for e in handle.events()])
    await other.delete(result.vendor_session_id)
    assert messages(cli, "session/delete") == [{"sessionId": "ses_test"}]
    for method in ("session/new", "session/resume"):
        frame, = messages(cli, method)
        assert frame["mcpServers"] == [{"name": TEAM_ENTRY, "type": "http", "url": job.mcp.url,
                                        "headers": [{"name": "Authorization", "value": "Bearer test-only"}]}]
    assert [p["prompt"][0]["text"] for p in messages(cli, "session/prompt")] == [
        "Instructions\n\n---\n\npermission", "permission"]


async def test_t0607_44_steer_and_cancel(cli, job, monkeypatch):
    runtime = OpenCodeRuntime(RuntimeConfig(str(cli)))
    handle = await runtime.start(replace(job, text="wait"))
    await anext(handle.events())
    await handle.steer("steered")
    assert (await handle.result()).answer == "waiting answer steered"
    monkeypatch.setenv("NO_STEER", "1")
    handle = await runtime.start(replace(job, text="wait"))
    await anext(handle.events())
    with pytest.raises(UnsupportedOperation):
        await handle.steer("ignored")
    await handle.interrupt()
    assert messages(cli, "session/cancel") and not group_alive(handle.pgid)
    assert (await handle.result()).status == "interrupted"


def test_t0602_100_opencode_tool(cli, gateway_factory, workdir):
    gw = gateway_factory(config={"runtimes": {"opencode": {"cli": str(cli), "default_model": "test/variants"},
                                             "fake": {"cli": "/missing", "enabled": False}}})
    with gw.client(gw.key(tools="simple")) as client:
        tools = [t["name"] for t in client.list_tools()]
        assert "opencode" in tools and "fake" not in tools
        entry = client.call("runtimes")["runtimes"]["opencode"]
        assert entry["usage"] is None and entry["connectors"] == "not enforced"
        bad = run(client, workdir, "hello", runtime="opencode", model="opencode/free", effort="high")
        assert err(bad)["field"] == "effort"
        receipt = run(client, workdir, "hello", runtime="opencode")
        result = client.wait_job(receipt["job"])
        assert result["model"] == "test/variants" and result["answer"] == "answer hello", result
        reply = client.call("reply", {"job": receipt["job"], "text": "again"})
        assert client.wait_job(reply["job"])["answer"] == "answer again"
        assert messages(cli, "session/resume")
        assert "named after a runtime (opencode)" in messages(cli, "session/prompt")[-2]["prompt"][0]["text"]


def test_t0602_101_usage_meters(tmp_path, gateway_factory):
    script = ROOT / "tests/harness_samples/meters.py"
    runtimes = {}
    for name in ("codex", "antigravity"):
        exe = tmp_path / name
        shutil.copyfile(script, exe)
        exe.chmod(0o755)
        runtimes[name] = {"cli": str(exe)}
    gw = gateway_factory(config={"runtimes": runtimes})
    with gw.client(gw.key(tools="simple")) as simple, gw.client(gw.key()) as full:
        first = simple.call("runtimes")
        second = full.call("catalog")
        assert not first["warnings"] and first["runtimes"] == second["runtimes"]
        codex = first["runtimes"]["codex"]["usage"]
        assert codex["windows"] == [
            {"label": "primary", "percent_left": 80, "resets_at": "1970-01-01T00:01:00Z", "window_minutes": 300},
            {"label": "secondary", "percent_left": 25, "resets_at": None, "window_minutes": 10080}]
        assert codex["credits"] == {"has_credits": True, "unlimited": False, "balance": "5",
                                    "available_reset_credits": 2}
        assert "private" not in str(first)
        agy = first["runtimes"]["antigravity"]["usage"]["windows"]
        assert agy[0] == {"label": "Gemini Models / Weekly Limit Remaining", "percent_left": 91,
                          "resets_at": "2026-12-20T05:36:03Z", "window_minutes": 10080}
        assert agy[1]["resets_at"] is None and agy[1]["window_minutes"] == 300
        (tmp_path / "fail").touch()
        gw.advance(61)
        for result in (full.call("catalog"), simple.call("runtimes")):
            assert all(item["usage"] is None for item in result["runtimes"].values())
            assert len(result["warnings"]) == 2 and "private" not in str(result)
        for name in runtimes:
            assert (tmp_path / (name + ".reads")).read_text() == "xx"


def test_t0903_37_opencode_setup_and_update(cli, gateway_factory):
    gw = gateway_factory(config={"runtimes": {"opencode": {"cli": "/missing", "default_model": "test/variants"}}},
                         env={"PATH": f"{cli.parent}:{os.environ['PATH']}"}, start=False)
    code, out, error = gw.admin("setup", "--check", env={"TEST_CLI_VERSION": "1.19.6"})
    assert code == 1 and "OpenCode 2.x required" in out, out + error
    code, out, error = gw.admin("setup")
    assert code == 0 and "OpenCode has no OS sandbox" in out, out + error
    entry = tomllib.loads(gw.config_path.read_text())["runtimes"]["opencode"]
    assert entry["enabled"] and entry["cli"] == str(cli) and entry["default_model"] == "test/variants"
    assert messages(cli, "session/set_config_option")[0]["value"] == "test/variants"
    for args in (("check", "opencode"), ("update", "opencode", "--method", "curl")):
        code, out, error = gw.admin("runtimes", *args)
        assert code == 0, out + error
    assert "upgrade --method curl" in out
