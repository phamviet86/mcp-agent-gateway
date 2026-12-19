"""Static check for T0607-01: every adapter class satisfies the `AgentRuntime` Protocol under `mypy --strict`.

This file is never imported at test time; `mypy --strict` reads it. An assignment to an `AgentRuntime`
variable fails the check when a method, `name`, or `capabilities` is missing or has the wrong signature.
"""

from __future__ import annotations

from gw_runtime_antigravity import AntigravityRuntime
from gw_runtime_claude import ClaudeRuntime
from gw_runtime_codex import CodexRuntime
from gw_runtime_opencode import OpenCodeRuntime
from gw_testkit.fake_runtime import FakeBareRuntime, FakeRuntime
from gw_tooling.runtime_api import AgentRuntime, RuntimeConfig


def adapters(config: RuntimeConfig) -> list[AgentRuntime]:
    fake: AgentRuntime = FakeRuntime(config)
    bare: AgentRuntime = FakeBareRuntime(config)
    claude: AgentRuntime = ClaudeRuntime(config)
    codex: AgentRuntime = CodexRuntime(config)
    antigravity: AgentRuntime = AntigravityRuntime(config)
    return [fake, bare, claude, codex, antigravity, OpenCodeRuntime(config)]
