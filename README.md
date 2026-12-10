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


**Require approval from selected Slack users before your Python agent runs
a tool, and record the decision and what happened when it ran.**

yoake wraps the tools your agent calls. Before a tool runs, its call is
checked against a short policy; calls the policy marks for approval are
posted to a Slack channel, and only the people you list can approve or
reject them. Every decision and every outcome goes into a local log.

```python
import os

from yoake import AuditLogger, guard
from yoake.approval.slack import SlackApprovalHandler
from yoake.config import policy_from_yaml_string

policy = policy_from_yaml_string("""
rules:
  - tool: send_email
    action: approve
    reason: outbound email needs a person
""")
approvals = SlackApprovalHandler(
    os.environ["SLACK_BOT_TOKEN"],
    "C0123ABC",                # the channel's id
    approvers=["U024BE7LH"],   # only these people can decide
)

send_email = guard(send_email, policy=policy, audit=AuditLogger(), approval_handler=approvals)
```

Your agent calls `send_email` as before. yoake posts the call and its
arguments to the channel and waits:

- a listed approver reacts ✅: the tool runs;
- a listed approver reacts ❌: it doesn't, and the call raises `BlockedByPolicy`
  with the reason;
- nobody on the list answers within 5 minutes: it doesn't run either.

The same works for LangGraph, the OpenAI Agents SDK and the Claude Agent
SDK through their adapters, which hand the reason back to the model
instead of raising ([frameworks](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#frameworks)).

## Try it

[examples/slack_approval.py](https://github.com/rayaan2003/yoake/blob/master/examples/slack_approval.py)
is the code above with a stand-in email tool that only prints, so nothing
is sent. Set up Slack (below), then:

```bash
pip install "yoake[slack]"
export SLACK_BOT_TOKEN=xoxb-...
python examples/slack_approval.py --channel C0123ABC --approver U024BE7LH
```

It asks three times: approve the first, reject the second and leave the
third alone until it times out (60 seconds in the example).

```
Asked Slack about email 1 of 3: react ✅ to approve it
  [mock] sent to ana@example.com: Your refund

Asked Slack about email 2 of 3: react ❌ to reject it
  not sent: approval denied (outbound email needs a person)

Asked Slack about email 3 of 3: don't react, let it time out
  not sent: approval denied (outbound email needs a person)

What the audit log recorded:
  call e3607c61  approved   slack:U024BE7LH
  call e3607c61  completed
  call 8550af4b  denied     slack:U024BE7LH
  call ad45237a  denied     no answer
```

## Set up Slack

yoake reads emoji reactions with a bot token; there's no webhook or
server to run.

1. At [api.slack.com/apps](https://api.slack.com/apps), choose **Create New
   App**, then **From scratch**, and pick your workspace.
2. Under **OAuth & Permissions**, add two **Bot Token Scopes**:
   `chat:write` (to post the request) and `reactions:read` (to see the
   answer).
3. **Install to Workspace**, then copy the **Bot User OAuth Token**
   (`xoxb-...`) into `SLACK_BOT_TOKEN`.
4. In the channel, run `/invite @your-app-name`. The channel's id
   (`C0123ABC`) is at the bottom of its details panel.
5. For each approver, open their profile, then **⋮**, then **Copy member
   ID** (`U024BE7LH`).

## What gets recorded

Each call's events share a `call_id` in `yoake_audit.jsonl` (in the
current directory, or `AuditLogger(log_path=...)`):

| You see | It means |
|---|---|
| `approved` by `slack:U…`, then `completed` | approved, and the function returned |
| `approved` by `slack:U…`, then `failed` with the error | approved, and the function raised |
| `denied` by `slack:U…` | rejected; the function never ran |
| `denied` with no approver | nobody on the list answered in time; it never ran |

Email addresses, US phone and social security numbers, card numbers and
common API keys in the args are masked in the log. `yoake digest yoake_audit.jsonl` summarises it, and `yoake
verify-audit yoake_audit.jsonl` checks that no entry was edited or removed.

## How it behaves

- **Who can decide.** Only the ids in `approvers`; other people's reactions
  are ignored. Leave `approvers` out and anyone in the channel can decide.
  If ✅ and ❌ are both there, ❌ wins.
- **Waiting.** The call blocks until there's an answer, checking every 5
  seconds for up to 5 minutes; both are settings (`poll_interval`,
  `timeout`). Your process has to keep running while it waits: there's no
  pause-and-resume, and if the process stops, the call never runs. For
  approvals that may take hours, use your framework's own (below).
- **No answer, or Slack failing,** means the tool doesn't run. If posting to
  Slack or reading reactions raises an error, the call raises it too, and
  that call has no entry in the log.
- **`completed` means your function returned without raising.** It isn't
  proof the email arrived or the write took effect, and `failed` doesn't
  prove it didn't: a call can time out after the other side acted.
- **What reviewers see.** The args are posted to Slack as they are; pass
  `redact_args=True` to mask PII and secrets there too.
- **What's checked.** Only the tools you wrap. Anything your agent does
  another way isn't seen or recorded.
- **The log** is local. Its hash chain shows an entry was edited, removed or
  reordered, but whoever can rewrite the whole file can recompute it.

## More

- **Rules beyond approval**: block a tool outright, match on argument
  values, or cap how often a tool runs. Those
  [limits](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#limits)
  count within one process and start again from zero when it restarts.
- **`yoake stop`** blocks every tool call yoake guards on the machine until
  `yoake resume`. The opt-in breaker does the same by itself after a number
  of blocked or denied calls in a window: repeated policy rejections, not
  failed tools.
- **Claude Code**: `yoake install claude-code` puts its tool calls through
  the same policy via hooks
  ([guide](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#claude-code)).
  Rules on Bash commands match the command's text, so they aren't a sandbox.
- **Any MCP client**: `yoake mcp-proxy` in front of an MCP server
  ([guide](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#mcp-proxy)).

## Other tools for nearby jobs

- **Approvals that pause and resume later**: LangGraph's `interrupt()` and
  the OpenAI Agents SDK's `needs_approval` stop a run and pick it up again,
  however long the answer takes; you build how people are told and answer.
- **Blocking destructive shell commands in coding agents**:
  [cc-safety-net](https://github.com/kenryu42/cc-safety-net) parses what a
  command does rather than matching its text, and works with many coding
  agents.
- **Claude Code's own rules**: `deny` permission rules apply in every
  permission mode
  ([docs](https://code.claude.com/docs/en/permission-modes)), and
  `claude agents` shows which background sessions are running, waiting on
  you or finished.

## Docs

- [Guide](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md): [Claude Code](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#claude-code),
  [MCP proxy](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#mcp-proxy),
  [policies](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#policies),
  [frameworks](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#frameworks),
  [approvals](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#approvals),
  [audit log](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#audit-log),
  [digest](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#digest),
  [dashboard](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#dashboard)
- [Architecture](https://github.com/rayaan2003/yoake/blob/master/docs/architecture.md), [roadmap](https://github.com/rayaan2003/yoake/blob/master/docs/roadmap.md),
  [changelog](https://github.com/rayaan2003/yoake/blob/master/CHANGELOG.md)
- [Website](https://rayaan2003.github.io/yoake/)

Pre-1.0, so the API may change between minor versions. Issues and PRs are
welcome: see [CONTRIBUTING.md](https://github.com/rayaan2003/yoake/blob/master/CONTRIBUTING.md), and report security
issues as described in [SECURITY.md](https://github.com/rayaan2003/yoake/blob/master/SECURITY.md).
[Apache 2.0](https://github.com/rayaan2003/yoake/blob/master/LICENSE).
