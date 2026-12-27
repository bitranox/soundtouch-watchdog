"""The settings that can be changed while the watchdog runs, and what each of them accepts.

The list is closed. Who may change one of these needs no login on a page that offers it, so nothing
that names a recipient, holds a password, moves the service or acts on a speaker belongs here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, cast

from .findings import FindingKind
from .message_part import MessageLevel, MessagePart
from .spoken import Language

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "CHANGEABLE",
    "ChangeableSetting",
    "SettingType",
    "SettingValue",
    "UnknownSettingError",
    "ValueRefusedError",
    "checked_value",
    "is_time_of_day",
]

#: A checked value: a word or a time, or the words of a list.
type SettingValue = str | tuple[str, ...]

_TIME_OF_DAY: Final = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


class SettingType(StrEnum):
    """What a setting's value is."""

    LEVEL = "level"
    FINDING_KINDS = "finding_kinds"
    TIME_OF_DAY = "time_of_day"
    LANGUAGE = "language"


class UnknownSettingError(Exception):
    """No setting that can be changed has this id."""


class ValueRefusedError(Exception):
    """The setting does not accept this value; the message says what it accepts and never quotes the value."""


@dataclass(frozen=True, slots=True)
class ChangeableSetting:
    """One setting that can be changed.

    Attributes:
        type: What its value is.
        allowed: Every word it accepts; empty for a time of day.
    """

    type: SettingType
    allowed: tuple[str, ...] = ()


_LEVEL = ChangeableSetting(SettingType.LEVEL, tuple(level.value for level in MessageLevel))
_LANGUAGE = ChangeableSetting(SettingType.LANGUAGE, tuple(language.value for language in Language))
_KINDS = ChangeableSetting(SettingType.FINDING_KINDS, tuple(kind.value for kind in FindingKind if kind.alerts))


def _changeable() -> dict[str, ChangeableSetting]:
    found: dict[str, ChangeableSetting] = {}
    for notifier in ("email", "ntfy"):
        found |= {f"messages.{notifier}.{part.value}": _LEVEL for part in MessagePart}
        found[f"messages.{notifier}.muted_kinds"] = _KINDS
    found["messages.updates"] = _LEVEL
    found["messages.language"] = _LANGUAGE
    found["wifi.report_at"] = ChangeableSetting(SettingType.TIME_OF_DAY)
    return found


#: Every setting that can be changed, by its id: its key below ``[watchdog]`` in the configuration.
CHANGEABLE: Final[Mapping[str, ChangeableSetting]] = MappingProxyType(_changeable())


def is_time_of_day(text: str) -> bool:
    """Whether ``text`` is a time of day as ``HH:MM``, 00:00 to 23:59.

    Examples:
        >>> is_time_of_day("07:00"), is_time_of_day("24:00")
        (True, False)
    """
    return _TIME_OF_DAY.fullmatch(text) is not None


def checked_value(setting_id: str, value: object) -> SettingValue:
    """The value a setting takes on, from what a caller sent.

    Args:
        setting_id: The setting.
        value: What was sent, of any type.

    Returns:
        The value; the kinds of a list each once and in one order, so equal lists compare equal.

    Raises:
        UnknownSettingError: No setting that can be changed has this id.
        ValueRefusedError: The setting does not accept the value.

    Examples:
        >>> checked_value("messages.email.start", "never")
        'never'
    """
    setting = CHANGEABLE.get(setting_id)
    if setting is None:
        raise UnknownSettingError
    match setting.type:
        case SettingType.LEVEL | SettingType.LANGUAGE:
            if isinstance(value, str) and value in setting.allowed:
                return value
            raise ValueRefusedError(f"must be one of {', '.join(setting.allowed)}")
        case SettingType.FINDING_KINDS:
            # A tuple is what this gives back, so a checked value can be checked again.
            named = cast("Sequence[object]", value) if isinstance(value, (list, tuple)) else None
            if named is not None and all(isinstance(each, str) and each in setting.allowed for each in named):
                return tuple(kind for kind in setting.allowed if kind in named)
            raise ValueRefusedError(f"must be a list of kinds that alert: {', '.join(setting.allowed)}")
        case SettingType.TIME_OF_DAY:
            if isinstance(value, str) and is_time_of_day(value):
                return value
            raise ValueRefusedError('must be a time of day as "HH:MM", 00:00 to 23:59')
