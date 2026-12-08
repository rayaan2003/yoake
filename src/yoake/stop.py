"""The kill switch: while the stop file exists, every tool call yoake
guards on this machine is blocked.

It's a file rather than state in one process so that `yoake stop` reaches
every agent and MCP proxy at once, and a stop survives restarts.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def stop_file() -> Path:
    """$YOAKE_STOP_FILE, or ~/.yoake/STOP."""
    override = os.environ.get("YOAKE_STOP_FILE")
    return Path(override) if override else Path.home() / ".yoake" / "STOP"


@dataclass(frozen=True)
class Stop:
    reason: str
    # "yoake stop" or "breaker".
    by: str
    at: float

    def describe(self) -> str:
        reason = f": {self.reason}" if self.reason else ""
        if not self.at:
            return f"stopped{reason} ({self.by})"
        when = datetime.fromtimestamp(self.at).strftime("%b %d %H:%M")
        return f"stopped{reason} ({self.by}, {when})"


def current_stop() -> Stop | None:
    """The stop in force, or None if tool calls may run."""
    path = stop_file()
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        # Fail closed: a stop file that exists but can't be read still stops.
        return Stop("", f"unreadable {path}", 0.0)
    try:
        data = json.loads(text)
        return Stop(str(data["reason"]), str(data["by"]), float(data["at"]))
    except (ValueError, KeyError, TypeError):
        # Someone may `touch ~/.yoake/STOP` by hand; that stops too.
        return Stop("", str(path), 0.0)


def stop(reason: str, by: str, at: float) -> Stop:
    path = stop_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"reason": reason, "by": by, "at": at}
    # Written whole, then renamed into place, so a reader never sees half a
    # file. A half-written one would still stop, but with no reason.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)
    return Stop(reason, by, at)


def resume() -> Stop | None:
    """Remove the stop; returns the one that was in force, if any."""
    previous = current_stop()
    try:
        stop_file().unlink()
    except FileNotFoundError:
        return None
    return previous
