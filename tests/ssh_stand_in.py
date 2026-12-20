"""What tests that run a stand-in ssh share: OpenSSH's changed-host-key text and the script writer.

Imported by name (``from ssh_stand_in import ...``), as the tests import ``conftest``: pytest puts
this directory on ``sys.path`` for the test modules it collects here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["KEY_CHANGED", "write_program"]

#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)


def write_program(path: Path, body: str) -> Path:
    """Write an executable ``/bin/sh`` script that runs ``body``, standing in for a real program.

    Args:
        path: Where the script goes.
        body: The shell lines after the ``#!/bin/sh`` line; a line end is added after them.

    Returns:
        ``path``, now an executable script.
    """
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path
