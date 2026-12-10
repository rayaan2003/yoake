"""Render a Digest as terminal text, a self-contained HTML page or a Slack
message."""

from __future__ import annotations

import json
from datetime import datetime
from html import escape
from typing import Any

from yoake.audit_chain import ChainReport
from yoake.digest import Digest, Incident, SessionSummary

_MAX_ARGS_LENGTH = 100
_MAX_DETAIL_LINES = 4
_TOP_TOOLS = 10
_SLACK_INCIDENTS = 10
# Raw characters, before escaping. Slack rejects a block over 3000 and `&`
# escapes to five.
_SLACK_DETAIL_LENGTH = 500
_SLACK_NAME_LENGTH = 100

_LABELS = {
    "blocked": "blocked",
    "denied": "denied",
    "failed": "failed",
    "would_block": "would block",
    "would_approve": "would ask",
}


def render_text(digest: Digest, integrity: ChainReport) -> str:
    lines = [f"yoake digest: {_period(digest)}", "", f"Log integrity: {_integrity(integrity)}"]
    if not digest.calls and not digest.failed:
        return "\n".join([*lines, "", "No tool calls in this period."]) + "\n"

    lines += ["", f"Needs your attention ({len(digest.attention)})"]
    lines += _incident_lines(digest.attention) or ["  nothing was blocked, denied or failed"]
    if digest.shadow:
        lines += ["", f"Shadow rules would have stepped in ({len(digest.shadow)})"]
        lines += _incident_lines(digest.shadow)

    lines += ["", _headline(digest), f"  {_breakdown(digest)}"]
    if digest.failed:
        lines.append(f"  {digest.failed} failed after starting")
    if digest.tools:
        width = max(len(name) for name, _ in digest.tools[:_TOP_TOOLS])
        lines += ["", "Most used"]
        lines += [f"  {name:<{width}}  {n}" for name, n in digest.tools[:_TOP_TOOLS]]
    if len(digest.sessions) > 1:
        lines += ["", "Sessions"]
        width = max(len(s.session_id) for s in digest.sessions)
        lines += [f"  {s.session_id:<{width}}  {_session(s)}" for s in digest.sessions]
    return "\n".join(lines) + "\n"


def render_html(digest: Digest, integrity: ChainReport) -> str:
    intact = not integrity.breaks
    body = [
        "<h1>What your agents actually did</h1>",
        f"<p class=muted>{escape(_period(digest))}. Recorded by yoake at each tool call, "
        "not reported by the agent.</p>",
        f"<p class='integrity {'ok' if intact else 'bad'}'>Log integrity: "
        f"{escape(_integrity(integrity))}</p>",
    ]
    if not digest.calls and not digest.failed:
        body.append("<p>No tool calls in this period.</p>")
    else:
        body.append(f"<h2>Needs your attention ({len(digest.attention)})</h2>")
        body.append(
            _incident_table(digest.attention)
            or "<p class=muted>Nothing was blocked, denied or failed.</p>"
        )
        if digest.shadow:
            body.append(f"<h2>Shadow rules would have stepped in ({len(digest.shadow)})</h2>")
            body.append(_incident_table(digest.shadow))
        body.append(f"<h2>{escape(_headline(digest))}</h2>")
        body.append(f"<p>{escape(_breakdown(digest))}</p>")
        if digest.failed:
            body.append(f"<p>{digest.failed} failed after starting</p>")
        if digest.tools:
            rows = "".join(
                f"<tr><td><code>{escape(name)}</code></td><td>{n}</td></tr>"
                for name, n in digest.tools[:_TOP_TOOLS]
            )
            body.append(f"<h2>Most used</h2><table>{rows}</table>")
        if len(digest.sessions) > 1:
            rows = "".join(
                f"<tr><td><code>{escape(s.session_id)}</code></td><td>{escape(_session(s))}</td></tr>"
                for s in digest.sessions
            )
            body.append(f"<h2>Sessions</h2><table>{rows}</table>")
    return _PAGE.format(body="\n".join(body))


def render_slack(digest: Digest, integrity: ChainReport) -> dict[str, Any]:
    """`text` and `blocks` for Slack's chat.postMessage. Args are left out:
    a channel reaches more people than the log does."""
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": "yoake digest"}},
        _slack_context(_mrkdwn(_period(digest))),
        _slack_section(
            f"{_integrity_emoji(integrity)} Log integrity: {_mrkdwn(_integrity(integrity))}"
        ),
    ]
    if not digest.calls and not digest.failed:
        blocks.append(_slack_section("No tool calls in this period."))
        return {"text": _slack_text(digest, integrity), "blocks": blocks}

    blocks.append(_slack_section(f"*Needs your attention ({len(digest.attention)})*"))
    blocks += _slack_incidents(digest.attention) or [
        _slack_context("Nothing was blocked, denied or failed.")
    ]
    if digest.shadow:
        heading = f"*Shadow rules would have stepped in ({len(digest.shadow)})*"
        blocks.append(_slack_section(heading))
        blocks += _slack_incidents(digest.shadow)

    totals = f"*{_headline(digest)}*\n{_breakdown(digest)}"
    if digest.failed:
        totals += f"\n{digest.failed} failed after starting"
    blocks.append(_slack_section(totals))
    if digest.tools:
        tools = " · ".join(f"{_code(name)} {n}" for name, n in digest.tools[:_TOP_TOOLS])
        blocks.append(_slack_context(f"Most used: {tools}"))
    return {"text": _slack_text(digest, integrity), "blocks": blocks}


def _slack_text(digest: Digest, integrity: ChainReport) -> str:
    """What Slack shows in notifications, where blocks aren't rendered."""
    parts = [_headline(digest) if digest.calls or digest.failed else "no tool calls"]
    if digest.attention:
        parts.append(f"{len(digest.attention)} to look at")
    if integrity.breaks:
        parts.append(_count(len(integrity.breaks), "log problem"))
    return "yoake digest: " + ", ".join(parts)


def _integrity_emoji(report: ChainReport) -> str:
    if report.breaks:
        return ":warning:"
    return ":white_check_mark:" if report.events else ":grey_question:"


def _slack_incidents(incidents: list[Incident]) -> list[dict[str, Any]]:
    blocks = []
    for i in incidents[:_SLACK_INCIDENTS]:
        line = f"*{_LABELS.get(i.action, i.action)}*  {_code(i.tool_name)}  {_when(i.timestamp)}"
        if detail := _detail(i):
            line += f"\n{_mrkdwn(_cut(detail, _SLACK_DETAIL_LENGTH))}"
        blocks.append(_slack_section(line))
    if (hidden := len(incidents) - _SLACK_INCIDENTS) > 0:
        blocks.append(_slack_context(f"…and {hidden} more. `yoake digest` lists them all."))
    return blocks


def _slack_section(text: str) -> dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _slack_context(text: str) -> dict[str, Any]:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}


def _mrkdwn(text: str) -> str:
    # Reasons and errors can carry text the agent wrote; unescaped, `<!channel>`
    # pings everyone and `<https://x|y>` is a disguised link.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _code(text: str) -> str:
    # A backtick in the name would end the code span early.
    name = _cut(text, _SLACK_NAME_LENGTH).replace("`", "'")
    return f"`{_mrkdwn(name)}`"


def _cut(text: str, length: int) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


def _period(digest: Digest) -> str:
    return f"{_when(digest.since)} to {_when(digest.until)}"


def _when(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%b %d %H:%M")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _integrity(report: ChainReport) -> str:
    if report.breaks:
        return f"{_count(len(report.breaks), 'problem')} found. Run `yoake verify-audit`."
    if not report.events:
        return "not checked, these events have no hashes"
    text = (
        f"hash chains intact ({_count(report.events, 'event')}, {_count(report.chains, 'chain')})"
    )
    if report.unchained:
        text += f"; {_count(report.unchained, 'older event')} with no hash"
    return text


def _headline(digest: Digest) -> str:
    return f"{_count(digest.calls, 'tool call')} in {_count(len(digest.sessions), 'session')}"


def _breakdown(digest: Digest) -> str:
    denied = f"{digest.denied} denied"
    if digest.unanswered:
        denied += f" ({digest.unanswered} with no answer)"
    return (
        f"{digest.allowed} allowed, {digest.blocked} blocked, "
        f"{digest.approved} approved, {denied}"
    )


def _session(session: SessionSummary) -> str:
    text = f"{_count(session.calls, 'call')}, {session.stopped} stopped, {session.failed} failed"
    return f"{text}, {_when(session.first)} to {_when(session.last)}"


def _args(args: dict[str, Any]) -> str:
    if not args:
        return ""
    return _cut(json.dumps(args, default=str, ensure_ascii=False), _MAX_ARGS_LENGTH)


def _detail(incident: Incident) -> str:
    if incident.action == "denied":
        who = f"by {incident.approver}" if incident.approver else "nobody answered"
        return f"{incident.reason} ({who})" if incident.reason else who
    return incident.reason


def _incident_lines(incidents: list[Incident]) -> list[str]:
    lines = []
    for i in incidents:
        label = _LABELS.get(i.action, i.action)
        line = f"  {_when(i.timestamp)}  {label:<11}  {i.tool_name}  {_args(i.args)}"
        lines.append(line.rstrip())
        # Errors run to several lines (a Bash failure is its exit code, then
        # the output); keep each one under the call it belongs to.
        detail = _detail(i).splitlines()
        for text in detail[:_MAX_DETAIL_LINES]:
            lines.append(f"{'':16}{text}".rstrip())
        if len(detail) > _MAX_DETAIL_LINES:
            lines.append(f"{'':16}…")
    return lines


def _incident_table(incidents: list[Incident]) -> str:
    if not incidents:
        return ""
    rows = "".join(
        f"<tr><td>{escape(_when(i.timestamp))}</td>"
        f"<td><span class='tag {escape(i.action)}'>"
        f"{escape(_LABELS.get(i.action, i.action))}</span></td>"
        f"<td><code>{escape(i.tool_name)}</code> "
        f"<code class=muted>{escape(_args(i.args))}</code>"
        f"<br><span class='muted detail'>{escape(_detail(i))}</span></td></tr>"
        for i in incidents
    )
    return f"<table>{rows}</table>"


_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>yoake digest</title>
<style>
  :root {{ color-scheme: light dark; --muted: #6b7280; --line: #8884; }}
  body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 760px; margin: 2rem auto;
    padding: 0 1rem; }}
  h1 {{ font-size: 1.5rem; margin-bottom: 0.25rem; }}
  h2 {{ font-size: 1.05rem; margin-top: 2rem; }}
  table {{ border-collapse: collapse; width: 100%; }}
  td {{ padding: 0.45rem 0.6rem 0.45rem 0; border-top: 1px solid var(--line);
    vertical-align: top; }}
  td:first-child {{ white-space: nowrap; color: var(--muted); }}
  code {{ font-size: 0.9em; overflow-wrap: anywhere; }}
  .muted {{ color: var(--muted); }}
  .detail {{ white-space: pre-line; }}
  .integrity {{ padding: 0.5rem 0.75rem; border-radius: 6px; border: 1px solid var(--line); }}
  .integrity.ok {{ border-color: #16a34a; }}
  .integrity.bad {{ border-color: #dc2626; font-weight: 600; }}
  .tag {{ padding: 0.1rem 0.45rem; border-radius: 999px; font-size: 0.8rem;
    border: 1px solid var(--line); white-space: nowrap; }}
  .tag.blocked, .tag.denied, .tag.failed {{ border-color: #dc2626; }}
</style>
<body>
{body}
</body>
</html>
"""
