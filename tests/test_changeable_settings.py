"""The settings that can be changed while the watchdog runs, and what each accepts."""

from __future__ import annotations

from typing import cast

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.changeable import (
    CHANGEABLE,
    SettingType,
    UnknownSettingError,
    ValueRefusedError,
    checked_value,
)
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessageLevel, MessagePart

pytestmark = pytest.mark.os_agnostic


def _of_type(wanted: SettingType) -> set[str]:
    return {setting_id for setting_id, setting in CHANGEABLE.items() if setting.type is wanted}


def test_the_level_of_every_mail_can_be_changed_for_each_notifier() -> None:
    parts = {f"messages.{notifier}.{part.value}" for notifier in ("email", "ntfy") for part in MessagePart}
    assert _of_type(SettingType.LEVEL) == parts | {"messages.updates"}


def test_beside_the_levels_only_the_muted_kinds_the_report_time_and_the_language_can_be_changed() -> None:
    assert _of_type(SettingType.FINDING_KINDS) == {"messages.email.muted_kinds", "messages.ntfy.muted_kinds"}
    assert _of_type(SettingType.TIME_OF_DAY) == {"wifi.report_at"}
    assert _of_type(SettingType.LANGUAGE) == {"messages.language"}


@pytest.mark.parametrize("setting_id", sorted(CHANGEABLE))
def test_every_changeable_setting_is_a_key_of_the_configuration(setting_id: str) -> None:
    value: object = WatchdogSettings()
    for name in setting_id.split("."):
        value = getattr(value, name)
    stored = [str(each) for each in cast("tuple[object, ...]", value)] if isinstance(value, tuple) else str(value)
    assert checked_value(setting_id, stored) == (tuple(stored) if isinstance(stored, list) else stored)


@pytest.mark.parametrize("level", list(MessageLevel))
def test_a_level_takes_each_of_the_three_words(level: MessageLevel) -> None:
    assert checked_value("messages.email.alerts", level.value) == level.value


@pytest.mark.parametrize("value", ["", "NEVER", " never", "never\n", "true", True, 0, None, ["never"], {}])
def test_a_level_takes_nothing_else(value: object) -> None:
    with pytest.raises(ValueRefusedError, match=r"must be one of always, on_error, never"):
        checked_value("messages.email.alerts", value)


def test_only_kinds_that_alert_can_be_muted() -> None:
    allowed = CHANGEABLE["messages.ntfy.muted_kinds"].allowed
    assert allowed == tuple(kind.value for kind in FindingKind if kind.alerts)
    silent = next(kind for kind in FindingKind if not kind.alerts)
    with pytest.raises(ValueRefusedError, match=r"must be a list of kinds that alert"):
        checked_value("messages.ntfy.muted_kinds", [silent.value])


def test_muted_kinds_read_the_same_in_any_order_and_when_named_twice() -> None:
    first, second = [kind.value for kind in FindingKind if kind.alerts][:2]
    assert checked_value("messages.email.muted_kinds", [second, first, second]) == (first, second)
    assert checked_value("messages.email.muted_kinds", (first, second)) == (first, second)


@pytest.mark.parametrize("value", ["unreachable", None, 1, [1], [None], [["unreachable"]], {"unreachable": 1}])
def test_muted_kinds_take_only_a_list_of_words(value: object) -> None:
    with pytest.raises(ValueRefusedError, match=r"must be a list of kinds that alert"):
        checked_value("messages.email.muted_kinds", value)


@pytest.mark.parametrize("value", ["00:00", "07:00", "23:59"])
def test_the_report_time_takes_a_time_of_day(value: str) -> None:
    assert checked_value("wifi.report_at", value) == value


@pytest.mark.parametrize(
    "value", ["24:00", "7:00", "07:60", "07:00\n", "07:00:00", "\u0660\u0667:00", 700, None, ["07:00"]]
)
def test_the_report_time_takes_nothing_else(value: object) -> None:
    with pytest.raises(ValueRefusedError, match=r'must be a time of day as "HH:MM"'):
        checked_value("wifi.report_at", value)


@pytest.mark.parametrize("setting_id", ["", "service_url", "messages.email", "messages.email.START", "wifi.enabled"])
def test_every_other_setting_is_unknown_here(setting_id: str) -> None:
    with pytest.raises(UnknownSettingError):
        checked_value(setting_id, "never")


def test_a_refusal_never_quotes_the_value() -> None:
    with pytest.raises(ValueRefusedError) as refused:
        checked_value("wifi.report_at", "secret-looking-text")
    assert "secret-looking-text" not in str(refused.value)
