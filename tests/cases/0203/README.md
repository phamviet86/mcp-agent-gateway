# Contract tests for position 0203: background jobs

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0203/README.md` from the library repository `phamviet86/viets-programming` at stack 1.0.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0203_background_jobs.py`, every `blueprints/bp-01-default/` path below maps to the project root (`app/` for the uv project), and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0203` passes these cases before it `fits` this stack. The contract is [0203-background-jobs.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0203-background-jobs.md). Write the code in `blueprints/bp-01-default/tests/contract/test_0203_background_jobs.py`, one test per case, named as in [0701-unit-integration-test.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md#layout-and-naming).

## Levels

- `real-local`: runs in Docker in this container against the real engine, real SQLite, and real process groups.
- `simulated`: the same, with the fake runtimes standing in for the vendor CLIs.

## Defaults

Unless a case says otherwise:

- The engine is built in-process with the runtimes `fake` and `fake-bare` ([0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md#fake-runtimes)), a temporary SQLite store, the `0401` token minting, and the `clock` fixture.
- The caller is client key A (client 1) of principal `owner` with `scope: "team"`; key B is client 2 of the same principal. "A `principal` caller" means a full-set key of `owner` with `scope: "principal"`.
- Each new session gets a fresh `cwd` under `/work`.
- A case whose `fake-agent` directive calls the gateway (`peer`, `peer-detach`) runs with the gateway serving the engine, because a worker reaches the engine through the tool face with its capability token.

## Session, queue, and cwd cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-01 | `submit` a follow-up with `echo two` to a session whose job runs `wait` | The second job is `queued`; after `steer` with `release` both finish in creation order | simulated |
| T0203-02 | A follow-up `submit` with a `runtime` or `cwd` that differs from the session | `invalid_argument` naming the field; no job created | simulated |
| T0203-03 | `submit` with a relative `cwd`; a missing folder; a folder outside `allowed_roots`; a symlink under `/work` pointing to `/etc`; the gateway's data directory | `invalid_argument` for the relative path; `cwd_not_allowed` with reasons `not a directory`, `outside allowed roots`, `outside allowed roots`, `outside allowed roots` (the data folder is outside every root: a root that overlaps it is refused at start, `T0903-25`; the engine's `gateway directory` reason stays as a second guard) | real-local |
| T0203-04 | Two new sessions with the same `cwd`, the first running `wait` | The second receipt is accepted and `warnings` names the first session | simulated |
| T0203-05 | `submit` with `model: nope` | `invalid_argument` listing `fake-small` and `fake-large` | simulated |
| T0203-06 | `steer` with `extra` on a session running `wait` | `{"method": "steer"}`; the transcript has `user_message` with `steered: true`; the answer contains `steered: extra` | simulated |
| T0203-07 | `steer` on a `fake-bare` session running `sleep 3` | `unsupported` naming `fake-bare`, `steer`, and the advice to send a follow-up | simulated |
| T0203-08 | `interrupt` with `cascade: true` on a client job running `peer-detach fake wait` then `wait`, with its peer running and that peer's own peer running `wait` | `interrupted` lists the job and both peers; all three end `interrupted` within 25 s | simulated |
| T0203-09 | `interrupt` on an idle session; on a `fake-bare` session running `wait` | `no_running_job`; then the `fake-bare` job ends `interrupted` through the process-group kill | simulated |
| T0203-10 | `sessions`; with `archived: True`; with `cwd: <folder>`, with two sessions, one archived, one unfinished | Fields as in the contract; the unfinished job shows `seconds_since_last_event`; the filters work; newest first | simulated |
| T0203-11 | `transcript(limit=50)` on a job with `events 120` whose text contains `gwk_abcd1234_x`; paging with `since`; `limit=500` | The latest 50 ascending; paging reaches all events with `more: false` at the end; the key shows as `[redacted]`; `limit=500` is `invalid_argument` | simulated |
| T0203-12 | `archive` an idle session and a busy one | Idle: `method: archive`; busy: `conflict` | simulated |
| T0203-13 | `archive(restore=True)` on an archived session, then `sessions` | `method: unarchive`; the session is listed again | simulated |
| T0203-14 | `delete` an idle session whose job wrote `a.txt` in `cwd` | The session is gone from `sessions`; its jobs and events are gone; audit rows kept; `a.txt` still exists | simulated |
| T0203-15 | `prune(older_than_h=1)` with a session idle for 2 h (clock moved) and a leftover process group recorded on a finished job | The session in `archived`; the group in `stopped_process_groups` and gone; the job's `pgid` and `pgid_boot` cleared; nothing deleted | simulated |
| T0203-16 | A job with `timeout_s: 60` running `spawn-child 600` and `wait` (clock moved past the deadline) | The job ends `interrupted` with `timeout`; the runtime process and the grandchild are gone | simulated |
| T0203-39 | `max_running = 2`: five new sessions, each running `wait` | Two jobs `running`, three `queued`; releasing one starts the oldest queued job | simulated |

## Permission, runtime, and background cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-19 | `submit` on `fake-bare` (`approvals = "cli"`) with `write a.txt x`, `request-run rm -rf build`, `echo after`; then a follow-up with `echo skipped the cleanup` | `write` runs without a permission event; the job ends `needs_input` with one question that names `rm -rf build`; no `echo: after`; one `permission` event and one `permission` audit row with outcome `deny` and target `rm -rf build`; `build` still exists; the follow-up ends `done` with `echo: skipped the cleanup` | simulated |
| T0203-20 | `approvals = "auto"` for `fake`: `submit` with `request-write a.txt x`, `request-run touch built`, `echo after`; then the same on `fake-bare` (`approvals = "cli"`) | The `fake` job ends `done` with no questions and `echo: after`; `a.txt` and `built` exist; two `permission` events with `decision: allow` and two `permission` audit rows with outcome `allow`; the `fake-bare` job ends `needs_input` and leaves no file | simulated |
| T0203-21 | `fake` enabled with a `cli` path that does not exist, then `fake-bare`; `submit` without `runtime` | `catalog()` lists `fake` as disabled; the new session runs on `fake-bare` and the job ends `done` | simulated |
| T0203-22 | `submit` with `background 3 build` then `echo started` on `fake`; `result` one second after the task's pid file appears | `running` after the agent's first result; the job ends `done` with answer `background: build exit 0`; `background` events `running` then `completed` | simulated |
| T0203-23 | `submit` with `background 120 long` then `echo started`; `interrupt` while the task runs; then a follow-up with `echo next` | The job ends `interrupted`; the task process is gone before the follow-up starts; the follow-up ends with `echo: next` | simulated |

## Team and peer cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-24 | Key A submits on `fake` with `name`, `cwd`, `echo a`, no `team`; again with no `team`; then with `team: "1.1"`; key B with no `team` | Job `1.1/1` in team `1.1` with `team_opened: true`; job `1.2/1` in a new team `1.2`; job `1.1/2` with `team_opened: false`; job `2.1/1` | simulated |
| T0203-25 | A client job on `fake` with `peer fake-bare echo child`; a second worker sends `fake-bare` a `cwd` outside its own `cwd`, then one outside `allowed_roots` | The worker answer contains `echo: child`; the peer is `1.1/2` with `started_by` and `root_job` the client job and the worker's `cwd`; the client job's record lists it in `peer_jobs`; a `peer` event and audit row exist; both bad `cwd` values get `cwd_not_allowed` | simulated |
| T0203-26 | A client job on `fake` with `peer-detach fake-bare wait`, which ends at once; then `status(team="1.1")` and `stop(job=<peer>)` by key A | The client job ends `done` while the peer stays `running` with a valid token; `status` lists both with runtime, state, and `started_by`; `stop` ends the peer `interrupted` | simulated |
| T0203-27 | A client job on `fake` starts a peer on `fake` whose text is `peer fake-bare echo x` | Three jobs `1.1/1` to `1.1/3`, each with its own token and the same `root_job`, `started_by` naming the starter; the answer chain ends with `echo: x` | simulated |
| T0203-28 | A worker of team `1.1` calls `status`, `wait`, `reply`, and `stop` with handles of team `1.2` and of key B; `submit` with `team: "1.2"`; `stop` on the client job `1.1/1` and on a peer another worker started; `stop(team="1.1")`; `reply` to its own session | `not_found` for the foreign handles, both `stop` calls on jobs it did not start, and `stop` with `team`; `invalid_argument` with `field: team` for `team: "1.2"`; `invalid_argument` for the own-session `reply` | simulated |
| T0203-29 | Key A opens teams `1.1` and `1.2`; a worker of `1.1` starts a peer; key B and a second team-scope key of `owner` call `status`, `wait`, `stop` on the peer; key A calls `status` without `team`, then with `team: "1.1"`; a `principal` caller calls `result` on the peer | Key B and the second key get `not_found`; key A sees the peer only in team `1.1`; the `principal` caller reads it | simulated |
| T0203-30 | `peer_jobs_per_hour = 2`: a client job starts three peers; the client starts two more jobs in the team; the clock moves 61 minutes and the worker starts one more peer | Peers 1 and 2 created; peer 3 refused with `limit_exceeded`, `limit: peer_jobs_per_hour`, `value`, `max`; both client jobs accepted; the late peer accepted | simulated |
| T0203-31 | `concurrent_per_team = 3`: two client jobs running `wait` in team `1.1`; a worker of one starts a peer running `wait`; then the client and the worker each try one more; key A starts a job in team `1.2` | The first peer accepted; both later calls refused with `limit: concurrent_per_team`; the team `1.2` job accepted | simulated |
| T0203-32 | `chain_budget_s = 120`: a client job starts a peer with `timeout_s: 3600`; the clock moves to 30 s before the chain deadline and the worker starts another peer; the clock moves past the deadline | The first peer's `deadline_at` equals the client job's start plus 120; the late peer is refused with `limit: budget`; the running peer ends `interrupted` with `timeout` | simulated |
| T0203-33 | Team selection rules: `submit` with a `session` of `fake-bare` and `runtime: fake`; with a `session` of team `1.1` and `team: "1.2"`; with a `session` of team `1.1` and no `team`; with `team: "9.9"`; with `team: "x"` (project change: a new session without `cwd` now works in its team folder, T0203-48) | `invalid_argument` (`runtime`); `invalid_argument` (`team`); a follow-up in team `1.1`; `not_found`; `invalid_argument` (`team`) | simulated |
| T0203-38 | Peers off: `[peers].enabled = false` with a client job running `probe-env GW_CAP_TOKEN` then `peer fake echo x`; then peers on with a key created with `--no-peers`, and with a normal key | With peers off and with the `--no-peers` key: `unset` and `unset token`, no peer job, no `capabilities` row; with the normal key: `set` and the peer runs | simulated |

## Wait, status, stop, and reply cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-34 | `wait` on jobs running `sleep 1` and `sleep 3`: `mode="all"`; `mode="any"`; `timeout_s=2` on a `wait` job; `team="1.1"` while a worker starts a peer during the call; neither `jobs` nor `team`; both; nine handles; `timeout_s=111` | `all` returns both records after about 3 s with `timed_out: false`; `any` returns the first after about 1 s with the other in `running`; the timeout returns after about 2 s with `timed_out: true`; the team call returns only when the new peer is final too; the last four are `invalid_argument` | simulated |
| T0203-35 | Key A with teams `1.1` (one running job) and `1.2` (one done job): `status()`; `status(job=...)`; `status(team="1.2")`; `status` with `job` and `team`; a worker of `1.1` calls `status()` | `teams` lists `1.2` then `1.1`, each with `runtimes`, `states`, and the running jobs; the job record; the team form with every job oldest first; `invalid_argument`; the team form of `1.1` | simulated |
| T0203-36 | `stop(job=...)` on a queued job, on a running job with another job of the team running, and on a `done` job; `stop(team="1.1")` with two running and one queued; `stop` while paused | `dropped` lists the queued job, `interrupted` the running one, and the other job keeps running; `no_running_job`; the team call interrupts both and drops the queued one; `stop` works while paused | simulated |
| T0203-37 | `reply(job=...)` to a `fake` job running `wait` with `release`; `reply(session=...)` to an idle `fake` session with `echo two`; `reply(job=...)` to a `fake-bare` job running `sleep 3` with `echo later` | `method: steer` and the answer contains `steered: release`; `method: assign` with a receipt in the session's team; `method: assign`, the follow-up queues behind the running job and ends `done` with `echo: later` | simulated |

## Restart, kill switch, and interface cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-17 | `gw-admin pause` with three jobs running `wait` and one running `ignore-term`; then `submit`, `steer`, `result`, `sessions`, `interrupt` | `pause` exits 0 within 30 s; no job `running`; every recorded process group gone; all capability tokens revoked; `submit` and `steer` raise `paused`; reads and `interrupt` work | simulated |
| T0203-18 | Restart the engine while paused; then `gw-admin resume` and `submit` | Still paused after restart; after `resume` the new job runs | real-local |
| T0203-40 | A listener subscribed; restart the engine while a job runs `wait`; then a follow-up to the same session | The job is `failed` with `gateway_restart` before `start()` returns; `on_final` was called once for it; the process group is gone; the follow-up resumes the vendor session (`resumed: 2`) | simulated |
| T0203-41 | Static check of the engine class with `mypy --strict` against the `JobEngine` Protocol | No type errors | real-local |
| T0203-42 | Two listeners, the first raising an exception; jobs that end `done`, `failed`, and `interrupted` | Each listener's `on_final` runs once per job after the final state is stored; the exception is logged and changes no job | simulated |

## Runtime contract state cases

These cases cover [Runtime contract state](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0203-background-jobs.md#runtime-contract-state) ([ADR 0024](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0024-runtime-management.md)). The gateway runs as a process; `FAKE_AGENT_VERSION_FILE` makes `fake-agent` report the version in that file, and a version that ends in `-broken` fails every turn. Unless a case says otherwise, the store holds a passing check of each runtime on `0.6.0`, as `gw-admin setup` leaves it.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-43 | A job on `fake` at `0.6.0`; the version changes to `0.7.0` and the clock moves 61 s; another job; the version changes to `0.8.0-broken` and the clock moves 61 s; another job; then `runtimes` and one more job | No check before the first job; one passing `runtime:check` before the second, which ends `done`, and the row holds `ok` on `0.7.0`; the third job ends `failed` with `contract_failed`, the message naming `0.8.0-broken` and the `smoke` step; `fake` shows `contract_state: failed` and `disabled: true`; the last job is refused with `disabled_runtime` whose reason names the failed check; `fake-bare`, on the same CLI, shows `unchecked` | simulated |
| T0203-44 | No stored check; three jobs on `fake` at once | One `runtime:check` audit row only; all three end `done`, each started after the check ended; no check of `fake-bare`, which ran no job | simulated |
| T0203-45 | A second process sets `fake` to `updating`, then `stopping`, then clears it, then sets an `updating` that has expired; a running job, a queued follow-up, and new jobs on `fake` and `fake-bare` meanwhile | The gateway's own claim fails while `updating` holds; a new `fake` job gets `runtime_updating` and `runtimes` shows `activity: updating`; `fake-bare` jobs run; the running job ends `done` and the follow-up stays `queued`; under `stopping` a running `fake` job ends `interrupted` with a message saying the CLI is being updated; after the clear the follow-up ends `done`; the expired activity is ignored | simulated |
| T0203-46 | `[runtimes].daily_check = true` and `false` on gateways with no stored check | With `true` each runtime is checked once without any job; with `false` none is | simulated |
| T0203-47 | The engine's daily pass one hour and one day after a stored check | No check after one hour; one per enabled runtime after a day | simulated |

## Team folder cases

Project cases, not yet in the library's table: `[workspaces]` gives each team a shared folder under its root.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-48 | A client runtime-tool call with `name` and no `cwd`; a second one with `team: "1.1"` and no `cwd`; a third with an explicit `cwd`; then a gateway with `[workspaces].enabled = false` and no `cwd` | The first opens team `1.1` and its receipt `cwd` is `<root>/1.1`, a folder holding the marker file; the second has the same `cwd`; the third keeps its `cwd` and opens team `1.2` without a folder; with the folders off, `invalid_argument` (`cwd`) | simulated |
| T0203-49 | `idle_days = 1`: team `1.1` idle (its job done), team `1.2` running `wait`, an unknown-team folder `9.9` with the marker and an old modification time, a label folder `8.8` without the marker, and a symlink `7.7`; the engine's pass with the clock two days ahead; then a follow-up to the team `1.1` session | `1.1` and `9.9` removed, the `1.1` session archived, one `workspace:clean` audit row each; `1.2` kept for its active job, `8.8` for the missing marker, `7.7` as a symlink, and its target untouched; the follow-up makes the folder again and ends `done` | simulated |
| T0203-50 | `gw-admin teams clean` with `--dry-run`; with `--team 1.1` before it is idle; with `--team 1.1 --force`; with `--team 9.9`; with `--team x`; with the folders off | Dry run removes nothing and says what it would remove; the busy or recent team is kept; `--force` removes the idle team's folder with an `admin:workspace-clean` audit row; exit 3 for a missing team; exit 2 for a bad label and with the folders off | simulated |
| T0203-51 | A team whose client names a `cwd`: a new session in team `1.1` with `cwd` set to a project folder, then a new session with `team: "1.1"` and no `cwd`; a team opened without `cwd` (`1.2`), then a session with `team: "1.2"` and a project `cwd`, then one with `team: "1.2"` and no `cwd`; then, with the folder `1.2` deleted, a session with `team: "1.2"` and `cwd` set to `<root>/1.2`, and one more without `cwd`; then a gateway with `[workspaces].enabled = false` and a team that named a `cwd` | The second session of `1.1` works in the named folder, and no team folder `1.1` exists; in `1.2` the session after the project folder works there, not in the team folder; naming the team folder makes it again with its marker and moves the team back, so the last session works there too; with the folders off, a new session of the team without `cwd` works in the named folder | simulated |

## File channel cases

Project cases, not yet in the library's table, that continue the file channel cases `T0602-96` to `T0602-99` of [contract-tests/0602](../0602/README.md#file-channel-cases): `upload`, `download`, and `files` with the one-time URLs, on a `simple` key and a team opened without `cwd` unless a case says otherwise.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-52 | Paths `..`, `a/../../x`, `/etc/passwd`, a NUL, a backslash, `.`, a path through a symlink that leaves the folder, a symlink as the last component, and a symlink into the gateway data folder, with `upload`, `download`, and `files`; a link planted after a ticket was issued | `invalid_argument` or `not_found` each time and nothing is written outside the folder; a symlink that stays inside the folder is read but never written through; the marker file is refused; the planted link makes the PUT answer 400 and the GET 404 | simulated |
| T0203-53 | `upload` to an existing file with `overwrite` absent, `false`, and `true`; a ticket for an existing file with and without `overwrite`; a folder as target | `conflict` with `reason: exists` and the file unchanged until `overwrite: true`, then replaced atomically; a folder is `invalid_argument`; no temporary file stays | simulated |
| T0203-54 | `max_upload_mb = 1`, `inline_max_kb = 4`: inline content of 4097 and 4096 bytes; `download` with `inline` of a 5000-byte file; PUT of 1 MiB + 1 byte with `Content-Length`; PUT of 1 MiB + 64 kB chunked; PUT of exactly 1 MiB; PUT of 0 bytes | `invalid_argument` on `content` naming `inline_max_kb`, then the file; the large download answers a `url` and no `content`; both over-size PUTs answer 413 and leave no file; the exact and the empty PUT answer 201 | simulated |
| T0203-55 | Principal `bob` using the team `1.1` of principal `alice` with each tool; an unknown and a malformed team | `not_found` for each tool, `not_found` for `9.9`, `invalid_argument` for `x`; no file of `alice` changes | simulated |
| T0203-56 | GET `form_url`; viewing it twice; POST to `form_url`; multipart POST to the ticket with and without `Accept: text/html`; a POST with no file; a download ticket's `/form` and PUT | The page is HTML with a file input, the path escaped, no external asset, and a CSP with `default-src 'none'`, a script hash, no `unsafe-inline`, `connect-src 'self'`, `frame-ancestors 'none'`; viewing does not use the ticket; the multipart POST stores the file and answers 201 (HTML or JSON) and uses the ticket; the form POST answers 404, the empty POST 400, and the download ticket's form 404 and PUT 405 | simulated |
| T0203-57 | A team opened without `cwd`; a team opened with a project `cwd`; then that team with a new session naming its team folder; then a worker writing a file in the shared folder | `upload` and `files` target the team folder for the first team and the project folder for the second, with no team folder made for it; after the move back the folder is the team folder, and the project file stays; the client downloads the worker's file | simulated |
| T0203-58 | A ticket URL with `Host: evil.test`; with `Origin: https://evil.test`; an OPTIONS preflight and a GET with an allowed origin; a PUT with the page's own origin; `POST /mcp` without a key | 421; 403; 204 and 200 with `Access-Control-Allow-Origin` and an exposed `Content-Disposition`; 201 without a CORS grant; 401: the ticket URLs need no key, the MCP endpoint still does | simulated |

## Connector cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0203-59 | Four gateways: no `connectors` key; `[runtimes] connectors = true`; `[runtimes] connectors = false` with `[runtimes.fake] connectors = true`; `[runtimes] connectors = true` with `[runtimes.fake] connectors = false`; each runs a `fake` job `probe-connectors`, `probe-env GW_CAP_TOKEN`, `probe-env GW_MCP_URL`, `peer fake echo x` | The first lines are `off`, `on`, `on`, `off` (the runtime key beats the shared key, and the default is off); `set` and `set` every time, and `peer: echo: x`: the worker's own gateway entry works with connectors off | simulated |
| T0203-60 | Stateless handles (every lookup is scoped by the verified client): three jobs of client key A; their rows in `jobs` right after each receipt; `status` and `wait` on each handle from client key B of another principal; the configured `[results].ttl_s` | Each job handle matches `job_[0-9a-f]{16}` and each session handle `ses_[0-9a-f]{16}`, all distinct; each row exists before the job ends; every job ends `done`; key B gets `not_found` for each handle and tool; `ttl_s` is 604800 | simulated |

## Moved cases

These cases moved from [contract-tests/0602](../0602/README.md) when the engine became its own position ([ADR 0022](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0022-split-the-job-and-team-engine-into-0203.md)). Each old id stays reserved in `0602` and is never reused. Cases `T0203-39` to `T0203-42` are new.

| Old id | New id |
| --- | --- |
| T0602-02 | T0203-01 |
| T0602-03 | T0203-02 |
| T0602-04 | T0203-03 |
| T0602-05 | T0203-04 |
| T0602-06 | T0203-05 |
| T0602-07 | T0203-06 |
| T0602-08 | T0203-07 |
| T0602-09 | T0203-08 |
| T0602-10 | T0203-09 |
| T0602-11 | T0203-10 |
| T0602-13 | T0203-11 |
| T0602-14 | T0203-12 |
| T0602-15 | T0203-13 |
| T0602-16 | T0203-14 |
| T0602-17 | T0203-15 |
| T0602-54 | T0203-16 |
| T0602-55 | T0203-17 |
| T0602-56 | T0203-18 |
| T0602-58 | T0203-19 |
| T0602-60 | T0203-20 |
| T0602-61 | T0203-21 |
| T0602-62 | T0203-22 |
| T0602-63 | T0203-23 |
| T0602-72 | T0203-24 |
| T0602-73 | T0203-25 |
| T0602-74 | T0203-26 |
| T0602-75 | T0203-27 |
| T0602-76 | T0203-28 |
| T0602-77 | T0203-29 |
| T0602-79 | T0203-30 |
| T0602-80 | T0203-31 |
| T0602-81 | T0203-32 |
| T0602-82 | T0203-33 |
| T0602-83 | T0203-34 |
| T0602-85 | T0203-35 |
| T0602-86 | T0203-36 |
| T0602-87 | T0203-37 |
| T0602-89 | T0203-38 |
