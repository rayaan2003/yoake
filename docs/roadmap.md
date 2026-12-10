# Roadmap

Shipped work is in [CHANGELOG.md](../CHANGELOG.md); the reasoning behind
existing design is in [architecture.md](architecture.md).

**After 0.3.0 the scope is settled.** The main job is requiring approval
from selected Slack users before a Python agent runs a tool, and recording
the decision and outcome. Changes follow demonstrated use and bug reports;
a feature request isn't a commitment. Everything below is an idea that real
use could make worth doing, not a plan.

## Ideas

1. **"Says done, but isn't"** — compare what the agent says at the end of
   a Claude Code session (the Stop hook's `last_assistant_message`) with
   the log: "all tests pass" after a failed `pytest`, or "done" with calls
   still blocked. Flag those sessions at the top of the digest. Pattern
   matching against the log, no model call.
2. **Receipts on pull requests** — when an agent opens a PR, comment with
   what it ran in that session: failures, blocked calls, and whether the
   log's hash chain is intact.
3. **OpenClaw plugin** — a TypeScript plugin on its `before_tool_call`
   hook, so always-on agents get yoake with one install.

## Further out

1. **More coding agents** — Codex CLI and Gemini CLI through their hooks,
   the way Claude Code works; a Claude Code plugin as another way to
   install; and a project-scope install (`.claude/settings.json`) a team
   can commit, which needs paths that work on every clone.
2. **Remote stop** — stop and resume from Slack or the dashboard, and post
   to Slack when the breaker trips. Stopping one agent rather than all, and
   ending a Claude Agent SDK session outright rather than only blocking its
   tools.
3. **Multi-user dashboard** — projects, per-project API keys, roles, and
   named reviewers on approvals; SSO after that.
4. **Policy hot-reload** from the dashboard without restarting the agent
   (or the MCP proxy).
5. **MCP proxy over HTTP** — Streamable HTTP transport for remote MCP
   servers, alongside stdio; and one approval per multi-round
   (`input_required`) tool call instead of one per round.
6. **TypeScript SDK.**
7. **Whole-chain deletion check** — `verify-audit --dashboard-url` can't
   notice a chain deleted entirely from the local log, since nothing left
   names it; list the dashboard's chains for a time range to close that.

## Not planned

- Prompt-injection detection — well covered elsewhere and not what yoake
  is for.
- ML-based PII detection — revisit only if the regex false-negative rate is
  a real problem for users.

## Done

- Shadow mode (log-only rollout), per rule or whole policy.
- PII/secrets redacted in audit-logged args by default.
- `call_id` links each call's decision and outcome (`completed`/`failed`).
- Approvals record who decided (`approver`) and link to their call.
- Claude Agent SDK enforcement via a `PreToolUse` hook, so pre-allowed tools
  and `bypassPermissions` no longer skip policy.
- Approval waits run off the event loop in every async integration.
- Slack approver allow-list.
- MCP proxy (stdio): policy for any MCP client without code changes.
- Optional redaction of args in Slack/dashboard approval requests.
- Hash-chained audit events and `yoake verify-audit`.
- The dashboard stores audit hash chains and shows gaps and broken links.
- `yoake verify-audit --dashboard-url` cross-checks a local log with the
  dashboard's copy.
- `yoake digest`: what was blocked, denied or failed, then the totals, as
  text or an HTML page.
- `yoake digest --slack-channel` posts the digest to Slack.
- Limits: call counts or an argument's total per tool, over a sliding
  window.
- `yoake stop` / `yoake resume`, and a breaker that stops everything after
  too many blocked, denied or failed calls.
- `yoake install claude-code`: every Claude Code tool call through yoake,
  via its hooks.
