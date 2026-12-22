"""Take control characters out of a log record before lib_log_rich reads the record.

A speaker, the AfterTouch service or a mail relay is a network peer, and its text ends up in log
messages and fields: a newline in it forges a log line of its own, an ESC sequence recolours or
rewrites the terminal that shows the log, and a bidi override shows a name as something it is not.
lib_log_rich writes such text to the console as it is.

A traceback field (its name ends in :data:`TRACEBACK_SUFFIX`) keeps its line breaks, which are what
makes it readable, and loses every other control character.

Contents:
    * :data:`TRACEBACK_SUFFIX` - what the name of a field holding a traceback ends in.
    * :func:`one_line` - a text without any control character.
    * :func:`many_lines` - a text without any control character but its line breaks.
    * :class:`ControlCharacterFilter` - the handler filter that applies them.

What it does not reach is what :mod:`.record_text` lists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...domain.text import strip_control_characters
from .record_text import RecordTextFilter

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["TRACEBACK_SUFFIX", "ControlCharacterFilter", "many_lines", "one_line"]

#: Every field that holds a traceback is named so, as in ``pass_traceback``.
TRACEBACK_SUFFIX: Final = "_traceback"


def one_line(text: str) -> str:
    """``text`` without control characters; the same object when it has none.

    Examples:
        >>> one_line("Kitchen\\x1b[31m\\nforged")
        'Kitchen[31mforged'
    """
    # Every character that is removed is unprintable, so most texts are done after one check.
    if text.isprintable():
        return text
    cleaned = strip_control_characters(text)
    return text if cleaned == text else cleaned


def many_lines(text: str) -> str:
    """``text`` without control characters other than its line breaks; the same object when it has none.

    Examples:
        >>> many_lines("first\\r\\nsec\\x1bond\\n")
        'first\\nsecond\\n'
    """
    cleaned = "\n".join(one_line(line) for line in text.split("\n"))
    return text if cleaned == text else cleaned


class ControlCharacterFilter(RecordTextFilter):
    """Hands the handler a copy of a record that holds control characters, without them.

    Examples:
        >>> import logging
        >>> record = logging.makeLogRecord({"msg": "read %s", "args": ("Kitchen\\nERROR forged",)})
        >>> ControlCharacterFilter().filter(record).getMessage()
        'read KitchenERROR forged'
    """

    def change_for(self, field: str | None) -> Callable[[str], str]:
        """:func:`many_lines` for a traceback field, :func:`one_line` for the message and every other field."""
        return many_lines if field is not None and field.endswith(TRACEBACK_SUFFIX) else one_line
