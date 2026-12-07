<p align="center">
  <a href="https://rayaan2003.github.io/yoake/">
    <img src="https://rayaan2003.github.io/yoake/banner.jpg" alt="yoake: Your agent says it's done. Here's what it actually did." width="100%">
  </a>
</p>

# yoake 夜明け

[![PyPI](https://img.shields.io/pypi/v/yoake.svg)](https://pypi.org/project/yoake/)
[![CI](https://github.com/rayaan2003/yoake/actions/workflows/ci.yml/badge.svg)](https://github.com/rayaan2003/yoake/actions/workflows/ci.yml)
[![Python](https://img.shields.io/pypi/pyversions/yoake.svg)](https://pypi.org/project/yoake/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

**Your agent says it's done. yoake shows what it actually did.**

yoake (夜明け, "daybreak") records every tool call your AI agent makes,
from outside the agent. Leave an agent running overnight, then read what
ran, what failed and what got stopped:

```
$ yoake digest

Log integrity: hash chains intact (13 events, 2 chains)

Needs your attention (3)
  Dec 07 02:14  failed       run_shell  {"cmd": "pytest -q"}
                exit code 1
  Dec 07 02:31  blocked      drop_table  {"table": "users", "env": "prod"}
                never drop tables in prod
  Dec 07 03:05  denied       send_email  {"to": "[REDACTED:email]"}
                bulk email needs a human (nobody answered)

11 tool calls in 2 sessions
  8 allowed, 1 blocked, 1 approved, 1 denied (1 with no answer)
```

```bash
pip install yoake
```

[Website](https://rayaan2003.github.io/yoake/) ·
[How it's built](docs/architecture.md) ·
[What's next](docs/roadmap.md)

## How it works

1. **It checks the call.** Each tool call meets your policy before it
   runs: allowed, blocked, or held until a person approves it in Slack.
2. **It writes it down.** The call and its outcome go into a hash-chained
   log, with PII and secrets masked, so an edited or missing entry shows up.
3. **It tells you in the morning.** `yoake digest` puts the blocked, denied
   and failed calls first, then the totals.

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

## Asking the agent vs asking yoake

You can ask an agent what it did, and it will tell you. That answer is the
agent describing itself. yoake's answer comes from a record written at each
tool call, by something that isn't the agent.

| | Asking the agent | Asking yoake |
|---|---|---|
| Where the answer comes from | The agent's own account, from what's left in its context | A log written as each tool call happened |
| Can it be wrong | Yes: agents leave things out, lose track on long runs, and report work as done when it isn't | It lists the calls that went through yoake, with their real outcome (`completed` or `failed`) |
| Calls that were stopped | Often left out or played down | Every blocked and denied call, with the rule's reason and who denied it |
| Several agents or sessions | Ask each one | One report across all of them |
| After the session ends | Nothing left to ask | The log is still there |
| Evidence it wasn't changed | None | Events are hash-chained; `yoake verify-audit` reports edits ([limits](#audit-log)) |

yoake only knows about tool calls routed through it: tools you wrapped
with the SDK and MCP servers behind the proxy. Anything the agent does
another way isn't in the record.

## What's in it

- **Policies as YAML.** Glob on tool names, conditions on arguments
  (amount over $500, recipient outside your domain, a credit card in the
  args), first match wins. Reviewable in a PR.
- **Human approval.** A ✅ or ❌ reaction in Slack, a queue on the
  dashboard, or your own channel. Limit who can approve. Nobody answers,
  nothing runs.
- **Shadow mode.** Run a new policy against real traffic and see what it
  *would* block before it blocks anything.
- **An audit trail.** Every decision and outcome, linked per call, with who
  approved it. PII and secrets are masked before they're written.
- **A digest.** `yoake digest` lists what was blocked, denied or failed
  first, then the totals, as text or a shareable HTML page.
- **A dashboard.** Self-hosted audit viewer, approval queue and policy
  editor.

## Two ways in

| You have | Use | Code changes |
|---|---|---|
| A Python agent (LangGraph, OpenAI Agents SDK, Claude Agent SDK, plain functions) | the [SDK](#in-code-the-python-sdk) | one wrapper |
| An MCP client (Claude Desktop, Cursor, Claude Code) and its MCP servers | the [MCP proxy](#no-code-the-mcp-proxy) | none, it's config |

Both use the same YAML policies, approvals and audit log.

```bash
pip install yoake
```

Python 3.10+. The only dependency is PyYAML; framework support is an extra
(`pip install "yoake[langgraph]"`, or `openai-agents`,
`claude-agent-sdk`, `slack`).

## In code: the Python SDK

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

## No code: the MCP proxy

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

Runnable versions of each are in [`examples/`](examples).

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
    channel="#agent-approvals",
    approvers=["U024BE7LH", "U0G9QF9C6"],
    timeout=300,
)
guarded = guard(refund, policy=policy, approval_handler=approvals)
```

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
$ yoake digest ~/.yoake/audit.jsonl
yoake digest: Dec 06 21:00 to Dec 07 21:00

Log integrity: hash chains intact (13 events, 2 chains)

Needs your attention (3)
  Dec 07 02:14  failed       run_shell  {"cmd": "pytest -q"}
                exit code 1
  Dec 07 02:31  blocked      drop_table  {"table": "users", "env": "prod"}
                never drop tables in prod
  Dec 07 03:05  denied       send_email  {"to": "[REDACTED:email]"}
                bulk email needs a human (nobody answered)

Shadow rules would have stepped in (1)
  Dec 07 03:40  would block  wire_transfer  {"amount": 900}
                shadow: transfers over 500

11 tool calls in 2 sessions
  8 allowed, 1 blocked, 1 approved, 1 denied (1 with no answer)
  1 failed after starting
```

The most-used tools and a line per session follow. `--since 8h` (or `30m`,
`2d`) changes the window, and `--html report.html` writes the same report
as one self-contained page. Args appear as they are
in the log, so they're masked unless you turned redaction off. The
integrity line is the file-only check from `yoake verify-audit`; run that
command for the details of any problem. To get a digest every morning, run
it from cron.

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

[`dashboard/`](dashboard) is a self-hosted Next.js + Postgres app with an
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
[dashboard/README.md](dashboard/README.md).

## Status

Pre-1.0: the API may still change between minor versions, and changes are
listed in [CHANGELOG.md](CHANGELOG.md). Next up is in
[docs/roadmap.md](docs/roadmap.md), and how it's built is in
[docs/architecture.md](docs/architecture.md).

Known limitations:

- The dashboard has one shared login and one API key; there are no users
  or projects yet.
- The MCP proxy speaks stdio, so it covers local MCP servers; remote
  (Streamable HTTP) servers aren't covered yet.

## Contributing

Issues and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Report
security issues privately as described in [SECURITY.md](SECURITY.md).

## License

[Apache 2.0](LICENSE)
