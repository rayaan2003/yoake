# Roadmap

What's next, in priority order. Shipped work moves to
[CHANGELOG.md](../CHANGELOG.md); the reasoning behind existing design is in
[architecture.md](architecture.md).

yoake is aimed at agents that run unattended: a record of what they did
that doesn't depend on the agent's own account, and limits that stop a run
going wrong while nobody is watching.

## Next

1. **OpenClaw plugin** — a TypeScript plugin on its `before_tool_call`
   hook, so always-on agents get yoake with one install.

## Later

1. **Remote stop** — stop and resume from Slack or the dashboard, and post
   to Slack when the breaker trips. Stopping one agent rather than all, and
   ending a Claude Agent SDK session outright rather than only blocking its
   tools.
2. **Multi-user dashboard** — projects, per-project API keys, roles, and
   named reviewers on approvals; SSO after that.
3. **Policy hot-reload** from the dashboard without restarting the agent
   (or the MCP proxy).
4. **MCP proxy over HTTP** — Streamable HTTP transport for remote MCP
   servers, alongside stdio; and one approval per multi-round
   (`input_required`) tool call instead of one per round.
5. **TypeScript SDK.**
6. **Whole-chain deletion check** — `verify-audit --dashboard-url` can't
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
