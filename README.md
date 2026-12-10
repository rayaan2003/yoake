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

Calls   13 in 2 sessions · 3 failed · 1 blocked · 1 denied · 1 would have been stopped
Status  running · log: hash chains intact (26 events, 2 chains)
Try     - Bash `pytest -q` failed 3 times in session a41c: a `breaker:` in the policy
          stops a loop like this
        - A watching rule would have stopped 1 call (touches a secrets file from the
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
```

```bash
pipx install yoake
yoake install claude-code
```

## How it works

1. **It checks the call.** Each tool call meets your policy before it
   runs: allowed, blocked, or held until a person approves it, in
   Claude Code's own prompt, in Slack or on the dashboard.
2. **It writes it down.** The call and its outcome go into a hash-chained
   log, with PII and secrets masked, so an edited or missing entry shows up.
3. **It tells you in the morning.** `yoake digest` opens with a short
   summary and what to change, then the blocked, denied and failed calls,
   in your terminal, a Slack channel or an HTML page.

## Ask the agent, or ask yoake

| | Ask the agent | Ask yoake |
|---|---|---|
| Source | Its own memory of the run | A log written at every call |
| Failures | Can say "done" when it isn't | Completed or failed, as recorded |
| Stopped calls | Often left out | All listed, with the reason |
| Many agents | Ask each one | One report |
| After the session | Nothing left to ask | The log is still there |
| Edits | No way to tell | The hash chain shows them ([limits](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#audit-log)) |

yoake sees the tool calls routed through it. Anything an agent does
another way isn't in the record.

## Quick start

Put every tool call Claude Code makes through yoake (Bash, file edits,
MCP tools, all of it):

```bash
pipx install yoake    # somewhere that stays put: the hooks run from it
yoake install claude-code
```

It starts you on a policy in `~/.yoake/policy.yaml` that blocks
force-pushes to main and `rm -rf ~`, and watches (logs, without blocking
yet) secrets files, `curl | sh` and deploys. Edit it to suit; the
[guide](https://github.com/rayaan2003/yoake/blob/master/docs/guide.md#claude-code)
explains the rules.

For a Python agent, `pip install yoake` into its environment and wrap
a tool:

```python
from yoake import Action, PolicyEngine, Rule, guard

policy = PolicyEngine()
policy.add_rule(Rule("delete_*", Action.BLOCK, reason="irreversible"))

delete_customer = guard(delete_customer, policy=policy)
```

Or put the proxy in front of an MCP server, with no code:

```bash
claude mcp add filesystem -- yoake mcp-proxy --policy ~/.yoake/policy.yaml \
  -- npx -y @modelcontextprotocol/server-filesystem ~/notes
```

Then see what happened:

```bash
yoake digest --since 8h
```

And if something looks wrong, `yoake stop` blocks every tool call until
`yoake resume`.

Works with Claude Code, LangGraph, the OpenAI Agents SDK, the Claude Agent
SDK, plain Python functions and any MCP client.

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
