"""Answers what is asked about the settings over the status socket, and changes one.

Finding kinds travel in the protocol's spelling (:func:`~.protocol.word`) both ways.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from ...application.change_settings import FixedType, SettingChangedError
from ...application.settings_store import SettingsProblem
from ...domain.changeable import CHANGEABLE, SettingType, ValueRefusedError, checked_value
from ...domain.errors import (
    SettingsFromNewerVersionError,
    SettingsNotStoredError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
)
from . import protocol as wire
from .protocol import ErrorCode, RefusedError, WhyFixed, word

if TYPE_CHECKING:
    from ...application.change_settings import FixedSetting, FixedValue, SettingsDesk, SettingState
    from ...domain.changeable import SettingValue

__all__ = ["SettingsAnswers"]

_log = logging.getLogger(__name__)

_NOT_STORED = (
    SettingsNotStoredError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
)
_PROBLEMS = {SettingsProblem.DAMAGED: "damaged", SettingsProblem.NEWER: "newer"}


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsAnswers:
    """Tells the settings, and changes them where the configuration lets callers do so.

    Attributes:
        desk: Holds the settings.
        may_change: ``[watchdog.api] change_settings``.
        notifiers: The names of the notifiers that are set up. Told and nothing more: a setting of
            another one is changed like any, and holds once that one is set up.
    """

    desk: SettingsDesk
    may_change: bool
    notifiers: tuple[str, ...]

    def all(self) -> wire.SettingsWire:
        """Every setting, the changeable ones first.

        Raises:
            OSError: The stored changes cannot be read.
        """
        stored = self.desk.store.read()
        why = self._why_fixed(stored.problem)
        return wire.SettingsWire(
            changeable=why is None,
            why_fixed=why,
            problem=None if stored.problem is None else _PROBLEMS[stored.problem],
            holds_from="next_pass",
            time_zone=self.desk.time_zone or None,
            notifiers=self.notifiers,
            settings=(
                *(_changeable(each, why) for each in self.desk.states(stored)),
                *(_fixed(each) for each in self.desk.fixed),
            ),
        )

    def change(self, request: wire.SetSettingRequest | wire.ResetSettingRequest) -> wire.SettingAnswerWire:
        """Change or reset one setting, and tell it as it stands then.

        Raises:
            RefusedError: Nothing was changed, and why.
        """
        if not self.may_change:
            raise RefusedError(ErrorCode.NOT_CHANGEABLE, "the configuration lets nobody change settings here")
        if request.id not in CHANGEABLE:
            raise self._no_such(request.id)
        value = None if isinstance(request, wire.ResetSettingRequest) else _checked(request.id, "value", request.value)
        expected = _checked(request.id, "expected", request.expected) if request.guarded else None
        try:
            state = self.desk.change(request.id, value, expected=expected)
        except SettingChangedError:
            refused = RefusedError(ErrorCode.CHANGED, "the setting has another value by now", field="expected")
        except SettingsFromNewerVersionError:
            refused = RefusedError(ErrorCode.NOT_CHANGEABLE, "a newer version of the watchdog stored the changes")
        except _NOT_STORED as error:
            # The caller learns that it failed; paths and users of this host are for its owner.
            _log.warning("Status socket: %s was not changed: %s", request.id, error)
            refused = RefusedError(ErrorCode.NOT_STORED, "the change was not stored; the watchdog's log says why")
        else:
            # Nobody logs in here, so the log is where the owner sees that a setting was changed.
            _log.info(
                "Status socket: %s is %s now%s", request.id, _told(state.value), "" if value is not None else " (reset)"
            )
            return wire.SettingAnswerWire(holds_from="next_pass", setting=_changeable(state, None))
        raise refused

    def _why_fixed(self, problem: SettingsProblem | None) -> WhyFixed | None:
        if not self.may_change:
            return WhyFixed.SWITCHED_OFF
        # A damaged file is no reason: the next change replaces it.
        return WhyFixed.NEWER_VERSION if problem is SettingsProblem.NEWER else None

    def _no_such(self, setting_id: str) -> RefusedError:
        if any(each.setting_id == setting_id for each in self.desk.fixed):
            return RefusedError(ErrorCode.NOT_CHANGEABLE, "only the configuration sets this one", field="id")
        return RefusedError(ErrorCode.BAD_VALUE, "there is no such setting", field="id")


def _checked(setting_id: str, field: str, sent: object) -> SettingValue:
    try:
        return checked_value(setting_id, _from_words(setting_id, sent))
    except ValueRefusedError:
        refused = RefusedError(ErrorCode.BAD_VALUE, f"{field} is not allowed for this setting", field=field)
    raise refused


def _from_words(setting_id: str, sent: object) -> object:
    if not isinstance(sent, list):
        return sent
    spelled = {word(each): each for each in CHANGEABLE[setting_id].allowed}
    return tuple(spelled.get(each) if isinstance(each, str) else None for each in cast("list[object]", sent))


def _told(value: SettingValue) -> str:
    return value if isinstance(value, str) else ", ".join(value) or "empty"


def _changeable(state: SettingState, why: WhyFixed | None) -> wire.SettingWire:
    kind = state.setting.type
    kinds = kind is SettingType.FINDING_KINDS
    return wire.SettingWire(
        id=state.setting_id,
        type=kind.value,
        allowed=None if kind is SettingType.TIME_OF_DAY else _words(state.setting.allowed),
        value=_words(state.value) if kinds else state.value,
        configured=_words(state.configured) if kinds else state.configured,
        default=_words(state.default) if kinds else state.default,
        source="changed" if state.changed else "configuration",
        changeable=why is None,
        why_fixed=why,
    )


def _fixed(setting: FixedSetting) -> wire.SettingWire:
    kinds = setting.type is FixedType.FINDING_KINDS
    value, default = (_words(each) if kinds else each for each in (setting.value, setting.default))
    return wire.SettingWire(
        id=setting.setting_id,
        type=setting.type.value,
        allowed=None,
        value=value,
        configured=value,
        default=default,
        source="configuration",
        changeable=False,
        why_fixed=WhyFixed.FILE_ONLY,
    )


def _words(value: FixedValue) -> tuple[str, ...]:
    return tuple(word(each) for each in value) if isinstance(value, tuple) else ()
