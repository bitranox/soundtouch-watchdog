"""Every passage INSTALL.md presents as quoted from a command's ``--help`` must still be one.

INSTALL.md once called its install-service exit-codes blockquote "verbatim" after the code's own
text had moved on, and no test tied the two together, which is why the drift went unnoticed. This
file finds a claimed quote by the two phrases INSTALL.md introduces one with: "verbatim" and "in
the help's words" (a quote introduced the second way was once missed by a count of the first). A
quote introduced with any other phrase is NOT found. It counts both phrases in INSTALL.md (so a
new claim added later without a matching assertion here fails the count check) and checks each
claimed passage against the real CLI's own ``--help`` output through
:class:`click.testing.CliRunner`, never against the docstring source.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from click.testing import CliRunner

from soundtouch_watchdog.adapters.cli.commands.install_service import cli_install_service
from soundtouch_watchdog.adapters.cli.commands.self_check import cli_self_check

if TYPE_CHECKING:
    import click

_ROOT = Path(__file__).resolve().parent.parent
_INSTALL_PATH = _ROOT / "INSTALL.md"

#: Matches a short span of prose following the word "verbatim" up to the quoted sentence it
#: introduces, tolerating the markdown line wraps inside both (re.DOTALL).
_INLINE_QUOTE = re.compile(r"verbatim[^\"]{0,80}\"([^\"]+)\"", re.DOTALL)

#: Matches a "... verbatim:" marker followed by a blank line and a Markdown blockquote.
_BLOCKQUOTE_AFTER_VERBATIM = re.compile(r"verbatim:\n\n((?:> .*\n)+)")

#: Matches a span of prose following "help's words" up to the quoted sentence it introduces: a
#: second phrasing INSTALL.md uses to present text as taken word for word from a command's help,
#: which the "verbatim"-keyed count and pattern above do not cover.
_INLINE_QUOTE_AFTER_HELPS_WORDS = re.compile(r"help's words[^\"]{0,80}\"([^\"]+)\"", re.DOTALL)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def _blockquote_text(block: str) -> str:
    lines = [line[2:] for line in block.splitlines()]
    return _normalize(" ".join(lines))


def _help_text(command: click.Command) -> str:
    result = CliRunner().invoke(command, ["--help"])
    assert result.exit_code == 0, result.output
    return result.output


def _paragraph_from(help_text: str, starts_with: str) -> str:
    """The run of non-blank lines in rendered ``--help`` output beginning with ``starts_with``."""
    lines = [line.strip() for line in help_text.splitlines()]
    start = next(i for i, line in enumerate(lines) if line.startswith(starts_with))
    end = next(i for i in range(start, len(lines)) if lines[i] == "")
    return _normalize(" ".join(lines[start:end]))


def test_install_md_has_exactly_the_claimed_help_quotes_this_file_checks() -> None:
    """A new "verbatim" or "help's words" claim added to INSTALL.md must grow the matching count
    and gain its own assertion below, or this guard fails before the stale text it would protect
    against ever ships."""
    text = _INSTALL_PATH.read_text(encoding="utf-8")

    assert text.count("verbatim") == 4
    assert text.count("help's words") == 1


def test_install_service_exit_codes_quote_matches_the_real_help_text() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    marker = text.index("its exit codes, verbatim:")
    block = _BLOCKQUOTE_AFTER_VERBATIM.search(text, marker)
    assert block is not None
    documented = _blockquote_text(block.group(1))

    real = _paragraph_from(_help_text(cli_install_service), "Exit codes:")

    assert documented == real


def test_self_check_exit_codes_quote_matches_the_real_help_text() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    marker = text.index("`self-check --help`, verbatim:")
    block = _BLOCKQUOTE_AFTER_VERBATIM.search(text, marker)
    assert block is not None
    documented = _blockquote_text(block.group(1))

    real = _paragraph_from(_help_text(cli_self_check), "Exit codes:")

    assert documented == real


def test_install_service_stop_timeout_quote_is_in_the_real_help_text() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    marker = text.index("`install-service --help`, verbatim (joined from its wrapped lines):")
    quote = _INLINE_QUOTE.search(text, marker)
    assert quote is not None
    documented = _normalize(quote.group(1))

    real = _normalize(_help_text(cli_install_service))

    assert documented in real


def test_install_service_history_clearing_quote_is_in_the_real_help_text() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    marker = text.index("verbatim from `install-service --help` (joined")
    quote = _INLINE_QUOTE.search(text, marker)
    assert quote is not None
    documented = _normalize(quote.group(1))

    real = _normalize(_help_text(cli_install_service))

    assert documented in real


def test_install_service_wait_option_quote_is_in_the_real_help_text() -> None:
    text = _INSTALL_PATH.read_text(encoding="utf-8")
    marker = text.index("in the help's words,")
    quote = _INLINE_QUOTE_AFTER_HELPS_WORDS.search(text, marker)
    assert quote is not None
    documented = _normalize(quote.group(1))

    real = _normalize(_help_text(cli_install_service))

    assert documented in real
