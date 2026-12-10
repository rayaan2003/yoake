"""An exclusive lock on a file, held across processes."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


@contextmanager
def locked_file(path: Path) -> Iterator[BinaryIO]:
    """Open `path` for reading and writing, creating it if needed, and hold
    an exclusive lock on it until the block ends. Other processes calling
    this on the same path wait their turn."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            # Retries for about 10 seconds, then raises OSError.
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield f
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield f
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
