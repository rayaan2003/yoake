# Architecture

How yoake is put together and why. For what's planned, see
[roadmap.md](roadmap.md); for what has shipped, [CHANGELOG.md](../CHANGELOG.md).

## Request path

Everything that decides whether a tool call runs happens in the agent's own
process, in the MCP proxy's when there's no agent code to wrap, or in a
hook process Claude Code starts for each call. The dashboard is optional
and only ever sees the result.

```
agent framework     MCP client sends     Claude Code runs a hook
calls a tool        tools/call           (yoake hook claude-code)
        │                 │                       │
        ▼                 ▼                       ▼
integrations/      mcp_proxy.py          integrations/claude_code.py
<framework>.py                           loads the session's state file
        │
        ▼
guard.evaluate_and_record()         the one enforcement core
        ├─ stop.current_stop()      stop file present → block, nothing else checked
        ├─ PolicyEngine.evaluate()  → Decision (+ shadow decision)
        ├─ limits.reserve()         unless blocked: over a limit → block/approve
        ├─ ApprovalHandler          only if the decision is APPROVE
        └─ AuditLogger.record()     every decision, including would_*
                                    → Breaker.observe(): too much trouble → stop file
        │
        ▼
tool runs, or the framework gets a "blocked" result
        │
        ▼
guard.record_outcome()              completed / failed, same call_id
        ┆
        ┆  (async, best-effort)
        ▼
dashboard/  Next.js + Postgres: audit log, approval queue, policy editor
```

## Modules

| Module | Owns |
|---|---|
| `policy.py` | `Rule`, `PolicyEngine`, `Decision`, condition helpers |
| `limits.py` | `Limit`: call counts or summed args over a sliding window |
| `stop.py` | the stop file behind `yoake stop` / `resume` |
| `breaker.py` | `Breaker`: writes the stop file after too many blocked or denied calls |
| `config.py` | YAML → `PolicyEngine`, condition-type registry |
| `guard.py` | `evaluate_and_record()`, `guard()` / `guard_tools()` for plain callables and LangChain tools |
| `audit.py` | `AuditEvent`, `AuditLogger`, JSONL sink |
| `audit_chain.py` | hash chaining of audit events; verifying a log |
| `digest.py` | summarising an audit log over a period: counts, what needs attention, per session |
| `digest_render.py` | a digest as terminal text, a self-contained HTML page or a Slack message |
| `approval/` | `ApprovalHandler` interface, console handler, `slack.py` |
| `scanning.py` | regex PII/secrets detectors, `contains_pii` condition |
| `dashboard.py` | HTTP client for `dashboard/`: audit sink, approval handler, policy fetch |
| `integrations/` | agent-framework adapters; `claude_code.py` handles Claude Code's hook events and `claude_code_settings.py` installs the hooks |
| `file_lock.py` | an exclusive lock on a file across processes, for Claude Code's per-session state |
| `mcp_proxy.py` | stdio MCP proxy that checks `tools/call` and relays everything else |
| `cli.py` | the `yoake` command (`install`, `hook`, `mcp-proxy`, `verify-audit`, `digest`, `stop`, `resume`) |

### Where new things go

- **A framework** → `integrations/<framework>.py`. Import the framework
  lazily inside the function so it stays an optional extra, and call
  `evaluate_and_record()` rather than re-implementing decisions. See
  [AGENTS.md](../AGENTS.md) for the full checklist.
- **An approval channel** (Teams, email, PagerDuty) → `approval/<channel>.py`,
  subclassing `ApprovalHandler`.
- **An audit destination** → any `Callable[[AuditEvent], None]` passed as
  `AuditLogger(sink=...)`. If it does network I/O, ship off the calling
  thread the way `DashboardAuditSink` does.
- **A condition type** → a helper returning `Callable[[dict], bool]`, plus an
  entry in `config._CONDITION_BUILDERS` so YAML can use it.

## Design decisions

**The kill switch is a file.** `yoake stop` has to reach agents it knows
nothing about: SDK agents in other processes, MCP proxies started by an
editor. A file every process checks on each tool call needs no
registration, no server and no restart, survives the agents restarting,
and can be made by hand. Checking it costs one failed `open` per call.
It's checked before the rules and in shadow mode, since a person asked for
it, and a stop file that exists but can't be read still stops. The breaker
trips by writing the same file rather than holding state of its own, so a
tripped breaker stops every agent, persists, and is cleared the same way.
It watches audit events (`AuditLogger.watch`), where every blocked and
denied decision is recorded, whichever integration made it.

**Limits count what yoake can see.** yoake sits at the tool call, not the
model call, and the MCP proxy never sees a model at all, so a limit caps
calls or an argument's total (money moved, emails sent), not token spend.
Counting token cost would take a hook per framework and still couldn't
cover the proxy. Limits are checked after the rules and only for calls the
rules let through, so they can tighten a decision but never loosen one. A
call takes its share of every limit it matches in one locked step, so
parallel calls can't all fit under a cap with room for one, and gives it
back if an approval is denied. Counts live in memory, per process: shared
counts would need the dashboard or a shared file in the request path,
which "evaluation is local" rules out. Rebuilding them from the audit log
at startup would close the restart gap, but only for a local log.

**Evaluation is local.** Policy runs in-process with no network hop, so a
decision costs microseconds and keeps working when the dashboard is down.
The dashboard can *supply* policy (`load_policy_from_dashboard`) but is
never asked per call.

**First match wins; no match → `default_action` (allow by default).**
Ordering is the whole precedence model, so allow-lists are written as an
ALLOW rule followed by a catch-all APPROVE/BLOCK for the same tool. Default
allow keeps adoption friction low; set `default_action: block` for a
deny-by-default posture.

**Shadow rules are skipped over, not stopped at.** Adding a shadow rule
must never change enforced behaviour, so evaluation continues past a shadow
match to the real rule behind it, and a shadow rule whose condition raises
is logged and ignored. The would-be outcome is audited as a separate
`would_<action>` event, which keeps the dashboard schema unchanged.

**Approvals fail closed, audit shipping fails open.** An approval nobody
answers within its timeout is a deny. A dashboard that can't receive audit
events logs a warning and drops them — making audit delivery a hard
dependency of every tool call turned an observability outage into an agent
outage. Revisit (local spool + retry) if guaranteed delivery is needed.

**One call, several events, one `call_id`.** A decision is recorded before
the tool runs and its outcome after, as separate events, rather than one
event updated in place — sinks are append-only (JSONL, HTTP). The framework's
own id is used where it has one (OpenAI `tool_call_id`, Claude `tool_use_id`)
so yoake's log can be joined against the framework's traces. Outcomes are
`completed`/`failed`, not success/error: yoake can only see whether the
tool returned or raised, and the OpenAI Agents SDK converts exceptions into
results by default.

**Audit logs redact args; enforcement doesn't.** `AuditLogger` masks
detected PII/secrets in the logged copy of args by default (strings, nested
containers, and numbers such as a card passed as an int). Policy conditions
and the tool always get the raw args — redacting before evaluation would
blind `contains_pii` rules. Approval requests are not redacted by default,
since a reviewer usually needs the real values to decide; the Slack and
dashboard handlers take `redact_args=True` for teams that would rather not
copy them into another system. It's a per-channel option rather than part
of `ApprovalRequest` because the console handler sends nothing anywhere.

**The audit log is hash-chained per `AuditLogger`, not per session.**
Each event carries `chain_id`, `seq`, `prev_hash` and a SHA-256 `hash` over
its other fields, as canonical JSON (sorted keys, after a JSON round trip
so it can be recomputed from the file). The chain covers the redacted args,
since those are what's stored. Chains are keyed on their own id because
callers choose session ids and several processes append to one file
(`~/.yoake/audit.jsonl` behind several MCP proxies); a chain per session
would need cross-process locking. Claude Code's hooks are the exception:
they do lock, and carry one chain through a session's hook processes by
passing its `ChainTip` on. `record()` holds a lock through the sink
call so the file is in `seq` order. A plain hash, not an HMAC: no key to
manage, and it catches edits and gaps by anyone who doesn't recompute the
chain. What a file can't show (a rewrite with recomputed hashes, or a
truncated tail) needs a copy of each chain's latest hash held elsewhere,
which is the dashboard's job.

**The dashboard checks that chains link; it doesn't recompute hashes.** It
stores each event's chain fields, with `(chain_id, seq)` unique, so a second
event can't take a seq already stored (409). The `/audit` page compares each
event with the one before it in its chain (a SQL window over `seq`) and
lists gaps and broken links. Recomputing the SDK's SHA-256 in TypeScript
would mean reproducing Python's exact JSON, and JSONB plus JS numbers lose
it (`1.0` comes back as `1`), so content is checked by comparing the two
copies' hashes instead: `yoake verify-audit --dashboard-url` fetches each
chain's `seq -> hash` (`GET /api/chains/<id>`, paged) and fails on a hash
that differs or on dashboard events past the file's end. The comparison is
done by the SDK, not the dashboard, so the side doing the checking is the
one the person running it controls.
Gaps are accepted, not rejected: the audit sink drops events while the
dashboard is unreachable, and refusing later events would lose more.

**The digest reads the log, not the agent.** `yoake digest` is computed
only from audit events, which are written at the tool-call boundary. It
never asks a model to describe the run, so it can't inherit an agent's
mistakes about what it did, and the same log gives the same digest. The
cost is that it only covers calls routed through yoake. Summarising
(`digest.py`, a pure function of events and a time window) is separate
from rendering (`digest_render.py`) so other outputs can reuse the summary.
The Slack version leaves out call args, which the text and HTML show: a
channel reaches more people than the log does, and the tool, reason and
time are enough to decide whether to look closer. yoake doesn't schedule
the digest itself; cron or a CI schedule already does that better than a
long-running yoake process would.

**The digest's suggestions are fixed rules over the log, not a model.**
Each one points at something the log shows (a call failing three times
in a session, unanswered approvals, shadow-rule hits, no rule ever
matching), so it can be checked against the incidents listed below it, and
running the digest costs nothing. The summary shows no cost figure: yoake
sees tool calls, not model usage, and the only source for that is Claude
Code's transcript files, whose format isn't documented.

**How a block surfaces depends on the framework**, chosen so the model sees
*why* and can react instead of the run crashing:

| Framework | Block/deny becomes |
|---|---|
| plain `guard()` | `BlockedByPolicy` raised |
| LangGraph | `BlockedByPolicy`, caught by `ToolNode(handle_tool_errors=BlockedByPolicy)` → error `ToolMessage` |
| OpenAI Agents SDK | the string `"Tool call blocked by policy: <reason>"` — raising would be swallowed into a generic error message by the SDK, losing the reason |
| Claude Agent SDK | a `PreToolUse` hook returning `permissionDecision: "deny"` with the reason; `PostToolUse`/`PostToolUseFailure` hooks record the outcome |

**Claude Agent SDK enforces through a `PreToolUse` hook, not `can_use_tool`.**
The SDK only consults `can_use_tool` when its own permission rules would
prompt, so tools pre-allowed by `allowed_tools`/settings, and everything
under `bypassPermissions`, never reached yoake. The hook runs for every
call. An allowed call returns no decision rather than `"allow"`, since a
hook allow also skips the SDK's permission checks; the matcher uses
`on_failure="block"` so a hook error blocks the call; policy and approval
run through `evaluate_and_record_async()` (below). Outcome hooks don't set `on_failure`, so an audit error there can't block
anything. `guarded_can_use_tool()` remains for compatibility.

**LangChain tools are guarded on both `.func` and `.coroutine`.** `ainvoke`
calls `.coroutine` directly when it's set, so wrapping only `.func` would
let every async invocation skip policy.

**Approval handlers take a request object and return a decision object.**
`request_approval(ApprovalRequest) -> ApprovalDecision` rather than loose
arguments and a bool, so new fields (the request's `call_id`/`session_id`,
the decision's `approver`) don't break every handler again. The request
carries raw args, since a reviewer needs them. An empty `approver` means
nobody decided (a timeout). The dashboard records where a decision was
made (`ui`/`api`) rather than a person, because it has one shared login;
named reviewers need the multi-user dashboard. Slack takes the first user
to react, and a deny reaction wins over an approve. With `approvers` set,
reactions from anyone else are ignored, denies included: an outsider's ❌
could otherwise veto every call, and an unlisted reaction carries no
authority either way.

**`ApprovalHandler` is synchronous; async callers wait for it on a
thread.** One interface for console, Slack and dashboard, rather than a
sync and an async variant of each. Every async path (OpenAI Agents, both
Claude Agent SDK entry points, async tools under `guard()`) goes through
`evaluate_and_record_async()`, which evaluates policy on the event loop and
moves only the approval wait to a thread, so allowed calls never touch a
thread. That thread comes from yoake's own pool (32 threads), not the
loop's default executor: the default pool is small and shared, the OpenAI
Agents SDK runs sync tools on it, and a pending approval can hold a thread
for minutes. More than 32 simultaneous pending approvals queue behind each
other, not behind tool calls.

**The MCP proxy relays JSON-RPC lines, not MCP SDK objects.** It only
needs to recognise `tools/call`; everything else (resources, prompts,
sampling, protocol versions it has never seen) passes through. That keeps
it dependency-free and unaffected by SDK churn: mcp 2.x renamed `FastMCP`
and made the protocol stateless (`server/discover`, a version in every
request's `_meta`) without the proxy needing to change. Its rules:

- Messages from the client are **re-encoded** before forwarding, so the
  server parses exactly what was checked even if its JSON parser treats
  duplicate keys or escapes differently from Python's.
- Anything it can't read is **dropped**, not forwarded: unparseable lines,
  a `tools/call` without an id, a batch containing a `tools/call` (batches
  were removed from MCP in 2025-06-18).
- A blocked call is answered by the proxy with an `isError` result, the
  way MCP reports tool errors, so the model reads the reason. On
  2026-07-28+ requests it includes `resultType: "complete"`, which those
  clients require.
- Each `tools/call` is decided in its own task, so a pending approval
  doesn't hold up other messages. A call cancelled
  (`notifications/cancelled`) while a human is deciding is never forwarded.
- An `input_required` or task result isn't an outcome yet. The client's
  retry is a new `tools/call` and is checked again, which with an
  `approve` rule means asking again.
- The terminal can't approve: stdin is the MCP connection. Approvals go to
  Slack or the dashboard, or are denied.

**Claude Code goes through hooks, with state in a file per session.**
The MCP proxy only sees MCP tools, and the damage in a coding agent is
mostly done through Bash and file edits. Claude Code's PreToolUse hook sees
every tool. Its rules:

- Claude Code starts a **new process for every hook call**, but the hash
  chain's position, limit usage and the breaker's count are otherwise
  kept in memory. They're kept in a state file per session instead, and
  each hook holds a lock on it while it works, because Claude Code runs
  the hooks of parallel tool calls at once. Holding it through a Slack or
  dashboard approval holds up the session's other calls; the alternative,
  letting go and settling the call in a second locked step, would mean
  reloading the chain and limits under a decision already half-recorded.
- Counts are saved as **wall-clock times**, since the monotonic clock
  restarts at boot.
- **Per session, not per machine**: the same scope a process has in the
  other integrations, and one session going wrong doesn't trip the
  breaker for every other one.
- **Fails closed**: the PreToolUse hook is installed with
  `onFailure: "block"`, since Claude Code otherwise lets a call through
  when its hook crashes or times out, and yoake answers "deny" for any
  error it catches itself. It runs from the absolute path of the Python
  yoake is installed in, so it doesn't depend on Claude Code's `PATH`.
- An allowed call gets **no opinion** rather than "allow", which would
  skip Claude Code's own permission prompt.
- `approve` rules default to Claude Code's **own prompt**, the natural
  place to answer when someone is at the terminal. The hook never learns
  the answer, so the call is logged `asked`, and its outcome settles it:
  `approved` when PostToolUse arrives, `denied` at SessionEnd if it never
  did. The limit usage an asked call took isn't given back if it's denied.

**The starter policy enforces only what nobody means to do.** A
first-session block of something legitimate (reading `.env.example`,
a planned deploy) gets yoake uninstalled, so only force-pushing
main/master and `rm -r` on `/` or home are enforced; the rest start in
shadow mode, where they still show up in the digest. The breaker is left
commented out, since it stops every agent on the machine.

**The breaker counts refusals, not failures.** It trips on blocked calls
and denied or timed-out approvals: an agent repeatedly trying what the
policy or its reviewers refuse. A tool that ran and failed doesn't count;
agents fail and retry while debugging, and nothing at the tool-call
boundary tells that apart from being stuck. The digest makes no
suggestion about repeated failures for the same reason.

**Scanning is regex, not ML.** No model download or spaCy dependency, fast
enough to run on every call. It catches the common, costly leaks and has a
known false-negative rate; it isn't a DLP classifier.

**Slack approval polls reactions** rather than using Block Kit buttons,
which need a public webhook server to receive clicks. Polling needs only a
bot token, so it works from a plain script.

**Policy YAML is validated in Python only.** The dashboard's policy editor
checks YAML syntax; rule semantics (unknown condition types, missing
fields) are checked by `yoake.config` when the SDK loads it, so the schema
lives in one place.

## Dashboard

A separate Next.js (App Router) app with Postgres via `DATABASE_URL`. Two
auth mechanisms, deliberately separate: a signed session cookie for humans
using the UI, and a Bearer API key for the SDK, which has no browser
session. `lib/session.ts` is edge-safe (used by `proxy.ts`), while
`lib/credentials.ts` uses `node:crypto` and must stay out of edge code.
Policy versions are append-only, so every saved policy is kept.

It started on PGlite (embedded WASM Postgres) and moved to real Postgres
once it was deployed somewhere with concurrent access. Setup and deployment
gotchas: [dashboard/README.md](../dashboard/README.md).
