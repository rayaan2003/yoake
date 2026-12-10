"""Limits: how often a tool may run, or how much of one of its args may
add up, over a sliding window.

They cap what yoake can see at the tool-call boundary, such as refunds
issued or emails sent. Model token spend isn't visible from there.
"""

from __future__ import annotations

import fnmatch
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from yoake.policy import Action

_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}

# One lock for every limit: a call is checked against all the limits it
# matches and takes its share of each in one step, so parallel calls can't
# both fit under a cap that only has room for one.
_lock = threading.Lock()
_clock = time.monotonic


@dataclass(eq=False)
class Limit:
    """At most `max` calls to tools matching `tool_pattern` in any `per`
    seconds or, with `sum_arg`, at most `max` of that arg added up across
    those calls.

    action: what a call over the limit gets, BLOCK or APPROVE. With
    APPROVE, approved calls still count, so each further one asks again
    until older calls leave the window.
    shadow: as `Rule.shadow`, audit `would_<action>` and don't enforce.

    Usage is held in this object: it's per process, and starts from zero
    when the process does.
    """

    tool_pattern: str
    max: float
    per: float
    sum_arg: str | None = None
    action: Action = Action.BLOCK
    reason: str = ""
    name: str = ""
    shadow: bool = False
    # (when, amount) for each call in the window, oldest first.
    _used: deque[tuple[float, float]] = field(default_factory=deque, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.action == Action.ALLOW:
            raise ValueError("a limit's action is block or approve, not allow")
        if not (self.per > 0 and self.max >= 0):
            raise ValueError("a limit needs per > 0 and max >= 0")

    def describe(self) -> str:
        if self.reason:
            return self.reason
        name = f" {self.name}" if self.name else ""
        calls = "call" if self.max == 1 and self.sum_arg is None else "calls"
        tools = f"tool {calls}" if self.tool_pattern == "*" else f"{self.tool_pattern} {calls}"
        if self.sum_arg is None:
            return f"limit{name}: {self.max:g} {tools} per {duration_text(self.per)}"
        return (
            f"limit{name}: {self.max:g} {self.sum_arg} per {duration_text(self.per)} "
            f"across {tools}"
        )

    def _amount(self, args: dict[str, Any]) -> float | None:
        if self.sum_arg is None:
            return 1.0
        try:
            value = float(args[self.sum_arg])
        except (KeyError, TypeError, ValueError):
            return None
        # Negative amounts count as positive so an agent can't free up budget
        # by sending one; NaN would compare as under any cap.
        return abs(value) if math.isfinite(value) else None

    def saved_usage(self) -> list[tuple[float, float]]:
        """(wall-clock time, amount) for each call in the window, for
        `restore_usage()` in a later process."""
        offset = time.time() - _clock()
        with _lock:
            self._used_since(_clock() - self.per)
            return [(when + offset, amount) for when, amount in self._used]

    def restore_usage(self, saved: list[tuple[float, float]]) -> None:
        # Saved as wall-clock times: the monotonic clock restarts from zero
        # at boot, so a saved monotonic time could sit in the window forever.
        offset = _clock() - time.time()
        with _lock:
            self._used = deque(sorted((when + offset, amount) for when, amount in saved))

    def _used_since(self, start: float) -> float:
        while self._used and self._used[0][0] <= start:
            self._used.popleft()
        return sum(amount for _, amount in self._used)


@dataclass(frozen=True)
class LimitHit:
    limit: Limit
    reason: str


@dataclass
class Reservation:
    """A call's check against the limits it matches.

    exceeded: the enforced limit it's over, the strictest if several.
    would_exceed: a shadow limit it's over.
    """

    exceeded: LimitHit | None = None
    would_exceed: LimitHit | None = None
    _taken: list[tuple[Limit, tuple[float, float]]] = field(default_factory=list)

    def release(self) -> None:
        """Give back what the call took, for a call that didn't run."""
        with _lock:
            for limit, entry in self._taken:
                # It may have left the window already.
                if entry in limit._used:
                    limit._used.remove(entry)
            self._taken.clear()


def reserve(
    limits: list[Limit], tool_name: str, args: dict[str, Any], *, enforce: bool = True
) -> Reservation:
    """Check a call against `limits` and, unless that blocks it, count it
    toward each one it matches. `release()` the reservation if the call
    doesn't run after all. enforce=False treats every limit as shadow."""
    reservation = Reservation()
    now = _clock()
    with _lock:
        hits: list[tuple[Limit, float | None]] = []
        for limit in limits:
            if not fnmatch.fnmatch(tool_name, limit.tool_pattern):
                continue
            amount = limit._amount(args)
            hits.append((limit, amount))
            if amount is not None and limit._used_since(now - limit.per) + amount <= limit.max:
                continue
            hit = LimitHit(limit, _reason(limit, amount))
            if limit.shadow or not enforce:
                reservation.would_exceed = reservation.would_exceed or hit
            elif reservation.exceeded is None or (
                limit.action == Action.BLOCK and reservation.exceeded.limit.action != Action.BLOCK
            ):
                reservation.exceeded = hit

        exceeded = reservation.exceeded
        if exceeded is not None and exceeded.limit.action == Action.BLOCK:
            return reservation
        for limit, amount in hits:
            entry = (now, amount if amount is not None else 0.0)
            limit._used.append(entry)
            reservation._taken.append((limit, entry))
    return reservation


def _reason(limit: Limit, amount: float | None) -> str:
    if amount is None:
        return f"{limit.describe()}; {limit.sum_arg} isn't a number, so it can't be counted"
    return limit.describe()


def parse_duration(text: str) -> float:
    """Seconds in a duration like 30m, 8h or 2d."""
    try:
        seconds = float(text[:-1]) * _UNIT_SECONDS[text[-1:]]
    except (ValueError, KeyError):
        raise ValueError(f"{text!r} isn't a duration like 30m, 8h or 2d") from None
    if not seconds > 0:
        raise ValueError(f"{text!r} isn't a duration like 30m, 8h or 2d")
    return seconds


def duration_text(seconds: float) -> str:
    for unit, size in reversed(_UNIT_SECONDS.items()):
        if seconds >= size and seconds % size == 0:
            return f"{seconds / size:g}{unit}"
    return f"{seconds:g}s"
