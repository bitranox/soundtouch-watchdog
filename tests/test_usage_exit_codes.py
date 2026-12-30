"""The exit-code table in docs/usage.md names every code the CLI can exit with, and no other.

Scripts and service managers act on these numbers, and docs/usage.md is where an operator looks
them up, so a code added to or removed from ``ExitCode`` without the table following would send them to
the wrong conclusion.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.cli.exit_codes import ExitCode

_USAGE = Path(__file__).parent.parent / "docs" / "usage.md"
_HEADING = "\n## Exit codes\n"
_ROW = re.compile(r"\|\s*([0-9]+)\s*\|\s*`([A-Z_]+)`\s*\|")


def _documented_codes() -> dict[int, str]:
    """Each ``| code | `NAME` |`` row of the docs/usage.md section headed ``## Exit codes``."""
    text = _USAGE.read_text(encoding="utf-8")
    assert text.count(_HEADING) == 1, f"docs/usage.md must hold exactly one {_HEADING!r} section"
    section = text.split(_HEADING, 1)[1].split("\n#", 1)[0]
    rows: dict[int, str] = {}
    for line in section.splitlines():
        match = _ROW.match(line)
        if match:
            rows[int(match.group(1))] = match.group(2)
    return rows


@pytest.mark.os_agnostic
def test_the_usage_page_exit_code_table_matches_the_exit_code_enum() -> None:
    documented = _documented_codes()

    assert documented, "the exit-code table has no rows; this guard would pass vacuously"
    assert documented == {int(member): member.name for member in ExitCode}
