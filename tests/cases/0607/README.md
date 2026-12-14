# Contract tests for position 0607: agent runtime

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0607/README.md` from the library repository `phamviet86/viets-programming` at stack 0.5.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0607_agent_runtime.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every adapter of position `0607` passes these cases before it `fits` this stack. The contract is [0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0607_agent_runtime.py`, parametrized over the adapters under test.

## Levels

- `real-local`: the adapter launches its real program as a native subprocess in Docker in this container; possible here only for the fake runtimes, whose program `fake-agent` is the real program of that adapter.
- `simulated`: the case uses a fake runtime to stand in for a vendor runtime behaviour.
- `not-tested-for-real`: needs a vendor CLI with its native login; run on the user's computer with `LIVE_RUNTIME=<name>` and the user's approval (skeleton test plan step 2).
- `retired`: the case no longer applies and has no test; its id stays reserved and is never reused.

Cases `T0607-01` to `T0607-18`, `T0607-23`, `T0607-24`, and `T0607-26` to `T0607-28` run here; `T0607-01` to `T0607-18`, `T0607-23`, and `T0607-24` run for `fake` and repeat for each vendor adapter in `T0607-19` to `T0607-21` and `T0607-25`.

Decision 11 of 2026-12-13 ([ADR 0011](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md)) retired `T0607-12` and `T0607-13`: the gateway no longer applies a command policy or a path rule, because each runtime CLI enforces its own sandbox and approval configuration. `T0607-23` covers the permission request path that replaced them.

Decision 12 of 2026-12-14 ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)) added `approvals = "cli" | "auto"` per runtime. `T0607-19` to `T0607-23` test `cli`; `T0607-24` and `T0607-25` test `auto`, the default since decision 13.

Decision 14 of 2026-12-14 ([ADR 0013](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0013-unrestricted-workers-under-auto.md)) removed every gateway limit on workers under `auto`: `T0607-24` adds a write outside `cwd`, `T0607-25` expects codex to write outside `cwd` with `danger-full-access` and to accept approval requests, and `T0607-26` checks that the worker instructions set no folder limit.

## Cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0607-01 | Static check of the adapter class with `mypy --strict` against the `AgentRuntime` Protocol | No type errors; `name` and `capabilities` present | real-local |
| T0607-02 | `probe()` with `GW_FAKE_LOGGED_IN` 1 and 0, and a `cli` path that does not exist | Returns within 15 s each time with the matching `logged_in` and no `sandbox` field; the missing path gives `version: None`, `logged_in: False`, `detail` naming the path | real-local |
| T0607-03 | `start` with text `echo hi`, then `events()` and `result()` | `start` returns with `vendor_session_id` and `pgid`; an `agent_message` event; `RunResult(status="completed", answer="echo: hi")` | real-local |
| T0607-04 | `start` with the stored `vendor_session_id` and text `echo again` in the same `cwd` | Resumed; answer `resumed: 2` | real-local |
| T0607-05 | `start` with `wait`, `steer("release")`, `result()` | Completed; answer contains `steered: release` | real-local |
| T0607-06 | `start` with `wait`, `interrupt()`, `result()` | `interrupt()` returns within 10 s; `status: interrupted`; no process left in `pgid` | real-local |
| T0607-07 | `fake-bare`: call `steer`; call `interrupt()` while running `ignore-term` | `UnsupportedOperation` with `code: unsupported`; `interrupt()` kills the group with SIGKILL after the 10-second SIGTERM grace and returns within 25 s | real-local |
| T0607-08 | Text `fail boom` | `result()` raises `RuntimeFailed` with `code: runtime_failed` and message `boom` | real-local |
| T0607-09 | `GW_FAKE_LOGGED_IN=0`; then a `cli` path that does not exist | `RuntimeAuthError` with `runtime_auth`; then `RuntimeUnavailable` with `runtime_unavailable` | real-local |
| T0607-10 | Text `probe-cwd`, then `write a.txt x` | Answer equals the resolved `spec.cwd`; a `file_change` event for `a.txt` and no `permission` event; the file exists in `cwd` | real-local |
| T0607-11 | `probe-env` for `GW_INSIDE`, `WORKER_HUB_INSIDE`, `GW_CONFIG`, and a test variable `GW_SECRET_TEST` set in the gateway's environment | `set`, `set`, `unset`, `unset` | real-local |
| T0607-12 | Retired by decision 11: gateway command policy `deny_commands` | No test | retired |
| T0607-13 | Retired by decision 11: gateway path rule for a write outside `cwd` | No test | retired |
| T0607-14 | Job with `spec.mcp` set; text `delegate fake echo c` | The runtime reached `http://127.0.0.1:<port>/mcp` with the capability token; answer contains `echo: c` | simulated |
| T0607-15 | Job without `spec.mcp`; `probe-env GW_CAP_TOKEN` and `probe-env GW_MCP_URL` | Both `unset` | real-local |
| T0607-16 | Text `spawn-child 600` then `wait`; `interrupt()` | The runtime process and the grandchild are both gone after `interrupt()` returns | real-local |
| T0607-17 | `models()` | At least one model; exactly one `default: true`; each `default_effort` is in its `efforts` or null | real-local |
| T0607-18 | `delete(vendor_session_id)` on `fake` | The session file under `<cwd>/.fake-sessions/` is gone | real-local |
| T0607-19 | Claude adapter on the user's computer: `T0607-02` to `T0607-18` with `LIVE_RUNTIME=claude`, the native login, `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` unset | All pass; the native login and the user's own Claude settings are reused; a steer during a turn changes the answer (else drop the `steer` capability); a Bash command that the user's settings leave to a prompt ends the job `needs_input` as in `T0607-23` | not-tested-for-real |
| T0607-20 | Codex adapter on the user's computer, pinned Codex version: the same cases with `LIVE_RUNTIME=codex` | All pass; the schema regenerated for the pinned version matches the adapter; record whether `-c mcp_servers.gateway...` reaches the gateway, which decides the `delegate` capability; the thread runs with the `approval_policy` and `sandbox_mode` of the user's `~/.codex/config.toml`; a cancelled approval request ends the job `needs_input` | not-tested-for-real |
| T0607-21 | Antigravity adapter on the user's computer: the same cases with `LIVE_RUNTIME=antigravity` | All pass except `archive`, which raises `UnsupportedOperation`; `agy acp` applies the user's `~/.gemini/antigravity-cli/settings.json` sandbox and permission lists; a `session/request_permission` ends the job `needs_input` | not-tested-for-real |
| T0607-22 | Claude and Codex logins on the user's computer: a Claude root job delegates a task to a Codex worker and uses its answer | The root answer uses the child's answer; lineage recorded; both capability tokens revoked at the end | not-tested-for-real |
| T0607-23 | `fake` with `approvals = "cli"`, text `request-run rm -rf build` then `echo after`; then `request-write b.txt x` | One `permission` event with `decision: deny` and the command; the turn stops before `echo after`; `RunResult(status="completed")` whose answer ends with a `Questions for the lead` item that names `rm -rf build` and the `fake` CLI; `build` still exists; the second run records a `permission` event for `b.txt` and leaves no file | real-local |
| T0607-24 | `fake` with `approvals = "auto"`: text `request-run touch built` then `echo after`; then `request-write b.txt x`; then `request-write <absolute path outside cwd> y` | One `permission` event with `decision: allow` and the command, then a `command` event with exit code 0; the answer contains `echo: after` and no `Questions for the lead`; `built` exists; the second run records a `permission` event with `allow` for `b.txt`, then a `file_change`, and writes the file; the third run records one `permission` event with `allow` and writes the file outside `cwd` with no question | real-local |
| T0607-25 | Each vendor adapter on the user's computer with `approvals = "auto"` and the stock CLI configurations of live run 3 | A job that writes a file in `cwd`, writes a file outside `cwd` inside a scratch folder, and runs a command ends `done` with no question and `permission` events `allow` (claude, antigravity) or none (codex); the codex thread reports `approvalPolicy` `never` and sandbox `danger-full-access` after `thread/start` and `thread/resume`, and any codex approval request gets `accept`; an Antigravity request without `allow_once` gets `allow_always`; a deny rule in the user's Claude settings and the Antigravity deny list still block their action; delegation through the gateway still works | not-tested-for-real |
| T0607-26 | The worker instructions `worker_instructions(background)` that the job core passes in every `JobSpec`, for a runtime with and without the `background` capability | Both say the job starts in its working folder and may work anywhere the task needs, contain no "only inside" folder limit, and keep the `Questions for the lead` rule; with `background` they allow background work and say the gateway keeps the job open until every background task has ended; without it they keep the foreground rule | real-local |
| T0607-27 | `fake` (has `background`): text `background 2 build` then `echo started`; then the same with `background 30 lost` on `fake-bare` (no `background`) | On `fake`: the run ends only after the task ends (at least 1.5 s), with the continuation answer `background: build exit 0` and `background` events `running` then `completed`; on `fake-bare`: the first result ends the run, no `background` event, and the task process is still alive | real-local |
| T0607-28 | `fake`: text `background 120 long` then `echo started`; `interrupt()` while the task runs | `RunResult(status="interrupted")`; `background` events `running` then `stopped` (the adapter sent `stop_task` before the process-group kill); the task process is gone | real-local |
| T0607-29 | Claude adapter on the user's computer (`LIVE_RUNTIME=claude`): a job that starts a background Bash command and a background subagent; a second job interrupted while its background command runs | The first job stays `running` until both tasks end and its answer follows them; `background` events name both tasks; the second job ends `interrupted` and its background command is gone; record the `task_started` data keys (`is_backgrounded`, `ambient`) and the `background_tasks_changed` shape | not-tested-for-real |

Decision 15 of 2026-12-14 ([ADR 0014](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)) added `T0607-27` to `T0607-29` and changed `T0607-26`.

Live run steps for `T0607-19` to `T0607-22` (learned on the Mac run of 2026-12-13):

- Keep the configuration file and `data_dir` outside every allowed root; a `cwd` under the configuration folder is refused with `cwd_not_allowed` (`gateway directory`).
- For a long Claude turn, wait with `python3 -c 'import time; time.sleep(25)'`; the Claude Code harness blocks a standalone `sleep`.
- Start the gateway from a login shell or the service, not from a Claude Desktop shell, so it does not inherit that app's `CLAUDE_CODE_*` and `ANTHROPIC_BASE_URL` variables.
