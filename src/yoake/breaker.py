"""The breaker: stops every tool call (see yoake.stop) after too many
blocked or denied calls in a window, an agent that keeps trying what the
policy, or its reviewers, refuse.

Calls that ran and failed don't count: failing and retrying is how an
agent debugs, and the breaker can't tell that from being stuck. It says
nothing about whether work is stuck or finished.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from yoake.audit import AuditEvent
from yoake.limits import duration_text
from yoake.stop import current_stop, stop

_log = logging.getLogger("yoake")

_TROUBLE = ("blocked", "denied")


@dataclass(eq=False)
class Breaker:
    """Trips after `trip_after` blocked or denied calls within `within`
    seconds, counted across every AuditLogger it watches. Tripping
    writes the stop file, so it stops every agent on the machine and stays
    stopped until `yoake resume`."""

    trip_after: int
    within: float
    _times: deque[float] = field(default_factory=deque, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.trip_after < 1 or not self.within > 0:
            raise ValueError("a breaker needs trip_after >= 1 and within > 0")

    def describe(self) -> str:
        calls = "call" if self.trip_after == 1 else "calls"
        return (
            f"{self.trip_after} blocked or denied {calls} "
            f"in {duration_text(self.within)}"
        )

    def saved_trouble(self) -> list[float]:
        """Wall-clock times of the trouble counted so far, for
        `restore_trouble()` in a later process."""
        offset = time.time() - time.monotonic()
        with self._lock:
            return [when + offset for when in self._times]

    def restore_trouble(self, saved: list[float]) -> None:
        # Wall-clock for the same reason as Limit.restore_usage().
        offset = time.monotonic() - time.time()
        with self._lock:
            self._times = deque(sorted(when + offset for when in saved))

    def observe(self, event: AuditEvent) -> None:
        if event.action not in _TROUBLE:
            return
        # Calls blocked by a stop already in force aren't new trouble, and
        # counting them would trip again over a person's own `yoake stop`.
        if current_stop() is not None:
            return
        now = time.monotonic()
        with self._lock:
            self._times.append(now)
            while self._times and self._times[0] <= now - self.within:
                self._times.popleft()
            if len(self._times) < self.trip_after:
                return
            self._times.clear()
        reason = self.describe()
        try:
            stop(reason, by="breaker", at=time.time())
        except OSError:
            # The tool call that tripped it has already been decided; failing
            # it now wouldn't stop anything.
            _log.exception("yoake breaker tripped (%s) but couldn't write the stop file", reason)
            return
        _log.warning("yoake breaker tripped: %s. Run `yoake resume` to continue.", reason)
