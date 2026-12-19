"""Pure OpenCode CLI and policy mappings."""

import json

import pytest
from gw_runtime_opencode import environment, has_provider, model_ids, update_plan, version_of
from gw_tooling.runtime_api import TEAM_ENTRY, InvalidOption, RuntimeConfig, RuntimeUnavailable

pytestmark = pytest.mark.unit


def test_models_and_versions():
    assert model_ids("noise\na/a\nb/model/name\n") == ["a/a", "b/model/name"]
    assert version_of("opencode v2.6.4\n") == "2.6.4"
    for version in ("", "1.19.6", "local", "3.0.0"):
        with pytest.raises(RuntimeUnavailable, match="2.x"):
            version_of(version)


def test_provider_connections():
    assert has_provider('[{"connections":[{"status":{"status":"needs_auth"}},{"method":"key"}]}]')
    for status in ("needs_auth", {"status": "needs_auth"}):
        assert not has_provider(json.dumps([{"connections": [{"status": status}]}]))
    assert not has_provider("[]") and not has_provider("oops")


def test_update_plans():
    for path, method in (("/u/.opencode/bin/", "curl"), ("/lib/node_modules/@opencode/", "npm"),
                         ("/opt/homebrew/Cellar/opencode-v2/", "brew")):
        cli = path + "opencode"
        assert update_plan(cli).argv == (cli, "upgrade", "--method", method)
    assert update_plan("/custom/cli").argv is None
    assert update_plan("/custom/cli", "curl").method == "curl"
    with pytest.raises(InvalidOption):
        update_plan("/custom/cli", "other")


def test_connector_policy(monkeypatch):
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    assert "OPENCODE_CONFIG_CONTENT" not in environment(RuntimeConfig("/cli", connectors=True))
    env = environment(RuntimeConfig("/cli"))
    assert env["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["policies"] == [
        {"action": "mcp.use", "resource": "*", "effect": "deny"},
        {"action": "mcp.use", "resource": TEAM_ENTRY, "effect": "allow"},
    ]
