"""Change the text inside a log record before lib_log_rich reads the record.

Contents:
    * :data:`UNSEARCHED` - what stands in for a field that could not be searched.
    * :data:`MAX_VALUES` - how many values one field may hold and still be searched.
    * :class:`RecordTextFilter` - a handler filter that rewrites the message and the extra fields.

Limits:
    * The name of a field is not changed: the code that logs chose it, and journal queries and the
      operator's patterns select by it.
    * Only text is searched. A field holding another kind of object is passed on as it is, and so
      is ``exc_info``, which lib_log_rich renders itself: log a traceback as a text field.
    * Fields bound with ``lib_log_rich.runtime.bind`` are added after the filter ran.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["MAX_VALUES", "UNSEARCHED", "RecordTextFilter"]

#: What a field shows that could not be searched: whether it holds a secret is unknown.
UNSEARCHED: Final = "***"

#: The most values one field is searched for, nested ones included. A list that holds another one
#: several times, and so on down, has few objects and more values than any log line could show.
MAX_VALUES: Final = 10_000

#: The fields every record has. The others are the ones a caller passed as ``extra``.
_STANDARD_FIELDS: Final = frozenset(logging.makeLogRecord({}).__dict__)


class RecordTextFilter(logging.Filter, ABC):
    """Hands the handler a copy of a record whose text a subclass changed.

    The record itself is left as it was logged, because every other handler gets the same object. A
    record nothing is changed in is passed on as it is.
    """

    @abstractmethod
    def change_for(self, field: str | None) -> Callable[[str], str]:
        """What to put each text of ``field`` through; ``None`` is the message.

        The function returns the very same object for a text it leaves as it is.
        """

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        """The record to handle in place of ``record``; never a refusal, and it never raises.

        A record whose message does not render keeps its template and arguments apart, each changed on
        its own, so it still fails where it would have failed without the filter.
        """
        changes = self._message_changes(record)
        extras: dict[str, object] = {
            name: value for name, value in record.__dict__.items() if name not in _STANDARD_FIELDS
        }
        changed_extras = {name: _changed_field(value, self.change_for(name)) for name, value in extras.items()}
        if not changes and _same_items(extras, changed_extras):
            return record
        standard = {name: value for name, value in record.__dict__.items() if name in _STANDARD_FIELDS}
        return logging.makeLogRecord({**standard, **changes, **changed_extras})

    def _message_changes(self, record: logging.LogRecord) -> dict[str, object]:
        """The changed message as record fields; empty when the message stays as it is."""
        change = self.change_for(None)
        try:
            message = record.getMessage()
        except Exception:
            # Both can still be shown beside the formatting failure.
            msg, args = _changed_field(record.msg, change), _changed_field(record.args, change)
            return {} if msg is record.msg and args is record.args else {"msg": msg, "args": args}
        changed = change(message)
        return {} if changed is message else {"msg": changed, "args": ()}


class _TooManyValuesError(Exception):
    """A field holds more than :data:`MAX_VALUES` values."""


def _changed_field(value: object, change: Callable[[str], str]) -> object:
    """``value`` changed at any depth, or :data:`UNSEARCHED` for a value that cannot be searched."""
    try:
        return _Walk(change).changed(value)
    except Exception:
        # Too many values, a list holding itself, or a mapping changed by another thread meanwhile:
        # the filter may not raise into the code that logs, nor pass on what it did not search.
        return UNSEARCHED


class _Walk:
    """One walk through one field, which ends once it met :data:`MAX_VALUES` values."""

    def __init__(self, change: Callable[[str], str]) -> None:
        self._change = change
        self._left = MAX_VALUES

    def changed(self, value: object) -> object:
        """``value`` with the text inside it changed; the same object when nothing was."""
        self._left -= 1
        if self._left < 0:
            raise _TooManyValuesError
        if isinstance(value, str):
            return self._change(value)
        if isinstance(value, Mapping):
            items = dict(cast("Mapping[object, object]", value))
            changed = {self.changed(key): self.changed(item) for key, item in items.items()}
            return cast("object", value) if _same_items(items, changed) else changed
        for kind in (list, tuple, set, frozenset):
            if isinstance(value, kind):
                return self._changed_members(cast("list[object]", value), kind)
        return value

    def _changed_members(self, value: list[object], kind: type) -> object:
        members = list(value)
        changed = [self.changed(member) for member in members]
        if all(new is old for new, old in zip(changed, members, strict=True)):
            return value
        return cast("Callable[[list[object]], object]", kind)(changed)


def _same_items[Key](before: Mapping[Key, object], after: Mapping[Key, object]) -> bool:
    """Whether every key and value is still the object it was."""
    return len(before) == len(after) and all(
        old_key is new_key and old is new
        for (old_key, old), (new_key, new) in zip(before.items(), after.items(), strict=True)
    )
