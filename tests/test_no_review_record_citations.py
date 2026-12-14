"""No tracked test or source file cites a review record that is not in the repository.

The review files of the build (reviews, re-reviews, the list of items carried forward, the
decision log, the scratch directory they live in) are git-ignored: a citation of one dangles for
every reader of the public repository. So does a code those records define: an owner decision's
number, a review finding's code (a Minor's M-number, a nit's N-number, a re-review's R-number, a
finding by its rank) or a fix round. A test or a docstring states its reason inline instead. The
milestones (M1 to M4), the checkpoints (C1 to C3) and the plan's numbered decisions and tasks are
named in the tracked plans, so naming them is no citation. The patterns are assembled from
fragments, so this file's own text never matches its scan.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.systemd import run_command

_ROOT = Path(__file__).resolve().parent.parent
#: The names a citation of a git-ignored review record takes.
_RECORD = re.compile(
    "|".join(
        (
            "review" + r"-merge-[0-9a-f]{7}",
            r"task-\d+[a-z]?-" + r"(?:re)?review",
            "rere" + "view",
            "carry" + "-forward",
            "EXECUTION" + "-USER-REVIEW",
            r"\.bitranox" + r"[/\\]sdd",
            # An owner decision's number, and a re-review's finding code.
            r"\bO" + r"D-\d+",
            r"\bR" + r"\d-\d+\b",
            # A finding code leading a comment (a nit, a Minor, an Important), or standing alone in
            # parentheses, or naming the review it came from.
            r"#:?\s*[MNI]" + r"\d+(?::|'s\b)",
            r"\([MNI]" + r"\d+\)",
            r"\b(?:review|core|install) [MNI]" + r"\d+\b",
            # A finding by its rank, and the fix round that took it.
            r"\b(?:Critical|Important|Minors?) " + r"\d+\b",
            "fix " + r"round \d+",
        )
    )
)


def _citations(text: str) -> list[str]:
    return [match.group(0) for match in _RECORD.finditer(text)]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("text", "cites"),
    [
        ("I1 (" + "review-merge-" + "006bc0d.md)", True),
        ("task-17b-" + "rere" + "view-3.md N1", True),
        ("see carry" + "-forward.md", True),
        ("logged in EXECUTION" + "-USER-REVIEW.md", True),
        (".bitranox" + "/sdd/build.py", True),
        ("a code review found it; the merge was reviewed", False),
        ("follows the unit name (O" + "D-1)", True),
        ("# N" + "3: the message still names the type", True),
        ("# M" + "8's window: a directory", True),
        ("read only after restart returns (M" + "1): the old", True),
        ("in that loop (review M" + "3)", True),
        ("the case R" + "2-1 found", True),
        ("(fix round " + "2, review Minor " + "1)", True),
        ("(review Important " + "2)", True),
        ("the M1 ``FakeSite``, and M3's repair before its quiet wait", False),
        ("plan decision 8; C1 decision 6; Task 15a's choice", False),
        ("3 minor findings, 2 important ones", False),
    ],
)
def test_the_scan_finds_a_planted_citation_and_passes_plain_prose(text: str, cites: bool) -> None:
    assert bool(_citations(text)) is cites


@pytest.mark.os_agnostic
def test_no_tracked_test_or_source_file_cites_a_git_ignored_review_record() -> None:
    git = shutil.which("git")
    if git is None or not (_ROOT / ".git").exists():
        pytest.skip("not a git checkout with git installed")
    listing = run_command([git, "-C", str(_ROOT), "ls-files", "-z", "--", "tests", "src"], timeout_s=120)
    assert listing.returncode == 0, listing.stderr
    tracked = [name for name in listing.stdout.split("\0") if name]
    assert len(tracked) > 50, "git ls-files listed too little; this guard would pass vacuously"

    found: dict[str, list[str]] = {}
    for relative in tracked:
        try:
            text = (_ROOT / relative).read_text(encoding="utf-8")
        except UnicodeDecodeError, OSError:
            continue
        cited = _citations(text)
        if cited:
            found[relative] = cited
    assert found == {}
