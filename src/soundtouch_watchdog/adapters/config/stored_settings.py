"""The configuration with the settings changed at run time applied to it.

A stored change is never a reason to refuse the configuration: it was made on a page or by a
command, and ``serve`` must start and go on whatever it says. The files alone are what a start is
refused for.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from soundtouch_watchdog.application.settings_feed import RunSettings
from soundtouch_watchdog.domain.account_repair import latch_words
from soundtouch_watchdog.domain.changeable import CHANGEABLE, SettingType, SettingValue, checked_value
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessageLevel
from soundtouch_watchdog.domain.spoken import Language

from .watchdog import message_routing, serve_config, wifi_report_config

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from pydantic import BaseModel

    from .watchdog import WatchdogSettings

__all__ = [
    "LiveSettings",
    "configured_values",
    "live_settings",
    "pausing_changes",
    "run_settings",
    "unheard_repairs",
    "value_at",
    "with_changes",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveSettings:
    """What ``serve`` runs on.

    Attributes:
        settings: The configuration with the stored changes, and without the paused repairs.
        paused_repairs: The kinds the configuration has repaired and nobody would hear of now
            (:func:`unheard_repairs`), and ``short`` with ``account-short``; they are not repaired
            until somebody would.
    """

    settings: WatchdogSettings
    paused_repairs: tuple[FindingKind, ...] = ()

    @property
    def configured_repairs(self) -> frozenset[FindingKind]:
        """The kinds the configuration lists, the paused ones too: a site latch holds those as well."""
        return frozenset({*self.settings.repair.kinds, *self.paused_repairs})


def configured_values(settings: WatchdogSettings) -> Mapping[str, SettingValue]:
    """What the settings that can be changed are in ``settings``, by id.

    Examples:
        >>> from .watchdog import WatchdogSettings
        >>> configured_values(WatchdogSettings())["wifi.report_at"]
        '07:00'
    """
    return MappingProxyType({setting_id: _value(settings, setting_id) for setting_id in CHANGEABLE})


def with_changes(settings: WatchdogSettings, changes: Mapping[str, SettingValue]) -> WatchdogSettings:
    """``settings`` with each changed value in place of the configured one.

    Nothing is validated again: the values are checked ones, no other setting is checked against
    any of them, and a second validation would look host names up at every change.

    Args:
        settings: The settings the files give.
        changes: Checked values (:func:`~soundtouch_watchdog.domain.changeable.checked_value`) by id.

    Examples:
        >>> from .watchdog import WatchdogSettings
        >>> with_changes(WatchdogSettings(), {"wifi.report_at": "06:30"}).wifi.report_at
        '06:30'
    """
    changed: BaseModel = settings
    for setting_id, value in changes.items():
        changed = _replaced(changed, setting_id.split("."), _as_configured(setting_id, value))
    return cast("WatchdogSettings", changed)


def live_settings(
    settings: WatchdogSettings, changes: Mapping[str, SettingValue], *, notifiers: Collection[str]
) -> LiveSettings:
    """What ``serve`` runs on, from the files' settings and the stored changes.

    Args:
        settings: The settings the files give.
        changes: The stored values by id.
        notifiers: The names of the configured notifiers.
    """
    changed = with_changes(settings, changes)
    paused = _paused(changed, notifiers=notifiers)
    if not paused:
        return LiveSettings(settings=changed)
    kinds = tuple(kind for kind in changed.repair.kinds if kind not in paused)
    repair = changed.repair.model_copy(update={"kinds": kinds})
    return LiveSettings(settings=changed.model_copy(update={"repair": repair}), paused_repairs=paused)


def _paused(settings: WatchdogSettings, *, notifiers: Collection[str]) -> tuple[FindingKind, ...]:
    unheard = unheard_repairs(settings, notifiers=notifiers)
    # The short repair is a step of the account repair, so it stands still with it.
    with_it = FindingKind.ACCOUNT_SHORT in unheard and settings.repair.repairs_shorts
    paused = {*unheard, FindingKind.SHORT} if with_it else set(unheard)
    return tuple(sorted(paused))


def run_settings(
    settings: WatchdogSettings, changes: Mapping[str, SettingValue], *, notifiers: Collection[str]
) -> RunSettings:
    """What ``serve``'s loop takes from the files' settings and the stored changes.

    Args:
        settings: The settings the files give.
        changes: The stored values by id.
        notifiers: The names of the configured notifiers.
    """
    live = live_settings(settings, changes, notifiers=notifiers)
    config = serve_config(live.settings, notifiers=notifiers)
    # From live.settings alone the latch would not name a repair it holds while that repair is paused.
    passes = replace(config.passes, latch_words=latch_words(live.configured_repairs))
    return RunSettings(
        config=replace(config, passes=passes),
        report_time=wifi_report_config(live.settings).due,
        paused_repairs=live.paused_repairs,
    )


def unheard_repairs(settings: WatchdogSettings, *, notifiers: Collection[str]) -> tuple[FindingKind, ...]:
    """The kinds repair is on for that nobody would hear of (:meth:`~.routing.MessageRouting.unheard_repairs`).

    The clock repair is never one of them: it waits for no alert.

    Args:
        settings: The settings to judge.
        notifiers: The names of the configured notifiers.
    """
    repair = settings.repair
    switched_on = {
        FindingKind.ACCOUNT_SHORT: repair.repairs_accounts,
        FindingKind.SHORT: repair.repairs_shorts,
        FindingKind.WEDGED: repair.repairs_wedges,
    }
    routing = message_routing(settings, notifiers=notifiers)
    return routing.unheard_repairs(kind for kind, on in switched_on.items() if on)


def pausing_changes(
    settings: WatchdogSettings,
    changes: Mapping[str, SettingValue],
    *,
    notifiers: Collection[str],
    kinds: Collection[FindingKind],
) -> tuple[str, ...]:
    """The ids of the changes that pause a repair of ``kinds``; with all of them reset, it goes on.

    Each notifier that hears of the repair by the files alone is judged by itself, one change at a
    time: its alerts, its repair reports and its muted kinds each silence it alone.

    Args:
        settings: The settings the files give, which pause nothing.
        changes: The stored values by id.
        notifiers: The names of the configured notifiers.
        kinds: The paused kinds asked about.
    """

    def unheard(judged: WatchdogSettings, name: str) -> set[FindingKind]:
        return set(kinds) & set(unheard_repairs(judged, notifiers=(name,)))

    behind = {
        setting_id
        for name in notifiers
        for setting_id, value in changes.items()
        if unheard(with_changes(settings, {setting_id: value}), name) - unheard(settings, name)
    }
    return tuple(sorted(behind))


def value_at(settings: WatchdogSettings, setting_id: str) -> object:
    """What ``settings`` holds at a dotted id.

    Examples:
        >>> from .watchdog import WatchdogSettings
        >>> value_at(WatchdogSettings(), "wifi.report_at")
        '07:00'
    """
    found: object = settings
    for key in setting_id.split("."):
        found = getattr(found, key)
    return found


def _value(settings: WatchdogSettings, setting_id: str) -> SettingValue:
    checked = checked_value(setting_id, value_at(settings, setting_id))
    # An enum member equals its word but prints and serialises by its own rules.
    return checked if isinstance(checked, tuple) else str(checked)


def _as_configured(setting_id: str, value: SettingValue) -> object:
    match CHANGEABLE[setting_id].type:
        case SettingType.LEVEL:
            return MessageLevel(value)
        case SettingType.FINDING_KINDS:
            return tuple(FindingKind(kind) for kind in value)
        case SettingType.TIME_OF_DAY:
            return value
        case SettingType.LANGUAGE:
            return Language(value)


def _replaced(model: BaseModel, path: list[str], value: object) -> BaseModel:
    key, *rest = path
    inner = _replaced(cast("BaseModel", getattr(model, key)), rest, value) if rest else value
    return model.model_copy(update={key: inner})
