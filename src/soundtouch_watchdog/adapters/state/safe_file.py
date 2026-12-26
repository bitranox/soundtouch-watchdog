"""One file replaced in one step: written beside itself, synced, then renamed over the old one."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["MKSTEMP_RANDOM", "AtomicFile", "fsync_directory"]

_TEMPORARY_SUFFIX = ".tmp"
#: What ``tempfile.mkstemp`` puts between the prefix and the suffix (a regular expression): a
#: sweep matches its own names by it, never a file someone else made.
MKSTEMP_RANDOM = "[a-z0-9_]+"


class AtomicFile:
    """Replaces the file at ``path``; the caller holds the lock that keeps other writers out.

    Args:
        path: The file.
        replace: Swaps the written temporary file in.
        fsync: Makes the written file durable; a full disk is met here at the latest.
    """

    def __init__(self, path: Path, *, replace: Callable[[str, Path], None], fsync: Callable[[int], None]) -> None:
        """Keep the path and the collaborators; nothing is touched on disk."""
        self._path = path
        self._replace = replace
        self._fsync = fsync
        self._prefix = f".{path.name}."
        self._name = re.compile(re.escape(self._prefix) + MKSTEMP_RANDOM + re.escape(_TEMPORARY_SUFFIX))

    def swap_in(self, data: bytes) -> None:
        """Put ``data`` in place of the file; a failure leaves the old file and no temporary one.

        The directory entry is not durable before :func:`fsync_directory`.
        """
        # mkstemp creates the file 0o600 in the file's own directory, so the replace is a rename.
        handle, temporary = tempfile.mkstemp(dir=self._path.parent, prefix=self._prefix, suffix=_TEMPORARY_SUFFIX)
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
                file.flush()
                self._fsync(file.fileno())
            replace = self._replace
            replace(temporary, self._path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def sweep(self) -> None:
        """Remove what a hard exit left in the middle of a swap: this file's own temporary names only."""
        for entry in self._path.parent.iterdir():
            if self._name.fullmatch(entry.name) and entry.is_file():
                entry.unlink(missing_ok=True)


def fsync_directory(directory: Path) -> None:
    """Make a rename in ``directory`` durable."""
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)
