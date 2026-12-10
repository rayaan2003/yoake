# Changelog

All notable changes to this project are documented here. Format loosely
follows [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [0.3.0] - 2026-12-10

### Added

- **A runnable Slack approval example**,
  [examples/slack_approval.py](examples/slack_approval.py): a stand-in
  email tool that waits for named Slack reviewers, showing an approval, a
  rejection and a timeout and what the audit log records for each. It runs
  in CI against a stand-in for Slack, along with checks that a reaction
  from someone not on the approver list can't authorize a call, that a
  rejected or expired call never reaches the tool, and that the log keeps
  the approval and the tool's outcome as separate entries.
- **`yoake install claude-code`** puts every tool call Claude Code makes
  through yoake: Bash, file reads and edits, web fetches and MCP tools,
  which the MCP proxy can't see. It adds PreToolUse, PostToolUse,
  PostToolUseFailure and SessionEnd hooks to `~/.claude/settings.json`
  (`--scope local` for `.claude/settings.local.json`) that run
  `yoake hook claude-code` from the Python yoake is installed in, keeping
  every other hook and setting; running it again replaces them and
  `yoake uninstall claude-code` removes them. The policy is
  `~/.yoake/policy.yaml` (or `--policy`); with none, calls are only
  recorded. Blocked calls are denied with the reason. `approve` rules
  bring up Claude Code's own permission prompt and are logged `asked`,
  then `approved` when the call runs or `denied` if the session ends
  without it; `--approval slack`, `dashboard` or `deny` decide them
  instead. Failures are recorded with Claude Code's error, including a
  Bash command's exit code. A call yoake can't check is blocked: the
  PreToolUse hook is set to fail closed. Each session is one hash chain,
  and limits and the breaker count per session, through a locked state
  file per session under `~/.yoake/claude-code/`, removed when it ends.
- **A starter policy for Claude Code.** `yoake install claude-code` writes
  `~/.yoake/policy.yaml` when there isn't one (and no `--policy` or
  `--dashboard-url` was given), so yoake does something from the first
  session. It blocks force-pushing main or master and `rm -r` on `/` or the
  home folder, and watches in shadow mode for secrets files (`.env`, SSH,
  AWS and GPG keys, `.pem`), `curl | sh`, and publishing or deploying;
  the breaker is in it, commented out. Install never overwrites an
  existing policy. Every rule is tested against the commands it should
  catch and harmless ones it mustn't (`--force-with-lease`,
  `rm -rf ./build`, `.env.example`).
- **The digest opens with a summary**: a Calls line (totals, and what
  shadow rules would have stopped), a Status line (running or stopped by
  `yoake stop` or the breaker, and whether the log is intact) and up to
  three suggestions worked out from the log: approvals that timed out with
  no answer, shadow rules that would have stepped in, and a log where no
  rule matched anything. Failed calls get no suggestion, since agents fail
  and retry while debugging. The same
  summary leads the Slack message and the HTML page. It replaces the
  separate "Log integrity" line. Cost isn't in it: yoake sees tool calls,
  not model usage.
- `AuditLogger(chain=...)` carries on a chain from another logger's
  `chain_tip`; `Limit.saved_usage()` / `restore_usage()` and
  `Breaker.saved_trouble()` / `restore_trouble()` carry counts into a later
  process; `guard.evaluate_call()` evaluates a call in two steps for
  callers that get the approval answer another way; `audit.jsonl_sink()` is
  public.
- **`yoake stop [REASON]` and `yoake resume`.** `stop` writes
  `~/.yoake/STOP` (or `$YOAKE_STOP_FILE`); while it exists, every agent and
  MCP proxy using yoake on the machine blocks every tool call, before any
  rule or limit and even in shadow mode, with the reason. Running agents
  stop at once and stay stopped through restarts. A stop file that exists
  but can't be read still stops.
- **Breaker.** `breaker: {trip_after: 5, within: 10m}` in a policy (or
  `PolicyEngine(breaker=Breaker(...))`) stops every tool call yoake guards
  on the machine, by writing the stop file, after that many blocked or
  denied calls in the window: an agent repeatedly trying what the policy
  or its reviewers refuse. It stays stopped until `yoake resume`. Off
  unless set, and off in shadow mode. **Behavior change from the
  unreleased version on `master`:** calls that ran and failed no longer
  count, so a test-fix-retry loop can't trip it. It doesn't detect whether
  work is stuck or finished.

- **Limits** cap how often a tool runs (`max_calls: 20, per: 1h`) or how
  much of one argument adds up (`sum_arg: amount, max: 500, per: 24h`)
  over a sliding window, under `limits:` in a YAML policy or
  `PolicyEngine(limits=[Limit(...)])`. They apply after the rules, to calls
  the rules let through; a call over a limit is blocked, or sent for
  approval with `action: approve`, and is audited like any other block, so
  the digest shows it. An amount that isn't a finite number counts as over
  the limit and negative amounts count as positive. `shadow: true` works as
  for rules. Counts are kept in memory per process and reset on restart.
  Limits count tool calls, not model token spend.
- **`yoake digest --slack-channel CHANNEL`** posts the digest to Slack
  instead of printing it, with the bot token in `$SLACK_BOT_TOKEN` (the
  `slack` extra, same bot as approvals). It shows up to 10 blocked, denied
  or failed calls with their tool, reason and time, then shadow-rule hits,
  totals and the most-used tools, and whether the log's hash chains are
  intact. Call args are left out. Text the agent wrote is escaped, so a
  reason containing `<!channel>` can't ping the channel. Run it from cron
  for a morning digest. `yoake.digest_render.render_slack()` returns the
  message for posting it yourself.
- **Project website** at https://rayaan2003.github.io/yoake/, a static page
  in `site/` deployed to GitHub Pages on every change to it.
- **`yoake digest [FILE]`** reports what the agents behind an audit log
  did: blocked, denied and failed calls first (with args and the reason),
  then calls shadow rules would have stopped, totals, the most-used tools
  and a line per session. It also says whether the log's hash chains are
  intact. `--since 8h` sets the window (default `24h`) and `--html FILE`
  writes a self-contained page. `yoake.digest.summarize()` and
  `yoake.digest_render` are the same thing from Python.
- **Redacted approval requests.** `SlackApprovalHandler(redact_args=True)`
  and `DashboardApprovalHandler(redact_args=True)` mask PII/secrets in the
  args reviewers see, so they aren't copied into Slack's message history or
  the dashboard's database. The MCP proxy takes `--redact-approval-args`.
  Off by default: reviewers usually need the real values to decide. Policy
  and the tool still get the raw args either way.
- **Hash-chained audit log.** Every event now carries `chain_id`, `seq`,
  `prev_hash` and `hash` (SHA-256), linking the events from one
  `AuditLogger`. `yoake verify-audit [FILE]` (default
  `~/.yoake/audit.jsonl`) reports events that were edited, removed or
  reordered, by line, and exits 1 if any were. Events written by earlier
  versions are counted and skipped. `yoake.audit_chain.verify_audit_log()`
  is the same check from Python.
- **`yoake verify-audit --dashboard-url`** also compares each chain with
  the dashboard's copy, catching what the file alone can't: an event
  rewritten with its hash recomputed, and events cut from the end. Events
  the dashboard never received are reported as warnings and don't fail the
  check. New: `GET /api/chains/<chain_id>` on the dashboard and
  `yoake.dashboard.fetch_chain_hashes()`.
- **The dashboard keeps the hash chain.** `DashboardAuditSink` sends
  `chain_id`, `seq`, `prev_hash` and `hash`; the dashboard stores them
  (migrated on startup) and refuses, with a 409, an event that claims a
  seq its chain already has. The `/audit` page lists gaps and broken links
  in every chain, and filters by `chain_id`. Events from older SDKs are
  stored without chain fields, as before.
- `yoake.scanning.redact_value()`: `redact()` applied throughout a
  JSON-like value. The audit log's arg redaction now uses it.

### Changed

- `SlackApprovalHandler` reads reactions from the channel id Slack returns
  when it posts the request, so a channel name such as `#approvals` works
  as well as an id.
- `yoake digest --since` rejects a zero or negative duration.
- The digest shows a denied or failed call's args from its `asked` event
  when the decision itself was logged without them.
- The terminal digest keeps every line of a multi-line error (a failed
  Bash command's exit code, then its output) under its call, up to four
  lines, instead of starting the second line at the margin. The HTML
  digest keeps the line breaks.
- The website below the hero tells one night three ways: what the agent
  says ("Done. All tests pass, and the fix is on main."), what yoake saw
  (the night's tool calls on a timeline, with the failed `pytest`, the
  blocked force-push, the merge that never ran and a watched `cat .env`),
  and what you read at 07:00 (the digest, leading with its summary). Then
  one line with the three ways in and their commands. On phones the statue
  sits below the words instead of behind them.
- The README leads with one job: requiring approval from selected Slack
  users before a Python agent runs a tool, and recording the decision and
  outcome. It covers Slack setup (bot scopes, channel and member ids), what
  the log records, how waiting, timeouts and failures behave, and other
  tools for nearby jobs. The website leads with `yoake install
  claude-code`.
- The website is redesigned: a Roman statue working at a laptop, printed
  in purple halftone by a WebGL shader that ripples under the cursor, with
  the Claude, OpenAI and Gemini marks floating over the laptop; then one
  comparison table (ask the agent vs ask yoake), a sample digest and what
  it works with. Without WebGL the hero falls back to a plain gradient, and
  reduced motion gets a still frame.
- The README is cut down to the pitch and a quick start; the reference
  material moved to [docs/guide.md](docs/guide.md).
- **Renamed to yoake.** The PyPI package and the import are both `yoake`
  (was `bastionguard` / `bastion`), the command is `yoake`, the default
  paths are `~/.yoake/` and `yoake_audit.jsonl`, and the environment
  variables start with `YOAKE_`. Nothing reads the old names: reinstall as
  `yoake`, update imports, and move `~/.bastion/` to `~/.yoake/`. The
  dashboard's session cookie is renamed too, so sign in again.

## [0.2.0] - 2026-11-06

### Added

- **MCP proxy.** `bastion mcp-proxy --policy policy.yaml -- <server
  command>` puts policy, approvals and the audit log in front of any stdio
  MCP server, for any MCP client (Claude Desktop, Cursor, Claude Code),
  with no code changes. Blocked calls get an error result the model can
  read and never reach the server. Approvals go to Slack (`--approval
  slack`) or the dashboard (`--approval dashboard`), and audit events to
  `~/.bastion/audit.jsonl` or the dashboard. No new dependencies: it
  relays JSON-RPC, so it supports both pre-2026 sessions and the
  stateless 2026-07-28 protocol. Adds the `bastion` command.

- **Slack approver allow-list.** `SlackApprovalHandler(approvers=[...])`
  takes Slack user ids; only their reactions count, approve or deny, and
  the message @-mentions them. Without it anyone in the channel can
  decide, as before. Reactions are now fetched with `full=True` so Slack
  can't truncate the list of who reacted.

- **Approval waits no longer block the event loop.** The OpenAI Agents
  integration, `guarded_can_use_tool()`, and async tools wrapped by
  `guard()` / `guard_tools()` / `guarded_tool_node()` now wait for a human
  on a worker thread, so other tool calls and agents on the same loop keep
  running. Previously only the Claude Agent SDK hook did. Approval waits
  use bastion's own thread pool rather than the loop's default one, which
  the OpenAI Agents SDK needs for sync tools. New public helper:
  `bastion.guard.evaluate_and_record_async()`.

- **Who approved or denied.** `approved`/`denied` audit events carry
  `approver` (`slack:<user id>`, `console:<os user>`, `dashboard:ui` /
  `dashboard:api`; empty on a timeout). Slack and dashboard approval
  requests include the call's `call_id` and `session_id`; the dashboard
  stores them, shows the approver on the audit log and links each pending
  approval to its audit trail.

- **Audit args are redacted by default.** PII/secrets found by the scanner
  are masked in logged args (`"[REDACTED:ssn_us]"`), including nested
  values and numbers. Policy and the tool still see raw args.
  `AuditLogger(redact_args=False)` restores the old behaviour.

- **Tool-call outcomes and `call_id`.** After an allowed call runs, a
  `completed` or `failed` event (with the redacted error) is recorded.
  Every event about one call — `would_*`, decision, outcome — shares a
  `call_id`, using the framework's tool-call id where available. The
  dashboard stores it (migrated on startup), filters by it, and links each
  row to its call.
- **`guarded_hooks()`** for the Claude Agent SDK: a `PreToolUse` hook that
  enforces policy on every tool call, plus `PostToolUse` /
  `PostToolUseFailure` hooks for outcomes. `guarded_can_use_tool()`
  only ran when the SDK's own permission rules would prompt, so tools
  pre-allowed via `allowed_tools` or settings files, and every tool under
  `permission_mode="bypassPermissions"`, skipped policy entirely. The hook
  fails closed if it errors, defaults to a 600s timeout so approvals aren't
  cut off, and runs approvals on a worker thread instead of the event loop.

- **Shadow mode.** `Rule(shadow=True)` / `PolicyEngine(shadow=True)` (and
  `shadow: true` in YAML, per rule or top-level) evaluate rules and audit
  their outcome as `would_block` / `would_approve` / `would_allow` without
  enforcing it or calling the approval handler. A shadow rule never changes
  the enforced outcome of the rules behind it. Dashboard audit log colours
  and filters `would_*` events.

### Changed

- **`ApprovalHandler` interface (breaking):**
  `request_approval(tool_name, args, reason) -> bool` is now
  `request_approval(request: ApprovalRequest) -> ApprovalDecision`. To
  migrate a custom handler, read `request.tool_name` / `.args` / `.reason`
  and return `ApprovalDecision(approved=..., approver=...)`.
- Slack approval: a deny reaction now wins when both reactions are
  present (previously approve did).
- **Module moves (breaking imports):**
  `bastion.integrations.slack` → `bastion.approval.slack`,
  `bastion.integrations.dashboard` → `bastion.dashboard`.
  `bastion.integrations` now holds agent-framework adapters only.
  `from bastion.approval import ApprovalHandler` is unchanged.
- `Decision.reason` is now a field rather than a computed property, and
  the no-match reason names the real default (`default block`, not always
  `default allow`).

### Fixed

- Redacting a card number also removed the space or dash after it
  (`"card 4111… declined"` → `"card [REDACTED:credit_card]declined"`).

- **Policy bypass on async LangChain tools.** `guard_tools()` /
  `guarded_tool_node()` only wrapped a tool's `.func`, so a tool with a
  `.coroutine` (async, or built with both) ran unguarded via `ainvoke` —
  the path LangGraph's `ToolNode` takes in an async graph. Async-only tools
  raised `TypeError`. Both `.func` and `.coroutine` are now guarded, and
  `guard()` returns an async wrapper for coroutine functions.
- **Dashboard audit sink could break tool calls.** It POSTed synchronously
  before every allowed tool ran, so a slow or unreachable dashboard stalled
  or failed every call. It now ships on a background thread: failures are
  logged on the `bastion` logger instead of raised, and pending events are
  flushed at interpreter exit. Non-JSON arg values are stringified, same as
  the JSONL sink.
- **`aws_secret_access_key` detection.** Missed the most common leak format
  (`AWS_SECRET_ACCESS_KEY=<key>`), and flagged every 40-character hex
  string — git SHAs, SHA-1 digests — as a secret.
- Integration error messages pointed at `pip install bastion[...]`, which
  installs an unrelated package; now `bastionguard[...]`.
- `send_email` rule in the LangGraph / OpenAI Agents examples was a
  deny-list (`any_arg_contains(["all-staff", "external"])`) that let any
  other recipient through. Now an allow-list: internal domain allowed,
  everything else requires approval.

## [0.1.0] - 2026-10-03

First published release.

### Added

- **Core policy engine**: `PolicyEngine`, `Rule`, `Action` (allow / block /
  approve), glob tool-name matching, condition helpers (`arg_exceeds`,
  `arg_matches_regex`, `any_arg_contains`).
- **`guard()` / `guard_tools()`**: wrap any callable or LangChain-style
  tool with policy enforcement; raises `BlockedByPolicy` on block/deny.
- **Audit logging**: JSONL by default, swappable sink.
- **Human-in-the-loop approval**: pluggable `ApprovalHandler` — console,
  Slack (reaction-polling, no webhook server needed), and the hosted
  dashboard.
- **Declarative YAML policy config**: `load_policy_from_yaml()` /
  `policy_from_yaml_string()`, so rules don't have to be hand-written
  Python.
- **PII/secrets scanning**: regex-based (no ML model dependency) —
  emails, US SSNs, Luhn-validated credit cards, AWS credentials, common
  API key formats, private key blocks. Usable as a policy condition
  (`contains_pii`) or directly on arbitrary text (`enforce_text_policy`),
  e.g. an LLM response.
- **Framework integrations**:
  - **LangGraph** — `guarded_tool_node()`, a drop-in `ToolNode` replacement.
    A blocked/denied call surfaces as a normal error `ToolMessage`
    instead of crashing the graph run.
  - **OpenAI Agents SDK** — `guarded_tools()` wraps `agents.FunctionTool`
    objects. A blocked/denied call returns a descriptive string result.
  - **Claude Agent SDK** — `guarded_can_use_tool()`, a `can_use_tool`
    callback covering every tool call (built-in and custom MCP tools
    alike) — no per-tool wrapping needed.
- **Dashboard** (`dashboard/`, Next.js + Postgres): audit log viewer
  (filterable), approval queue (Approve/Deny), and a policy editor —
  wired all the way through to the SDK via `load_policy_from_dashboard()`,
  `dashboard_audit_sink()`, and `DashboardApprovalHandler`. Session login
  for the UI, separate API-key auth for the SDK.
- Production tooling from day one: `ruff`, `mypy --strict`, `pytest`,
  GitHub Actions CI.

[Unreleased]: https://github.com/rayaan2003/bastion/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/rayaan2003/bastion/releases/tag/v0.2.0
[0.1.0]: https://github.com/rayaan2003/bastion/releases/tag/v0.1.0
