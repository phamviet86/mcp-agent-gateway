"""Test kit of the 0705 MCP agent gateway (position 0701, module pytest).

- fake_agent: the `fake-agent` program of the fake runtimes (JSON lines on stdin and stdout).
- fake_runtime: `FakeRuntime` (`fake`) and `FakeBareRuntime` (`fake-bare`), contract 0607 adapters.
- stand_in_codex: a stand-in `codex` that fails like codex 0.174.0 on an MCP override of a missing entry.
- mcp: a raw MCP client for revisions 2026-07-28 and 2025-11-25.
- case_ids: the contract case inventory checker for T0701-02.
"""
