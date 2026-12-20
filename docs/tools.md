# Tool reference

The MCP tools the gateway serves at `/mcp`, in `tools/list` order, with every parameter, default, result field, and error code. A key gets one of two tool sets: `simple` (the default) or `full` (keys created with `--tools full`). The schemas come from `app/packages/fastmcp/src/gw_tooling/tools.py`; the behavior comes from the job engine in `app/packages/gateway-team-jobs/`. For the everyday loop, read [usage.md](usage.md).

## Contents

- [Tool sets](#tool-sets)
- [Rules for every tool](#rules-for-every-tool)
- [Job record](#job-record)
- [Runtime tools](#runtime-tools)
- [wait](#wait)
- [status](#status)
- [stop](#stop)
- [reply](#reply)
- [runtimes](#runtimes)
- [File tools](#file-tools)
- [Full tool set](#full-tool-set)
- [Error codes](#error-codes)

## Tool sets

| Tool | Set | Scope | Worker may call | Refused while paused |
| --- | --- | --- | --- | --- |
| `claude`, `codex`, `antigravity`, `opencode` (one per enabled runtime, in configuration order) | `simple` | `run` | yes, starts a peer | yes |
| `wait` | `simple` | `read` | yes | no |
| `status` | `simple` | `read` | yes | no |
| `stop` | `simple` | `run` | yes, only peers it started | no |
| `reply` | `simple` | `run` | yes | yes |
| `runtimes` | `simple` | `read` | no | no |
| `upload` | both | `run` | no | no |
| `download`, `files` | both | `read` | no | no |
| `assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers` | `full` | see [Full tool set](#full-tool-set) | no | the writing tools |

- With four runtimes enabled, a `simple` client key sees nine core tools and a `full` key sees twelve. Each set includes three additional file tools by default. Workers see eight tools on `mcp-agent-gateway-team` because their simple set excludes `runtimes` and the file tools.
- With `[files].enabled = false` the file tools are not listed.
- A runtime tool is named after its `[runtimes.<name>]` table. A disabled runtime's tool is hidden from `tools/list`; a direct call answers `disabled_runtime`.
- `tools/list` is built per request from the caller's key, so a key or runtime change shows on the client's next `tools/list`.

## Rules for every tool

- A client key has scopes `read`, `run`, and `admin`; keys get `read,run` unless created with `--scopes`. A call to a tool outside the key's scope or tool set returns `insufficient_scope` with `scope` or `tool_set`.
- The simple tools reach only the caller's teams: the teams the key opened, or for a worker the one team of its job. A job or team outside that reach returns `not_found`. The full tools reach every session and job of the key's principal.
- Every input schema has `"additionalProperties": false`: an unknown field returns `invalid_argument` with `field`.
- A session argument takes the session id (`ses_<16 hex>`) or its name. A name matches `^[a-z0-9][a-z0-9-]{0,39}$` and is unique per principal. A job argument matches `^job_[0-9a-f]{16}$`. A team argument matches `^[0-9]+\.[0-9]+$`, such as `1.2`.
- A business failure returns `isError: true` and `structuredContent.error` = `{"code", "message", ...extra fields}`. Success returns `structuredContent` and the same JSON as one text block.
- Rate limits per principal: `limits.calls_per_min` tool calls (default 60) and `limits.assign_per_min` calls of `assign` and the runtime tools together (default 10), each over a 60-second window. Excess calls return `rate_limited` with `retry_after_s`.
- While the gateway is paused (`gw-admin pause`), the tools that start or change work return `paused`; reads, `stop`, and `interrupt` keep working.
- Every call writes one audit row with the arguments, secrets redacted.

## Job record

`wait`, `status` with `job`, `result`, and the final result of a task use this object. Fields that do not apply are `null`.

| Field | Type | Meaning |
| --- | --- | --- |
| `job` | string | Job id, `job_<16 hex>` |
| `session` | string | Session id, `ses_<16 hex>` |
| `name` | string or null | Session name |
| `state` | string | `queued`, `running`, `done`, `needs_input`, `failed`, or `interrupted` ([usage.md](usage.md#job-states)) |
| `answer` | string or null | The worker's final message |
| `questions` | array of strings | The items under the `Questions for the lead` heading, or the declined permission request, when `state` is `needs_input`; otherwise `[]` |
| `error` | object or null | `{"code", "message"}` when `state` is `failed` or `interrupted` |
| `runtime`, `model`, `effort` | string or null | The session's runtime, model, and effort |
| `cwd` | string or null | The session's resolved folder |
| `label`, `team` | string | The job label, such as `1.1/2`, and its team, such as `1.1` |
| `started_by` | object or null | `{"job", "label"}` of the worker that started this peer; null for a client job |
| `peer_jobs` | array | The peers this job started: `{"job", "label", "runtime", "state"}` each |
| `root_job` | string | The client job the peer chain began with (the job itself for a client job) |
| `parent_job` | string or null | Repeats `started_by.job` |
| `created_at`, `started_at`, `finished_at`, `deadline_at` | string or null | ISO 8601 times |
| `seconds_since_last_event` | number or null | For an unfinished job: seconds since the runtime last reported activity |
| `latest_message` | string or null | For an unfinished job: the worker's latest message |
| `usage` | object | Runtime counters plus `wall_s` and `peers` |

## Runtime tools

`claude`, `codex`, `antigravity`, and `opencode` start a job on their runtime. They return at once; the job runs in the background.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `task` | string, required | none | 1 to 100000 characters; the task for the worker |
| `cwd` | string | worker: its own `cwd` | Optional. Without it a new session from a client works in the folder of the team's newest session that the client opened (a named project folder or the team folder), else in its team folder (`[workspaces]`, by default `<data folder>/teams/<team label>`); the receipt's `cwd` names it. With team folders off, a new session of a team that never named a folder needs it. Absolute; see [cwd rules](#cwd-rules). A worker's peer must use its own `cwd` or a folder inside it |
| `name` | string | none | Required for a new session; pattern `^[a-z0-9][a-z0-9-]{0,39}$`; `conflict` when the name is taken |
| `session` | string | none | Name or id of an existing session of this runtime; makes the call a follow-up |
| `model` | string | the runtime's default model in `runtimes` | Up to 100 characters; must be a listed model |
| `effort` | string | the model's default effort | Up to 20 characters; must be one of the model's efforts |
| `timeout_s` | integer | `limits.job_timeout_s` (3600) | At least 60; capped at `limits.job_timeout_s` |
| `team` | string | none: the first call opens a team | The team label from the first receipt of this conversation; pass it in every later call |

- Team choice, in order: a worker's own team; the team of `session`; the named `team` of the caller's key; otherwise a new team. A `team` that conflicts with the worker's team or the session's team returns `invalid_argument` with `field: "team"`; another key's team returns `not_found`.
- A `session` of another runtime returns `invalid_argument` with `field: "session"`. A follow-up with a `name`, `cwd`, `model`, or `effort` that differs from the session's returns `invalid_argument`.
- When another queued or running session uses the same resolved `cwd`, the call succeeds and `warnings` names that session.
- At most `limits.max_running` jobs (default 4) run at once on the host, and a session runs one job at a time; the rest stay `queued`.

Receipt, when the client did not request an MCP task:

```json
{"job": "job_81c0a1b2c3d4e5f6", "session": "ses_1f2e3d4c5b6a7980", "name": "fix-login",
 "cwd": "/home/me/code/app", "state": "queued", "warnings": [],
 "label": "1.1/1", "team": "1.1",
 "next": "The job runs in the background in team 1.1. Pass team: \"1.1\" in every later call of this session. Call wait(jobs: [job]) to block for up to 90 s, or keep working and call status(job) later."}
```

- From an interactive Codex session on the gateway host, with `notify_codex = true`, the receipt adds `notification` and `next` says to wait for that message or poll ([usage.md](usage.md#codex-completion-messages)).
- A client that declares MCP tasks (the `io.modelcontextprotocol/tasks` extension on revision 2026-07-28, or `params.task` on 2025-11-25) gets a task instead of the receipt; the task's final result is the job record, and `needs_input` maps to `input_required` (2026-07-28) or `completed` with the questions (2025-11-25).
- Errors: `invalid_argument`, `not_found`, `conflict`, `cwd_not_allowed`, `disabled_runtime`, `runtime_updating`, `limit_exceeded`, `paused`, `rate_limited`, `insufficient_scope`.

### cwd rules

1. `cwd` must be absolute, else `invalid_argument`.
2. The gateway resolves symlinks and `..` with `realpath`.
3. The resolved path must be an existing directory, else `cwd_not_allowed` with `reason: "not a directory"`.
4. When `[workspaces].enabled` is true and the path lies strictly inside `[workspaces].root` (by default `<data folder>/teams`), it is allowed.
5. Otherwise it must equal or lie under one entry of `allowed_roots`, else `cwd_not_allowed` with `reason: "outside allowed roots"`.
6. Otherwise it must not be, contain, or lie under the gateway's data folder or configuration folder, else `cwd_not_allowed` with `reason: "gateway directory"`.

`cwd` is only where the worker starts. Under `approvals = "auto"` the worker may read, write, and run commands anywhere the user can ([SECURITY.md](../SECURITY.md)).

## wait

Block until jobs end, for up to 90 seconds.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `jobs` | array of strings | none | 1 to 8 job ids |
| `team` | string | none | Wait for every job of the team, including jobs that start while waiting |
| `timeout_s` | integer | `60` | 1 to 90 |
| `mode` | string | `"all"` | `"all"` returns when every job is final; `"any"` when one is |

- Give exactly one of `jobs` or `team`, else `invalid_argument`.
- Result: `{"finished": [<job record>], "running": ["<job>"], "timed_out": <bool>}`.
- The gateway sends an SSE comment every `keepalive_s` seconds while the call is open.

## status

Read a job, a team, or your teams. Never waits.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `job` | string | none | A job of your teams |
| `team` | string | none | A team of your key (a worker: its own team) |

- Give at most one of `job` or `team`; both return `invalid_argument`.
- With `job`: the job record.
- With `team`: `{"team", "jobs": [...]}`, oldest first, each item with `job`, `label`, `session`, `name`, `runtime`, `state`, `started_by` (a label), `summary` (the first 80 characters of the task), `created_at`, and `updated_at`.
- With neither, from a client: `{"teams": [...]}`, newest first, at most 50, each with `team`, `created_at`, `runtimes`, `states` (jobs per state), and `jobs` (the queued and running ones). From a worker: its own team.

## stop

Stop one job or a whole team. `stop` never cascades to peers.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `job` | string | none | A queued job is dropped as `interrupted`; a running job is interrupted |
| `team` | string | none | Client only: drop every queued job and interrupt every running job of the team |

- Give exactly one of `job` or `team`, else `invalid_argument`.
- A worker may stop only the peers it started; another job, or `team`, returns `not_found`.
- Result: `{"method": "stop", "interrupted": ["<job>"], "dropped": ["<job>"]}`.
- Errors: `invalid_argument`, `not_found`, `no_running_job` (the job is already final).

## reply

Send text to a session: steer its running job, or start a follow-up.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `job` | string | none | Names the job's session |
| `session` | string | none | Name or id |
| `text` | string, required | none | 1 to 20000 characters |

- Give exactly one of `job` or `session`, else `invalid_argument`.
- When the session's job is running and the runtime can steer (`claude`, `codex`, or `opencode` with negotiated steering): the text joins the running turn, and the result is `{"job", "method": "steer"}`.
- Otherwise: a follow-up job in the same session and team, with the receipt fields plus `"method": "assign"`. From a worker it is a peer.
- A worker may not reply to its own session (`invalid_argument`), because the follow-up would queue behind its own running job.
- Errors: `invalid_argument`, `not_found`, `disabled_runtime`, `runtime_updating`, `limit_exceeded`, `paused`, `rate_limited`.

## runtimes

List each runtime for a client key. No parameters. A worker's capability token gets `insufficient_scope`.

```json
{
  "runtimes": {
    "codex": {
      "cli": "/home/me/.local/bin/codex", "version": "<cli version>", "logged_in": true, "auth_method": "<method>",
      "approvals": "auto", "connectors": "off",
      "supports": ["archive", "delegate", "delete", "interrupt", "resume", "steer"], "unsupported": ["background"],
      "disabled": false, "disabled_reason": null,
      "contract_state": "ok", "contract_checked_at": "<ISO time>", "contract_cli_version": "<cli version>",
      "contract_reason": null, "activity": null,
      "usage": {
        "windows": [
          {"label": "primary", "percent_left": 91, "resets_at": "2026-12-20T05:36:03Z", "window_minutes": 10080}
        ],
        "credits": {"has_credits": true, "unlimited": false, "balance": "5", "available_reset_credits": 1}
      },
      "models": {"<model id>": {"efforts": ["low", "medium", "high"], "default": true, "default_effort": "medium"}}
    }
  },
  "warnings": []
}
```

- `usage` shows plan availability. Job records separately report the worker's token usage. Both `runtimes` and `catalog` share a 60-second cache per runtime. A failed read returns `null` and adds a warning. Disabled, updating and stopping runtimes, Claude and OpenCode return `null` without reading a meter.
- Codex reads `account/rateLimits/read`. Each available `primary` or `secondary` window reports the percent left, UTC reset time and duration in minutes. Missing times or durations are `null`. Optional `credits` contains the reported balance and flags when present. Only the count of available reset credits is exposed. The gateway never spends a reset credit.
- Antigravity reads `agy usage`. A label such as `Gemini Models / Weekly Limit Remaining` identifies the group and window. The weekly window spans 10080 minutes and the five-hour window spans 300; another label gets `window_minutes: null`. An empty or missing reset time becomes `null`. A window that reports a word instead of a percentage, such as `disabled`, has `percent_left: 0` and `state` set to that word; other windows have no `state` key. An unreadable line is skipped and the other windows are kept.
- OpenCode supports interrupt, resume, delete, peer delegation and negotiated steering. It has no native archive or background support. The model list starts with empty efforts. Once a session selects a model, its offered effort variants become available for new sessions.
- `connectors` is `off` when the runtime keeps its own MCP servers and connectors away from workers, `on` when `connectors = true`, and `not enforced` when it is off in the configuration but enforcement is unavailable or unverified (Antigravity and OpenCode); see [Connectors](configuration.md#connectors).
- `contract_state` is `ok` or `failed` for the CLI version installed now, or `unchecked` when no check covers that version yet. `contract_reason` is set only when the state is `failed`.
- `activity` is `updating` or `stopping` while `gw-admin runtimes update` holds the runtime, `checking` while a check runs, else null.
- `disabled_reason` names why a runtime is off: `disabled in configuration`, `CLI not found at <cli>`, `not logged in`, an unsupported CLI version, or `contract check failed on <version>: <reason>`.
- Version and login status are cached for 60 seconds, model lists for 10 minutes; a failed model listing returns the last known list with a warning.
- No field reports the latest available CLI version: no vendor documents a command for it.

## File tools

`upload`, `download`, and `files` move files between the client and a team's current folder: the folder of the newest session the team's client opened, else the team folder (made when missing). They are in both tool sets and need `[files].enabled` (the default). A worker does not have them: it reads and writes the folder directly. Read [usage.md](usage.md#send-and-fetch-files) for how to use them from a browser or a phone.

Rules for every path argument: relative to the folder, `/` separators, no `..` segment, no absolute path, no NUL, no backslash; at most 1024 characters. A symlink that leads out of the folder, and any path in the gateway's data or configuration folder, is refused with `invalid_argument` (`field: "path"`). The team must belong to the key (`not_found` otherwise).

| Tool | Scope | Parameters | Result |
| --- | --- | --- | --- |
| `upload` | `run` | `team` and `path` (required), `content` (base64, decoded size at most `[files].inline_max_kb`), `overwrite` (default `false`) | With `content`: `{"path", "size", "digest"}` after the file is written. Without it: a ticket `{"path", "url", "method": "PUT", "form_url", "expiresAt", "maxSize"}` |
| `download` | `read` | `team` and `path` (required), `inline` (default `false`) | `{"path", "size", "digest", "url", "expiresAt"}`; with `inline: true` and a file of at most `inline_max_kb`, `{"path", "size", "digest", "content"}` (base64) and no `url` |
| `files` | `read` | `team` (required), `path` (a subfolder; default the folder itself) | `{"folder", "entries": [{"path", "size", "modified", "type"}], "truncated"}`: one level, sorted by name, at most 500 entries; `type` is `file`, `dir`, or `link`; `path` is relative to the folder |

- `digest` is `sha256:<hex>`; `expiresAt` is ISO 8601 UTC. The marker file `.mcp-agent-gateway-team` is never listed and never written.
- `upload` writes to a temporary file in the target folder and renames it, creates missing subfolders, and refuses to replace a file unless `overwrite` is `true` (`conflict`, `reason: "exists"`). It never writes through a symlink or onto a folder. With a ticket, the refusal comes when the ticket is issued and again when the bytes arrive.
- `content` over `inline_max_kb` is `invalid_argument` with `field: "content"`: omit it to get a ticket.
- The URL starts with `https://<public_hostname>` (and `public_path`, else `/mcp`) when the call came through the public host, and with `http://127.0.0.1:<port>/mcp` when it came over loopback.

### Ticket URLs

A ticket URL is `<endpoint>/files/<token>`, on `/mcp` and on `public_path`. The token is 43 URL-safe characters, kept in the gateway's memory; it is the only credential, so the URL needs no `Authorization` header. A ticket is bound to one folder, path, direction, and size, expires after `[files].ticket_ttl_s`, and is used up by the first transfer that starts, whether it succeeds or fails: after a failure, call the tool again. An unknown, used, or expired token answers 404 with no body.

| Request | Ticket | Answer |
| --- | --- | --- |
| `GET <url>` | download | 200 with the file: `Content-Type: application/octet-stream`, `Content-Disposition: attachment; filename*=UTF-8''<name>`, `Content-Length`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store` |
| `PUT <url>` with the raw file as the body | upload | 201 with `{"path", "size", "digest"}`; 413 over `maxSize` (checked while streaming); 409 when the file exists and `overwrite` was not set; 400 for a path that is no longer allowed |
| `POST <url>` as `multipart/form-data` with one file part | upload | The same as `PUT`; needs `Content-Length`, else 411. Answers an HTML page when the request accepts `text/html` |
| `GET <form_url>` (`<url>/form`) | upload | A self-contained HTML upload page with a file chooser; it does not use up the ticket |
| `OPTIONS <url>` | any | 204 with CORS headers for an origin in `allowed_origins` |

The Host and Origin checks of the MCP endpoint apply: 421 for another `Host`, 403 for an `Origin` that is neither in `allowed_origins` nor the page's own host. An origin in `allowed_origins` gets `Access-Control-Allow-Origin` on these routes only.

## Full tool set

Keys created with `gw-admin key create --tools full` or `gw-admin connect <client> --tools full` get the 12 tools of 0.5.0 instead of the simple set. They read by principal, so a job assigned from one client can be collected from another `full` key of the same principal. A worker never calls them.

| Tool | Scope | Parameters | Result |
| --- | --- | --- | --- |
| `assign` | `run` | `text` (required), `session`, `name`, `cwd`, `runtime`, `model`, `effort`, `timeout_s`, `budget_s` (at least 60, capped at `limits.chain_budget_s`), `caller_label` | The receipt; `assign` passes no `team`: a follow-up joins its session's team, a new session opens a new team |
| `steer` | `run` | `session`, `text` (both required) | `{"job", "method": "steer"}`; `antigravity` returns `unsupported` |
| `interrupt` | `run` | `session` (required), `cascade` (default `true`: also interrupt every running peer this job started) | `{"job", "method": "interrupt", "interrupted": [...]}` |
| `list` | `read` | `all` (needs `admin`), `archived`, `cwd` | `{"sessions": [...]}`, newest activity first |
| `result` | `read` | exactly one of `job` or `session` | The job record; with `session`, the latest record plus `jobs` |
| `transcript` | `read` | `session` (required), `since`, `limit` (1 to 200, default 50), `job` | `{"events": [...], "next", "more"}`; secrets appear as `[redacted]` |
| `archive`, `unarchive` | `run` | `session` (required) | `{"session", "method", "warning"}`; a session with a queued or running job is `conflict` |
| `delete` | `run` | `session` (required) | Removes an idle session with its jobs and events; never touches files in `cwd` |
| `prune` | `run` | `older_than` (hours, default 24) | `{"archived", "stopped_process_groups", "warnings"}`; never deletes |
| `catalog` | `read` | none | The `runtimes` entries plus `limits`, `peers`, `allowed_roots`, `workspace_root` (the team-folder root, or null when off), `revision`, `tasks`, `paused`, and `warnings` |
| `peers` | `read` | `job` (required) | `{"root_job", "team", "jobs": [...], "remaining": {"peer_jobs_this_hour", "concurrent", "budget_s"}}` for the job's peer chain |

## Error codes

| Code | When | Extra fields |
| --- | --- | --- |
| `invalid_argument` | Schema or rule violation | `field`; the valid values for a bad `model` or `effort` |
| `not_found` | Unknown job, session, or team, or one outside the caller's reach | `handle` |
| `conflict` | Session busy, name taken, database busy | `reason` |
| `cwd_not_allowed` | `cwd` fails the [cwd rules](#cwd-rules) | `cwd`, `reason` |
| `no_running_job` | `steer`, `interrupt`, or `stop` with nothing running | |
| `unsupported` | The runtime lacks the operation | `runtime`, `operation`, `advice` |
| `disabled_runtime` | Runtime off, CLI missing, logged out, or its contract check failed on the installed CLI version | `runtime`, `reason` |
| `runtime_updating` | `gw-admin runtimes update` holds the runtime | `runtime`, `reason` |
| `limit_exceeded` | Team or chain limit | `limit` (`peer_jobs_per_hour`, `concurrent_per_team`, `budget`), `value`, `max` |
| `paused` | The gateway is paused | |
| `insufficient_scope` | The key lacks the tool's scope, the tool is outside the key's tool set, or `list` with `all` lacks `admin` | `scope` or `tool_set` |
| `rate_limited` | Per-principal rate limit | `retry_after_s` |

The file tools use the same codes: `invalid_argument` for a bad `path` or `content`, `not_found` for a team outside the caller's reach, a missing file or folder, or a team with no folder (team folders off and no `cwd` named), `conflict` (`reason: "exists"`) for a file that exists, `limit_exceeded` (`limit: "file tickets"`) when 1000 tickets are open, and `insufficient_scope` for `upload` with a `read` key.

Job `error.code` values in a job record: `interrupted`, `timeout`, `gateway_restart` (the gateway restarted while the job was unfinished), `contract_failed` (the runtime's contract check failed on the installed CLI version), `runtime_failed`, `runtime_unavailable`, and `runtime_auth`.

HTTP answers for a ticket URL are in [Ticket URLs](#ticket-urls). HTTP answers before any tool runs: 421 for a bad `Host`, 403 for a present `Origin` not in `allowed_origins`, 404 for another path, 405 for any method other than `POST` on `/mcp` or `public_path`, 400 for a key in the query string, malformed JSON-RPC, or an unsupported protocol revision (in `_meta`, or in the `MCP-Protocol-Version` header of a request after `initialize` that has no `_meta` revision), 413 for a body over 4 MiB, 401 for a missing or invalid key, and 429 with `Retry-After` after repeated failed key attempts.
