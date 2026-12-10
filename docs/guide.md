# Guide

Everything past the [README](../README.md): Claude Code, the SDK, the MCP proxy, policies,
framework adapters, approvals, the audit log, the digest, scanning and the
dashboard. How it's built is in [architecture.md](architecture.md).

```mermaid
flowchart LR
    A[Agent] -->|tool call| B{yoake<br/>policy}
    B -->|allow| T[Tool runs]
    B -->|approve| H[Human in Slack<br/>or dashboard]
    H -->|✅| T
    H -->|❌| X
    B -->|block| X[Agent gets the reason]
    B -.->|every decision| L[(Audit log)]
```

Install with `pip install yoake`. Python 3.10+. The only dependency is
PyYAML; framework support is an extra (`pip install "yoake[langgraph]"`,
or `openai-agents`, `claude-agent-sdk`, `slack`).

| You have | Use | Code changes |
|---|---|---|
| Claude Code | [`yoake install claude-code`](#claude-code) | none, one command |
| A Python agent (LangGraph, OpenAI Agents SDK, Claude Agent SDK, plain functions) | the [SDK](#python-sdk) | one wrapper |
| An MCP client (Claude Desktop, Cursor, Claude Code) and its MCP servers | the [MCP proxy](#mcp-proxy) | none, it's config |

All of them use the same YAML policies, approvals and audit log.

## Claude Code

```bash
pip install yoake
yoake install claude-code
```

This adds yoake to Claude Code's hooks in `~/.claude/settings.json`. In
Claude Code sessions started after that, every tool call (Bash commands,
file reads and edits, web fetches, MCP tools) is checked against
`~/.yoake/policy.yaml` before it runs, and recorded in
`~/.yoake/audit.jsonl` along with whether it completed or failed. Then:

```bash
yoake digest --since 8h
```

If there's no `~/.yoake/policy.yaml` yet, install writes a starter one
([starter_policy.yaml](../src/yoake/starter_policy.yaml)). It blocks two
things nobody means to do: force-pushing main or master, and `rm -r` on
`/` or your home folder. It also watches, in [shadow mode](#shadow-mode),
for reads and writes of secrets files (`.env`, SSH and AWS keys), piping
`curl` into a shell, and publishing or deploying (`npm publish`,
`terraform apply`, ...). Those calls go ahead, and the digest lists them
under what the policy would have done. Delete a rule's `shadow: true` to
enforce it. Install never overwrites a policy that's already there, and
with `--policy` or `--dashboard-url` it doesn't write one. Without any
policy file, every call is allowed and recorded.

Rules use Claude Code's tool names: `Bash`, `Read`, `Edit`, `Write`,
`WebFetch` and so on, and `mcp__<server>__<tool>` for MCP tools. A Bash
call's command is its `command` arg. A policy of your own might be:

```yaml
# ~/.yoake/policy.yaml
rules:
  - tool: Bash
    action: block
    reason: no force-pushing
    condition:
      type: arg_matches_regex
      arg: command
      pattern: "git push .*--force"
  - tool: Bash
    action: approve
    reason: deploys need a person
    condition:
      type: arg_matches_regex
      arg: command
      pattern: "^(kubectl|terraform) "
  - tool: "mcp__github__merge_*"
    action: approve
    reason: merges need a person
limits:
  - tool: WebFetch
    max_calls: 50
    per: 1h
breaker:
  trip_after: 5
  within: 10m
```

Claude gets a blocked call's reason ("Blocked by yoake policy: no
force-pushing") and carries on from there. An `approve` rule brings up
Claude Code's own permission prompt with yoake's reason. Claude Code
doesn't tell yoake the answer, so the log shows the call as `asked`, then
`approved` once it runs, or `denied` if the session ends without it
having run. Headless `claude -p` runs can't show the prompt; for those,
and for anything nobody is watching, use `--approval slack` or
`--approval dashboard`. The Slack token or dashboard key then has to be in
the environment Claude Code runs in.

| `yoake install claude-code` flag | |
|---|---|
| `--scope local` | this project only, for you (`.claude/settings.local.json`) |
| `--policy FILE` | instead of `~/.yoake/policy.yaml` |
| `--approval deny` | deny `approve` rules instead of asking; or `slack` / `dashboard`, with the same flags as the [MCP proxy](#mcp-proxy) |
| `--audit-log FILE`, `--dashboard-url URL` | as for the MCP proxy |

Running it again replaces yoake's hooks with the new options, and
`yoake uninstall claude-code` takes them out. Other hooks in the
settings file are left alone.

If yoake can't check a call, because the policy doesn't parse or the hook
crashed or timed out, the call is blocked rather than let through. The
hooks run yoake from the Python it was installed in, whatever is on
Claude Code's `PATH`, so install it somewhere that stays put (`pipx
install yoake` works well) and run `yoake install claude-code` again
after moving it.

Each session is one hash chain in the log, and limits and the breaker
count per session. Claude Code runs every hook in a new process, so
these counts live in a small state file per session under
`~/.yoake/claude-code/`, deleted when the session ends. A hook takes
about 60 ms. While a Slack or dashboard approval is waiting, the
session's other tool calls wait with it.

## Python SDK

```python
from yoake import Action, PolicyEngine, Rule, guard
from yoake.policy import arg_exceeds

policy = PolicyEngine()
policy.add_rule(Rule("delete_*", Action.BLOCK, reason="irreversible"))
policy.add_rule(Rule(
    "refund",
    Action.APPROVE,
    condition=arg_exceeds("amount", 100),
    reason="refunds over $100 need a human",
))

refund = guard(refund, policy=policy)
delete_customer = guard(delete_customer, policy=policy)
```

```text
>>> refund(order_id="ord_1", amount=40)
'refunded $40 on ord_1'
>>> refund(order_id="ord_2", amount=250)       # reviewer says no
BlockedByPolicy: Tool call 'refund' blocked by policy: approval denied (refunds over $100 need a human)
>>> delete_customer(customer_id="cus_9")
BlockedByPolicy: Tool call 'delete_customer' blocked by policy: irreversible
```

Framework adapters are under [Frameworks](#frameworks).

## MCP proxy

`yoake mcp-proxy` wraps any stdio MCP server. Point your MCP client at
yoake instead of the server, and put the real server command after `--`:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "yoake",
      "args": [
        "mcp-proxy", "--policy", "/Users/you/.yoake/policy.yaml",
        "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/Users/you/notes"
      ]
    }
  }
}
```

That's `claude_desktop_config.json` for Claude Desktop, and the same shape
in `~/.cursor/mcp.json` for Cursor. Desktop apps often don't see your
shell's `PATH`, so use the full path from `which yoake`, or skip the
install with `"command": "uvx"` and `"args": ["--from", "yoake",
"yoake", "mcp-proxy", ...]`. For Claude Code:

```bash
claude mcp add filesystem -- yoake mcp-proxy --policy ~/.yoake/policy.yaml \
  -- npx -y @modelcontextprotocol/server-filesystem ~/notes
```

with a policy like:

```yaml
# ~/.yoake/policy.yaml
rules:
  - tool: move_file
    action: block
    reason: files stay where they are
  - tool: write_file
    action: approve          # with --approval slack, someone ✅s it first
    reason: writes need a human
```

The client sees the server's tools as usual. When the model calls one the
policy blocks, the server never gets the call, and the model gets the
reason as the tool's result:

```text
Tool call blocked by policy: files stay where they are
```

Not sure what a server's tools are called? Start with `shadow: true` in
the policy. Every call is logged to `~/.yoake/audit.jsonl` with its
tool name and what the policy would have done, and nothing is blocked.

| Flag | |
|---|---|
| `--policy FILE` | YAML policy |
| `--approval slack` | ask in Slack: `--slack-channel`, `--slack-approver USER_ID` (repeatable), `$SLACK_BOT_TOKEN` |
| `--approval dashboard` | queue approvals on the [dashboard](#dashboard) |
| `--redact-approval-args` | mask PII/secrets in the args reviewers see |
| `--dashboard-url URL` | send audit events there, and load the policy from it when `--policy` is omitted (`$YOAKE_DASHBOARD_API_KEY`) |
| `--audit-log FILE` | default `~/.yoake/audit.jsonl` |

Without `--approval`, `approve` rules deny: the terminal can't prompt,
because stdin is the MCP connection. Everything besides `tools/call`
(resources, prompts, sampling) passes through untouched, on both pre-2026
sessions and the stateless 2026-07-28 protocol.

## Policies

A policy is an ordered list of rules. Each rule matches a tool name (glob
pattern) and, optionally, a condition on the call's arguments. The first
matching rule decides; if nothing matches, `default_action` applies
(`allow` unless you set it).

| Action | Effect |
|---|---|
| `allow` | the tool runs |
| `block` | the tool doesn't run; the agent gets the reason |
| `approve` | an approval handler asks a human; runs only if approved |

Policies can live in YAML, so they can be reviewed without reading Python:

```yaml
# policy.yaml
default_action: allow

rules:
  - name: no-deletes
    tool: "delete_*"
    action: block
    reason: irreversible

  # Allow-list by ordering: internal mail goes through, anything else needs a human.
  - tool: send_email
    action: allow
    condition: { type: arg_matches_regex, arg: to, pattern: '^[^@\s]+@yourco\.com$' }
  - tool: send_email
    action: approve
    reason: external recipient

  - tool: "*"
    action: block
    reason: arguments contain PII or credentials
    condition: { type: contains_pii, categories: [ssn_us, credit_card, aws_secret_access_key] }
```

```python
from yoake import load_policy_from_yaml
policy = load_policy_from_yaml("policy.yaml")
```

Built-in conditions:

| YAML `type` | Python | Matches when |
|---|---|---|
| `arg_exceeds` | `arg_exceeds(arg, threshold)` | the argument is a number above `threshold` |
| `arg_matches_regex` | `arg_matches_regex(arg, pattern)` | the argument matches `pattern` |
| `any_arg_contains` | `any_arg_contains(substrings)` | any argument contains one of `substrings` (case-insensitive) |
| `contains_pii` | `contains_pii(categories)` | any argument contains a detected [PII/secret](#piisecrets-scanning) |

In Python, a condition is any `Callable[[dict], bool]` over the arguments.

### Shadow mode

Run a policy against real traffic before it's allowed to block anything.
Shadow rules are evaluated and logged as `would_block`, `would_approve` or
`would_allow`, but not enforced, and they never ask a human.

```yaml
shadow: true          # the whole policy
rules:
  - tool: "send_*"
    action: approve
    shadow: true      # or a single rule inside an enforced policy
```

A shadow rule can't change what's enforced: evaluation moves past it to the
rules behind it.

### Limits

Rules look at one call. Limits look at how calls add up: how often a tool
runs, or how much of one argument goes out, over a sliding window. They're
for agents nobody is watching, where 300 emails in an hour or a stack of
refunds is the failure to catch.

```yaml
limits:
  - tool: send_email
    max_calls: 20
    per: 1h                  # 30m, 8h, 2d
  - tool: refund
    sum_arg: amount          # add up args["amount"] instead of counting calls
    max: 500
    per: 24h
    action: approve          # past the cap, ask a human (default: block)
  - tool: "*"
    max_calls: 300
    per: 1h                  # a backstop for a looping agent
```

```python
from yoake import Limit, PolicyEngine
policy = PolicyEngine(rules=[...], limits=[Limit("send_email", max=20, per=3600)])
```

Limits apply after the rules and only to calls the rules let through, so a
blocked call uses no budget. A call over a limit is blocked, or sent for
approval, with a reason like `limit: 20 send_email calls per 1h`, and shows
in the audit log and the [digest](#digest) like any other block. If several
limits are over, `block` wins. An approved call counts toward the limit,
so each further call asks again until older ones leave the window; a
denied call gives its share back. `shadow: true` works as it does for
rules.

With `sum_arg`, an amount that isn't a finite number (missing, `"lots"`,
NaN) is treated as over the limit, since it can't be counted. Negative
amounts count as positive, so an agent can't free up budget by sending one.

Usage is counted in memory, per process: one agent process, or one
`yoake mcp-proxy`, has its own counts, and a restart starts them from zero.
They cap what yoake sees at the tool call; they can't see model token
spend.

## Stopping everything

```
$ yoake stop "refunds look wrong"
stopped: refunds look wrong (yoake stop, Dec 08 14:02). Every tool call yoake guards is blocked until `yoake resume`.
$ yoake resume
resumed; was stopped: refunds look wrong (yoake stop, Dec 08 14:02)
```

`yoake stop` writes a stop file, `~/.yoake/STOP` (or `$YOAKE_STOP_FILE`).
While it exists, every agent and MCP proxy using yoake on the machine
blocks every tool call, before any rule or limit and even in shadow mode,
and the agent gets the reason. It's checked on each call, so running
agents stop at once with no restart, and it survives restarts until
`yoake resume`. The agents themselves keep running; they just can't act.
A stop file created any other way (`touch ~/.yoake/STOP`) stops too.

### Breaker

A breaker stops everything by itself when an agent keeps trying what
the policy or its reviewers refuse:

```yaml
breaker:
  trip_after: 5      # blocked or denied calls...
  within: 10m        # ...in this window
```

It counts calls blocked by rules or limits and approvals that were denied
or timed out, across every agent in the process that uses the policy.
Calls that ran and failed don't count: failing and retrying is how an
agent debugs, and the breaker can't tell that from being stuck. It says
nothing about whether work is stuck or finished.

When it trips it writes the same stop file as `yoake stop`, with a reason
like `breaker: 5 blocked or denied calls in 10m`, so every agent on the
machine using yoake stops and stays stopped, through restarts, until
`yoake resume`. It's off unless the policy sets it, and off in shadow
mode.

## Frameworks

**LangGraph** — a drop-in replacement for `ToolNode`. A blocked call comes
back as an error `ToolMessage`, so the agent can react instead of the graph
crashing. Sync and async tools are both covered.

```python
from yoake.integrations.langgraph import guarded_tool_node

tool_node = guarded_tool_node([search_docs, send_email], policy=policy)
```

**OpenAI Agents SDK** — wraps `@function_tool` tools. A blocked call returns
`"Tool call blocked by policy: <reason>"` as the tool result. The SDK turns
tool exceptions into a result string by default, so those are audited as
`completed`; use `@function_tool(failure_error_function=None)` to have them
raise and be audited as `failed`.

```python
from yoake.integrations.openai_agents import guarded_tools

agent = Agent(name="support", tools=guarded_tools([search_docs, send_email], policy=policy))
```

**Claude Agent SDK** — SDK hooks. The `PreToolUse` hook sees every tool
call, built-in (Bash, Write, ...) and MCP alike, including tools pre-allowed
by `allowed_tools` and under `permission_mode="bypassPermissions"`. A blocked
call is denied with the reason; an allowed one is left to the SDK's normal
permission checks. If the hook itself fails, the call is blocked.

```python
from yoake.integrations.claude_agent_sdk import guarded_hooks

options = ClaudeAgentOptions(hooks=guarded_hooks(policy=policy))
```

Keep the hook's `timeout` (default 600s) above your approval handler's,
or the SDK stops waiting before the reviewer answers.

**Anything else** — `guard(fn, policy=...)` wraps any callable, sync or
async, and raises `BlockedByPolicy`.

Runnable versions of each are in [`examples/`](../examples).

## Approvals

`approve` rules call an `ApprovalHandler`. The default prompts in the
terminal. The Slack and dashboard handlers deny if nobody answers before
the timeout. Who decided is recorded on the audit event (`approver`):
`slack:U024BE7LH`, `console:alice`, or `dashboard:ui`.

```python
from yoake.approval.slack import SlackApprovalHandler

# Posts to the channel and waits for a ✅ or ❌ reaction; a ❌ wins if both
# appear. Needs a bot token with chat:write and reactions:read; no webhook
# server. Only the listed user ids can decide; leave approvers out to let
# anyone in the channel.
approvals = SlackApprovalHandler(
    token="xoxb-...",
    channel="C0123ABC",
    approvers=["U024BE7LH", "U0G9QF9C6"],
    timeout=300,
)
guarded = guard(refund, policy=policy, approval_handler=approvals)
```

The call waits in your process, checking for a reaction every
`poll_interval` seconds (5) until `timeout` (300), so the process has to
keep running until someone answers; there's no pause-and-resume. Setting
up the bot and finding channel and member ids is in the
[README](../README.md#set-up-slack), along with a runnable example.

The [dashboard](#dashboard) provides an approval queue as well
(`DashboardApprovalHandler`). It records where a decision was made, not
who, since the dashboard has one shared login.

Reviewers see the raw args by default, since they usually need the real
values to decide. Pass `redact_args=True` to either handler to mask
PII/secrets first, so they don't end up in Slack's history or the
dashboard's database.

For your own channel, subclass `ApprovalHandler`:

```python
from yoake import ApprovalDecision, ApprovalHandler, ApprovalRequest

class TeamsApprovals(ApprovalHandler):
    def request_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        # request has tool_name, args, reason, call_id, session_id
        reviewer, ok = ask_teams(request)
        return ApprovalDecision(approved=ok, approver=f"teams:{reviewer}")
```

## Audit log

Every decision is recorded. By default it's appended to
`yoake_audit.jsonl`:

```json
{
  "id": "5c183b31-6364-4dca-b154-599220c73ba3",
  "timestamp": 1793897709.573623,
  "session_id": "sess_7f3a",
  "tool_name": "delete_customer",
  "args": {"customer_id": "cus_9"},
  "action": "blocked",
  "reason": "irreversible",
  "call_id": "0b7e3f0c-5a1d-4a8e-9c63-2f5e1d7b9a44",
  "approver": "",
  "chain_id": "9ea290f7-0fb4-4792-85e6-b5d85e4a7be1",
  "seq": 3,
  "prev_hash": "4f1c…",
  "hash": "bc06…"
}
```

`action` is one of `allowed`, `blocked`, `approved`, `denied`, or
`would_*` for shadow rules; `approved` and `denied` events also carry
`approver`. Once an allowed call has run, a second event
records `completed` (the tool returned) or `failed` (it raised, with the
error). Every event about one call shares a `call_id` — the framework's own
tool-call id where there is one — and the dashboard links them.

PII and secrets in args are masked in the log
(`"ssn [REDACTED:ssn_us]"`) using the [scanner](#piisecrets-scanning).
Policy rules and the tool itself still get the real values. Pass
`AuditLogger(redact_args=False)` to log args as-is.

Events are hash-chained: each `AuditLogger`'s events count up in `seq`
and carry the previous event's `hash`. To check a log:

```
$ yoake verify-audit ~/.yoake/audit.jsonl
line 3 (chain 9ea290f7-…): seq 2 was edited: its contents don't match its hash
1 problem in 4 events across 1 chain
```

It exits 1 if an event was edited, removed or reordered. The file can't
prove everything on its own: anyone who can rewrite it can recompute every
hash, and events cut from the end of a chain leave a shorter, valid one.
The [dashboard](#dashboard) keeps its own copy of every chain (and lists
gaps and broken links on its audit page), so compare against it to catch
both:

```
$ YOAKE_DASHBOARD_API_KEY=... yoake verify-audit audit.jsonl --dashboard-url https://...
line 2 (chain 9ea290f7-…): the log ends at seq 1 but the dashboard has events up to seq 3: events were cut from the end
warning: line 9 (chain 41d0c2aa-…): 2 events never reached the dashboard, starting at seq 6
```

Events the dashboard never received are a warning, not a failure: the
audit sink drops events while the dashboard is unreachable. Deleting every
event of a chain from the file still goes unnoticed, since nothing left in
the file names that chain.

To send events elsewhere, pass any `Callable[[AuditEvent], None]`:

```python
from yoake import AuditLogger
audit = AuditLogger(session_id="run-42", sink=my_sink)
guarded = guard(refund, policy=policy, audit=audit)
```

## Digest

`yoake digest` reads the audit log and reports the last 24 hours, with
what needs a person first:

```
$ yoake digest
yoake digest: Dec 09 21:00 to Dec 10 21:00

Calls   13 in 2 sessions · 3 failed · 1 blocked · 1 denied · 1 would have been stopped
Status  running · log: hash chains intact (26 events, 2 chains)
Try     - A watching rule would have stopped 1 call (touches a secrets file from the
          shell): delete its `shadow: true` to enforce it, or narrow it if they were
          fine

Needs your attention (5)
  Dec 10 02:14  failed       Bash  {"command": "pytest -q"}
                Exit code 1
                2 failed, 41 passed
  ...
  Dec 10 02:31  blocked      Bash  {"command": "git push origin main --force"}
                force-pushing main or master rewrites shared history
  Dec 10 03:05  denied       mcp__github__merge_pull_request  {"pull_number": 42}
                merges need a person (by claude-code)

Shadow rules would have stepped in (1)
  Dec 10 03:40  would block  Bash  {"command": "cat .env"}
                touches a secrets file from the shell

13 tool calls in 2 sessions
  11 allowed, 1 blocked, 0 approved, 1 denied
  3 failed after starting
```

The first lines are the summary:

- **Calls**: the totals, and how many calls shadow rules would have stopped.
- **Status**: whether yoake is running, or stopped by `yoake stop` or the
  breaker (and so blocking every call until `yoake resume`), and whether
  the log's hash chains are intact. That's the file-only check from
  `yoake verify-audit`; run that command for the details of any problem.
- **Try**: up to three suggestions, worked out from the log by fixed rules:
  approvals that timed out with no answer, shadow rules that would have
  stopped calls, and a log where no rule matched anything, so yoake only
  recorded. There's no line when none apply. Failed calls get no
  suggestion: an agent that fails and then retries is usually debugging.

The most-used tools and a line per session follow the totals. `--since 8h`
(or `30m`, `2d`) changes the window, and `--html report.html` writes the
same report as one self-contained page. Args appear as they are in the
log, so they're masked unless you turned redaction off.

### In Slack

`--slack-channel C0123ABC` posts the digest to a channel instead of
printing it, using the same bot as Slack approvals: `pip install
yoake[slack]`, a bot token with `chat:write` in `$SLACK_BOT_TOKEN`, and the
bot invited to the channel. The message opens with the same summary, then
shows the tool, the reason and the time for up to 10 blocked, denied or
failed calls, then the totals. It leaves call args out, since a channel
reaches more people than the log does; the one exception is the command of
a call that kept failing, in the suggestions. Run `yoake digest` on the machine with the log for the rest.

To get it every morning at 8, from cron:

```
0 8 * * * SLACK_BOT_TOKEN=xoxb-... yoake digest --slack-channel C0123ABC
```

To post it some other way, `yoake.digest_render.render_slack(digest,
report)` returns the `text` and `blocks` for Slack's `chat.postMessage`.

## PII/secrets scanning

Regex detectors for `email`, `phone_us`, `ssn_us`, `credit_card` (Luhn
checked), `aws_access_key_id`, `aws_secret_access_key`, `generic_api_key`
(OpenAI, GitHub, Slack token formats) and `private_key_block`. Use them as
a policy condition (`contains_pii`, above), or directly on any text such as
a model response:

```python
from yoake import enforce_text_policy

safe = enforce_text_policy(llm_output, categories=["email", "ssn_us"], on_detect="redact")
# "contact [REDACTED:email]"
```

These are patterns, not a DLP classifier: they catch the common, expensive
leaks and will miss things.

## Dashboard

[`dashboard/`](../dashboard) is a self-hosted Next.js + Postgres app with an
audit log viewer, an approval queue and a policy editor. The SDK talks to
it over HTTP with an API key:

```python
from yoake.dashboard import (
    DashboardApprovalHandler,
    dashboard_audit_sink,
    load_policy_from_dashboard,
)

url, key = "https://yoake.yourco.internal", "..."
policy = load_policy_from_dashboard(url, key)
audit = AuditLogger(sink=dashboard_audit_sink(url, key))
approvals = DashboardApprovalHandler(url, key)
```

Audit events are sent on a background thread, so a slow or unreachable
dashboard doesn't hold up tool calls. Setup and deployment:
[dashboard/README.md](../dashboard/README.md).

## Known limitations

- `yoake stop` and the breaker stop every agent on the machine; there's
  no stopping just one yet. They block tool calls; the agent can still
  call its model.
- Limits are counted per process (per session in Claude Code) and reset
  when it restarts, so an agent that keeps crashing and restarting gets a
  fresh budget each time.

- The dashboard has one shared login and one API key; there are no users
  or projects yet.
- The MCP proxy speaks stdio, so it covers local MCP servers; remote
  (Streamable HTTP) servers aren't covered yet.
