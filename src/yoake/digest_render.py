"""Render a Digest as terminal text, a self-contained HTML page or a Slack
message."""

from __future__ import annotations

import json
import re
import textwrap
from collections import Counter
from datetime import datetime
from html import escape
from typing import Any

from yoake.audit_chain import ChainReport
from yoake.digest import Digest, Incident, SessionSummary
from yoake.stop import Stop

_MAX_ARGS_LENGTH = 100
_MAX_DETAIL_LINES = 4
_TOP_TOOLS = 10
_SLACK_INCIDENTS = 10
# Raw characters, before escaping. Slack rejects a block over 3000 and `&`
# escapes to five.
_SLACK_DETAIL_LENGTH = 500
_SLACK_NAME_LENGTH = 100
_MAX_TIPS = 3
_TEXT_WIDTH = 88
_TIP_COMMAND_LENGTH = 60

_LABELS = {
    "blocked": "blocked",
    "denied": "denied",
    "failed": "failed",
    "would_block": "would block",
    "would_approve": "would ask",
}


def render_text(digest: Digest, integrity: ChainReport, stopped: Stop | None = None) -> str:
    """stopped: the stop in force now, if any (`yoake.stop.current_stop()`)."""
    lines = [f"yoake digest: {_period(digest)}", ""]
    for label, texts in _card(digest, integrity, stopped):
        bullet = "- " if label == "Try" else ""
        for n, text in enumerate(texts):
            lines += textwrap.wrap(
                text,
                _TEXT_WIDTH,
                initial_indent=f"{label if n == 0 else '':<6}  {bullet}",
                subsequent_indent=" " * (8 + len(bullet)),
                break_on_hyphens=False,
            )
    if not digest.calls and not digest.failed:
        return "\n".join(lines) + "\n"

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


def render_html(digest: Digest, integrity: ChainReport, stopped: Stop | None = None) -> str:
    good = not integrity.breaks and stopped is None
    rows = "".join(
        f"<tr><th>{label}</th><td>{'<br>'.join(_html_code(text) for text in texts)}</td></tr>"
        for label, texts in _card(digest, integrity, stopped)
    )
    body = [
        "<h1>What your agents actually did</h1>",
        f"<p class=muted>{escape(_period(digest))}. Recorded by yoake at each tool call, "
        "not reported by the agent.</p>",
        f"<table class='card {'ok' if good else 'bad'}'>{rows}</table>",
    ]
    if digest.calls or digest.failed:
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


def render_slack(
    digest: Digest, integrity: ChainReport, stopped: Stop | None = None
) -> dict[str, Any]:
    """`text` and `blocks` for Slack's chat.postMessage. Args are left out,
    a channel reaching more people than the log does, except a repeated
    failure's command in the suggestions."""
    card = []
    for label, texts in _card(digest, integrity, stopped):
        if label == "Status":
            texts = [f"{_status_emoji(integrity, stopped)} {texts[0]}"]
        if label == "Try":
            texts = [f"• {text}" for text in texts]
            card.append(f"*{label}*\n" + "\n".join(_mrkdwn(text) for text in texts))
        else:
            card.append(f"*{label}*  {_mrkdwn(texts[0])}")
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": "yoake digest"}},
        _slack_context(_mrkdwn(_period(digest))),
        _slack_section("\n".join(card)),
    ]
    if not digest.calls and not digest.failed:
        return {"text": _slack_text(digest, integrity, stopped), "blocks": blocks}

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
    return {"text": _slack_text(digest, integrity, stopped), "blocks": blocks}


def _slack_text(digest: Digest, integrity: ChainReport, stopped: Stop | None) -> str:
    """What Slack shows in notifications, where blocks aren't rendered."""
    parts = ["STOPPED"] if stopped else []
    parts.append(_headline(digest) if digest.calls or digest.failed else "no tool calls")
    if digest.attention:
        parts.append(f"{len(digest.attention)} to look at")
    if integrity.breaks:
        parts.append(_count(len(integrity.breaks), "log problem"))
    return "yoake digest: " + ", ".join(parts)


def _status_emoji(report: ChainReport, stopped: Stop | None) -> str:
    if report.breaks or stopped:
        return ":warning:"
    return ":white_check_mark:" if report.events else ":grey_question:"


def _card(
    digest: Digest, integrity: ChainReport, stopped: Stop | None
) -> list[tuple[str, list[str]]]:
    """The few lines at the top of a digest: (label, lines) for Calls,
    Status and, when there's anything to suggest, Try."""
    state = f"{stopped.describe()}, until `yoake resume`" if stopped else "running"
    card = [
        ("Calls", [_calls(digest)]),
        ("Status", [f"{state} · log: {_integrity(integrity)}"]),
    ]
    if tips := _tips(digest):
        card.append(("Try", tips))
    return card


def _calls(digest: Digest) -> str:
    if not digest.calls and not digest.failed:
        return "none in this period"
    parts = [f"{digest.calls} in {_count(len(digest.sessions), 'session')}"]
    counts = {"failed": digest.failed, "blocked": digest.blocked, "denied": digest.denied}
    parts += [f"{n} {word}" for word, n in counts.items() if n]
    if digest.shadow:
        parts.append(f"{len(digest.shadow)} would have been stopped")
    if len(parts) == 1:
        parts.append("nothing blocked, denied or failed")
    return " · ".join(parts)


def _tips(digest: Digest) -> list[str]:
    """Suggestions from what's in the log, most pressing first."""
    tips = [
        f"{_call(loop.tool_name, loop.args)} failed {loop.failures} times in session "
        f"{loop.session_id[:8]}: a `breaker:` in the policy stops a loop like this"
        for loop in digest.loops
    ]
    if digest.unanswered:
        tips.append(
            f"{_count(digest.unanswered, 'approval')} got no answer: for runs nobody "
            "watches, use `--approval slack`"
        )
    for reason, n in Counter(i.reason for i in digest.shadow).most_common():
        which = f" ({reason})" if reason else ""
        tips.append(
            f"A watching rule would have stopped {_count(n, 'call')}{which}: delete its "
            "`shadow: true` to enforce it, or narrow it if they were fine"
        )
    if digest.only_recorded:
        tips.append(
            "No rule matched any call, so yoake only recorded them: write a policy, or "
            "run `yoake install claude-code` for a starter one"
        )
    return tips[:_MAX_TIPS]


def _call(tool_name: str, args: dict[str, Any]) -> str:
    command = args.get("command")
    if not isinstance(command, str):
        return f"`{tool_name}`"
    # A backtick in the command would end the code span early.
    command = _cut(command, _TIP_COMMAND_LENGTH).replace("`", "'")
    return f"{tool_name} `{command}`"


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


def _html_code(text: str) -> str:
    """`text` escaped, with its `backtick` spans as <code>."""
    return re.sub(r"`([^`]*)`", r"<code>\1</code>", escape(text))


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
  .card {{ border: 1px solid var(--line); border-radius: 6px; border-collapse: separate;
    padding: 0.25rem 0.75rem; }}
  .card th {{ text-align: left; vertical-align: top; padding: 0.45rem 1rem 0.45rem 0;
    white-space: nowrap; }}
  .card td, .card th {{ border-top: 0; }}
  .card.ok {{ border-color: #16a34a; }}
  .card.bad {{ border-color: #dc2626; }}
  .tag {{ padding: 0.1rem 0.45rem; border-radius: 999px; font-size: 0.8rem;
    border: 1px solid var(--line); white-space: nowrap; }}
  .tag.blocked, .tag.denied, .tag.failed {{ border-color: #dc2626; }}
</style>
<body>
{body}
</body>
</html>
"""
