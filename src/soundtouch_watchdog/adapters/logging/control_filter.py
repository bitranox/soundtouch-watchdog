"""Take control characters out of a log record before lib_log_rich reads the record.

A speaker, the AfterTouch service or a mail relay is a network peer, and its text ends up in log
messages and fields: a newline in it forges a log line of its own, an ESC sequence recolours or
rewrites the terminal that shows the log, and a bidi override shows a name as something it is not.
lib_log_rich writes such text to the console as it is.

The work is done by two filters, because a server can also split a secret it echoes. The first takes
out every character that shows as nothing; what is left are line breaks and tabs, which stand between
words. The secret filter then looks past those, and only after it does the second filter make one
space of every run of them, so that the words stay apart on the one line.

A traceback field (its name ends in :data:`TRACEBACK_SUFFIX`) keeps its line breaks, which are what
makes it readable.

Contents:
    * :data:`TRACEBACK_SUFFIX` - what the name of a field holding a traceback ends in.
    * :data:`BREAK` - the pattern of one line break or tab.
    * :func:`without_invisible` - a text without the control characters that are no break.
    * :func:`without_breaks` - a text with its breaks taken out, its words joined.
    * :func:`one_line`, :func:`many_lines` - a text with spaces for its breaks, or for all but the line feeds.
    * :class:`ControlCharacterFilter`, :class:`LineBreakFilter` - the first and the second filter.

What they do not reach is what :mod:`.record_text` lists.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from ...domain.text import strip_control_characters
from .record_text import RecordTextFilter

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "BREAK",
    "TRACEBACK_SUFFIX",
    "ControlCharacterFilter",
    "LineBreakFilter",
    "many_lines",
    "one_line",
    "without_breaks",
    "without_invisible",
]

#: Every field that holds a traceback is named so, as in ``pass_traceback``.
TRACEBACK_SUFFIX: Final = "_traceback"

#: A tab, or any character ``str.splitlines`` ends a line at.
_BREAK_CHARACTERS: Final = r"\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029"
BREAK: Final = f"[{_BREAK_CHARACTERS}]"
_BREAKS: Final = re.compile(f"[{_BREAK_CHARACTERS}]+")
_BETWEEN_BREAKS: Final = re.compile(f"[^{_BREAK_CHARACTERS}]+")


def without_invisible(text: str) -> str:
    """``text`` without its control characters but the breaks; the same object when it has none.

    Examples:
        >>> without_invisible("Kitchen\\x1b[31m\\nforged")
        'Kitchen[31m\\nforged'
    """
    # Every character that is removed is unprintable, so most texts are done after one check.
    if text.isprintable():
        return text
    kept = _BETWEEN_BREAKS.sub(lambda part: strip_control_characters(part[0]), text)
    return text if kept == text else kept


def without_breaks(text: str) -> str:
    """``text`` with its breaks taken out.

    Examples:
        >>> without_breaks("fake-\\n\\ttoken")
        'fake-token'
    """
    return text if text.isprintable() else _BREAKS.sub("", text)


def one_line(text: str) -> str:
    """``text`` with one space for every run of breaks; the same object when it has none.

    Examples:
        >>> one_line("2 errors for M\\r\\n\\tInput")
        '2 errors for M Input'
    """
    return _BREAKS.sub(" ", text) if _BREAKS.search(text) else text


def many_lines(text: str) -> str:
    """:func:`one_line` for each line of ``text``; the same object when nothing but line feeds breaks it.

    Examples:
        >>> many_lines("first\\r\\nsec\\tond\\n")
        'first\\nsec ond\\n'
    """
    changed = "\n".join(one_line(line) for line in text.replace("\r\n", "\n").split("\n"))
    return text if changed == text else changed


class ControlCharacterFilter(RecordTextFilter):
    """Hands the handler a copy of a record that holds control characters, with only its breaks left.

    Examples:
        >>> import logging
        >>> record = logging.makeLogRecord({"msg": "read %s", "args": ("Kitchen\\x1b[31m\\n",)})
        >>> ControlCharacterFilter().filter(record).getMessage()
        'read Kitchen[31m\\n'
    """

    def change_for(self, field: str | None) -> Callable[[str], str]:
        """:func:`without_invisible` for the message and every field."""
        del field
        return without_invisible


class LineBreakFilter(RecordTextFilter):
    """Hands the handler a copy of a record that holds line breaks or tabs, with spaces for them.

    Examples:
        >>> import logging
        >>> record = logging.makeLogRecord({"msg": "read %s", "args": ("Kitchen\\nERROR forged",)})
        >>> LineBreakFilter().filter(record).getMessage()
        'read Kitchen ERROR forged'
    """

    def change_for(self, field: str | None) -> Callable[[str], str]:
        """:func:`many_lines` for a traceback field, :func:`one_line` for the message and every other field."""
        return many_lines if field is not None and field.endswith(TRACEBACK_SUFFIX) else one_line
