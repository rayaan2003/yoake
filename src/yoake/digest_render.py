"""Render a Digest as terminal text or a self-contained HTML page."""

from __future__ import annotations

import json
from datetime import datetime
from html import escape
from typing import Any

from yoake.audit_chain import ChainReport
from yoake.digest import Digest, Incident, SessionSummary

_MAX_ARGS_LENGTH = 100
_TOP_TOOLS = 10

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
    text = json.dumps(args, default=str, ensure_ascii=False)
    return text if len(text) <= _MAX_ARGS_LENGTH else text[: _MAX_ARGS_LENGTH - 1] + "…"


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
        if detail := _detail(i):
            lines.append(f"{'':16}{detail}")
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
        f"<br><span class=muted>{escape(_detail(i))}</span></td></tr>"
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
