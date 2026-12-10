"""Summarise an audit log: what the agents did over a period, and what was
stopped.

The log is written at the tool-call boundary, outside the agent, so this is
a record of what ran rather than the agent's own account of it.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_DECISIONS = ("allowed", "blocked", "approved", "denied")

# The same call failing this often in one session looks like an agent
# retrying instead of changing course.
_LOOP_FAILURES = 3

# Reasons the policy engine gives an allowed call no rule matched.
_UNMATCHED = ("no matching rule", "shadow mode")
# Any of these means the policy did more than allow by default.
_POLICY_ACTIONS = ("blocked", "approved", "denied", "would_block", "would_approve")


@dataclass(frozen=True)
class Incident:
    """One event worth a person's attention."""

    timestamp: float
    session_id: str
    tool_name: str
    action: str
    # The rule's reason, or the error for a `failed` call.
    reason: str
    args: dict[str, Any]
    approver: str = ""


@dataclass(frozen=True)
class SessionSummary:
    session_id: str
    calls: int
    # Blocked or denied.
    stopped: int
    failed: int
    first: float
    last: float


@dataclass(frozen=True)
class Loop:
    """The same call failing again and again in one session."""

    session_id: str
    tool_name: str
    args: dict[str, Any]
    failures: int


@dataclass(frozen=True)
class Digest:
    since: float
    until: float
    allowed: int
    blocked: int
    approved: int
    denied: int
    # Of `denied`, the approval requests nobody answered.
    unanswered: int
    failed: int
    # Blocked, denied and failed calls, oldest first.
    attention: list[Incident]
    # Calls a shadow rule would have stopped, oldest first.
    shadow: list[Incident]
    # (tool name, calls), most used first.
    tools: list[tuple[str, int]]
    sessions: list[SessionSummary]
    # Most failures first.
    loops: list[Loop]
    # Every call was allowed by default, with no rule, limit or stop
    # involved: yoake recorded them and did nothing more.
    only_recorded: bool

    @property
    def calls(self) -> int:
        return self.allowed + self.blocked + self.approved + self.denied


def read_events(path: str | Path) -> list[dict[str, Any]]:
    """The events in a JSONL audit log. Lines that aren't events are
    skipped; `verify_audit_log()` is what reports those."""
    events = []
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(event, dict)
                and isinstance(event.get("timestamp"), (int, float))
                and isinstance(event.get("action"), str)
            ):
                events.append(event)
    return events


def summarize(events: Iterable[dict[str, Any]], since: float, until: float) -> Digest:
    """Digest of the events with `since <= timestamp < until`."""
    events = sorted(events, key=lambda e: e["timestamp"])
    # `failed` events are logged without args, and so is a `denied` for a
    # call left to Claude Code's prompt; take them from the call's decision
    # or `asked` event, which may be before the window.
    args_by_call = {
        e.get("call_id"): e["args"]
        for e in events
        if (e["action"] in _DECISIONS or e["action"] == "asked") and e.get("args")
    }

    counts: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    attention: list[Incident] = []
    shadow: list[Incident] = []
    by_session: dict[str, list[dict[str, Any]]] = {}
    unanswered = 0
    failures: Counter[tuple[str, str, str]] = Counter()
    policy_acted = False

    for event in events:
        if not since <= event["timestamp"] < until:
            continue
        action = event["action"]
        counts[action] += 1
        by_session.setdefault(str(event.get("session_id", "")), []).append(event)
        if action in _DECISIONS:
            tools[str(event.get("tool_name", ""))] += 1
        if action == "denied" and not event.get("approver"):
            unanswered += 1

        if action in ("blocked", "denied", "failed"):
            attention.append(_incident(event, args_by_call))
        elif action.startswith("would_"):
            shadow.append(_incident(event, args_by_call))
        if action == "failed":
            incident = attention[-1]
            key = json.dumps(incident.args, sort_keys=True, default=str)
            failures[(incident.session_id, incident.tool_name, key)] += 1
        reason = str(event.get("reason", ""))
        if action in _POLICY_ACTIONS or (
            action == "allowed" and not reason.startswith(_UNMATCHED)
        ):
            policy_acted = True

    return Digest(
        since=since,
        until=until,
        allowed=counts["allowed"],
        blocked=counts["blocked"],
        approved=counts["approved"],
        denied=counts["denied"],
        unanswered=unanswered,
        failed=counts["failed"],
        attention=attention,
        shadow=shadow,
        tools=tools.most_common(),
        sessions=[_session(session_id, evs) for session_id, evs in by_session.items()],
        loops=[
            Loop(session_id, tool_name, json.loads(args), n)
            for (session_id, tool_name, args), n in failures.most_common()
            if n >= _LOOP_FAILURES
        ],
        only_recorded=bool(counts["allowed"]) and not policy_acted,
    )


def _incident(event: dict[str, Any], args_by_call: dict[Any, Any]) -> Incident:
    args = event.get("args") or args_by_call.get(event.get("call_id"))
    return Incident(
        timestamp=event["timestamp"],
        session_id=str(event.get("session_id", "")),
        tool_name=str(event.get("tool_name", "")),
        action=event["action"],
        reason=str(event.get("reason", "")),
        args=args if isinstance(args, dict) else {},
        approver=str(event.get("approver", "")),
    )


def _session(session_id: str, events: list[dict[str, Any]]) -> SessionSummary:
    actions = Counter(e["action"] for e in events)
    return SessionSummary(
        session_id=session_id,
        calls=sum(actions[a] for a in _DECISIONS),
        stopped=actions["blocked"] + actions["denied"],
        failed=actions["failed"],
        first=events[0]["timestamp"],
        last=events[-1]["timestamp"],
    )
