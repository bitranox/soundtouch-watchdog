"""Prove whether this user may write the state, without writing the state.

``os.access`` is not the proof: it answers from the mode bits and ignores ACLs, a read-only mount
and a security module's policy. So each right is exercised. Every save creates its temporary file
in the state directory, so a file is created there under a name no save and no sweep ever uses
(``.<state file>.self-check.<random>.probe``) and removed at once. The state file is opened for
writing and closed without a byte written, which leaves its contents and its modification time as
they were. A save replaces the state file through the directory, so a read-only state file does
not stop ``serve`` from saving: only the directory's right is a problem when it is missing.

A probe file that cannot be removed is named in the answer, never raised. The next probe removes
such leftovers before it makes its own, and names any it still cannot remove; it counts a probe
file as left over only once it is older than :data:`LEFTOVER_PROBE_AGE_S`, so two self-checks
running at once never remove, or report, each other's live probe. ``serve`` never removes them.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from soundtouch_watchdog.application.self_check import StateAccess

from .safe_file import MKSTEMP_RANDOM

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["LEFTOVER_PROBE_AGE_S", "ProbeSeams", "probe_state_access"]

#: A probe file younger than this may be another self-check's, still between its creation and its
#: removal: it is neither removed nor reported. A run holds its probe file for well under a second.
#: A minute is far past that, and a real leftover, an empty file, costs nothing for waiting that long.
LEFTOVER_PROBE_AGE_S = 60.0

_PROBE_INFIX = ".self-check."
_PROBE_SUFFIX = ".probe"


def _removed(path: Path) -> None:
    path.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeSeams:
    """Where the probe meets the operating system in a way a test substitutes.

    Attributes:
        remove: Removes a probe file; a test injects one that is refused.
        now: The wall clock a probe file's age is judged by (epoch seconds, as its mtime).
    """

    remove: Callable[[Path], None] = _removed
    now: Callable[[], float] = time.time


def probe_state_access(path: Path, *, seams: ProbeSeams | None = None) -> StateAccess:
    """Whether this user may create files in the state directory and write the state file.

    Args:
        path: The state file; it and its directory exist (the caller's snapshot said so).
        seams: The removal and the wall clock; the real ones when ``None``.

    Returns:
        What could be done, and every probe file left behind; a refusal is ``False``, never an
        exception.
    """
    chosen = seams if seams is not None else ProbeSeams()
    left = _remove_leftovers(path, seams=chosen)
    created, own = _can_create_in(path, remove=chosen.remove)
    return StateAccess(
        directory_writable=created,
        file_writable=_can_open_for_writing(path),
        leftover_probes=(*left, *own),
    )


def _remove_leftovers(path: Path, *, seams: ProbeSeams) -> tuple[Path, ...]:
    # Only this probe's own name: anything else in the directory is not ours to remove.
    name = re.compile(re.escape(f".{path.name}{_PROBE_INFIX}") + MKSTEMP_RANDOM + re.escape(_PROBE_SUFFIX))
    before = seams.now() - LEFTOVER_PROBE_AGE_S
    try:
        found = [entry for entry in path.parent.iterdir() if name.fullmatch(entry.name) and _made_before(entry, before)]
    except OSError:
        return ()
    return tuple(entry for entry in sorted(found) if not _removed_or_refused(entry, remove=seams.remove))


def _made_before(probe: Path, moment: float) -> bool:
    # A probe file gone in the meantime was its own run's, removed as it should be.
    try:
        return probe.stat().st_mtime < moment
    except OSError:
        return False


def _removed_or_refused(probe: Path, *, remove: Callable[[Path], None]) -> bool:
    try:
        remove(probe)
    except OSError:
        return False
    return True


def _can_create_in(path: Path, *, remove: Callable[[Path], None]) -> tuple[bool, tuple[Path, ...]]:
    try:
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}{_PROBE_INFIX}", suffix=_PROBE_SUFFIX)
    except OSError:
        return False, ()
    os.close(handle)
    probe = Path(name)
    return True, () if _removed_or_refused(probe, remove=remove) else (probe,)


def _can_open_for_writing(path: Path) -> bool:
    try:
        # r+b neither truncates nor creates, and nothing is written.
        with path.open("r+b"):
            pass
    except OSError:
        return False
    return True
