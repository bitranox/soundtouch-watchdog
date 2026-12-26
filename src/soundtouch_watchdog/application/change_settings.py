"""Telling and changing the settings that can be changed at run time, for every way in."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from ..domain.changeable import CHANGEABLE, checked_value

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..domain.changeable import ChangeableSetting, SettingValue
    from .settings_store import SettingsStore, StoredSettings

__all__ = [
    "FixedSetting",
    "FixedType",
    "FixedValue",
    "SettingChangedError",
    "SettingState",
    "SettingsDesk",
    "change_setting",
    "setting_states",
]


FixedValue = bool | int | str | tuple[str, ...]


class FixedType(StrEnum):
    """What the value of a setting is that only the configuration sets."""

    BOOLEAN = "boolean"
    INTEGER = "integer"
    TEXT = "text"
    FINDING_KINDS = "finding_kinds"
    #: The value says only whether there is one.
    HIDDEN = "secret"


@dataclass(frozen=True, slots=True, kw_only=True)
class FixedSetting:
    """One setting that is shown and cannot be changed at run time.

    Attributes:
        setting_id: Its key below ``[watchdog]`` in the configuration.
        type: What its value is.
        value: What it is.
        default: What it is where the configuration says nothing.
    """

    setting_id: str
    type: FixedType
    value: FixedValue
    default: FixedValue


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingState:
    """One setting that can be changed, as it stands.

    Attributes:
        setting_id: Its id.
        setting: Its type and what it accepts.
        value: What holds now.
        configured: What the configuration says, which holds again after a reset.
        default: What it is where the configuration says nothing.
        changed: ``value`` was set at run time; it stays set though the configuration may say the same.
    """

    setting_id: str
    setting: ChangeableSetting
    value: SettingValue
    configured: SettingValue
    default: SettingValue
    changed: bool


class SettingChangedError(Exception):
    """The setting no longer has the value the caller expected, so nothing was changed.

    Attributes:
        value: What it is now.
    """

    def __init__(self, value: SettingValue) -> None:
        """Keep the current value; the message does not quote it."""
        super().__init__("the setting has another value by now")
        self.value = value


def setting_states(
    configured: Mapping[str, SettingValue], defaults: Mapping[str, SettingValue], stored: StoredSettings
) -> tuple[SettingState, ...]:
    """Every setting that can be changed, in one order.

    Args:
        configured: What the configuration says, by id.
        defaults: What holds where it says nothing, by id.
        stored: What was changed.
    """
    return tuple(
        SettingState(
            setting_id=setting_id,
            setting=setting,
            value=stored.values.get(setting_id, configured[setting_id]),
            configured=configured[setting_id],
            default=defaults[setting_id],
            changed=setting_id in stored.values,
        )
        for setting_id, setting in CHANGEABLE.items()
    )


def change_setting(
    store: SettingsStore,
    *,
    configured: Mapping[str, SettingValue],
    setting_id: str,
    value: object,
    expected: object = None,
) -> StoredSettings:
    """Store a new value for a setting, or reset it when ``value`` is ``None``.

    A caller that got no answer may ask the same again: a change that is already in place is a
    success, whatever the caller expected to find.

    Args:
        store: Where changes are kept.
        configured: What the configuration says, by id.
        setting_id: The setting.
        value: The new value, of any type; ``None`` resets.
        expected: What the caller believes the setting to be; ``None`` changes it whatever it is.

    Returns:
        What is stored now.

    Raises:
        SettingChangedError: The setting has another value than ``expected``.
        UnknownSettingError: As :meth:`~.settings_store.SettingsStore.change`, and likewise every
            other error it raises.
        ValueRefusedError: ``value`` or ``expected`` is none the setting accepts.
    """
    wanted = None if value is None else checked_value(setting_id, value)
    believed = None if expected is None else checked_value(setting_id, expected)

    def as_expected(stored: StoredSettings) -> None:
        held = stored.values.get(setting_id)
        current = held if held is not None else configured[setting_id]
        if believed is not None and held != wanted and current != believed:
            raise SettingChangedError(current)

    return store.change(setting_id, value, check=as_expected)


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsDesk:
    """Tells and changes the settings of one configuration.

    Attributes:
        store: Where changes are kept.
        configured: What the configuration says, by id.
        defaults: What holds where it says nothing, by id.
        fixed: The settings that are only shown.
        time_zone: The zone a time of day is meant in; empty for the host's own.
    """

    store: SettingsStore
    configured: Mapping[str, SettingValue]
    defaults: Mapping[str, SettingValue]
    fixed: tuple[FixedSetting, ...]
    time_zone: str

    def states(self, stored: StoredSettings) -> tuple[SettingState, ...]:
        """Every setting that can be changed, with what is stored applied."""
        return setting_states(self.configured, self.defaults, stored)

    def change(self, setting_id: str, value: object, *, expected: object = None) -> SettingState:
        """Change or reset one setting; see :func:`change_setting`, which says what it raises.

        Returns:
            The setting as it stands afterwards.
        """
        stored = change_setting(
            self.store, configured=self.configured, setting_id=setting_id, value=value, expected=expected
        )
        return next(state for state in self.states(stored) if state.setting_id == setting_id)
