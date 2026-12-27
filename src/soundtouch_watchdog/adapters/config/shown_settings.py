"""The settings a page may show beside those it may change: only the configuration files set them.

The list is chosen, not derived: whoever may ask needs no login, so no address, no recipient, no
topic and no URL is in it, and of a password only whether there is one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from pydantic import SecretStr

from soundtouch_watchdog.application.change_settings import FixedSetting, FixedType, SettingsDesk

from .stored_settings import configured_values
from .watchdog import WatchdogSettings

if TYPE_CHECKING:
    from soundtouch_watchdog.application.change_settings import FixedValue
    from soundtouch_watchdog.application.settings_store import SettingsStore

__all__ = ["fixed_settings", "settings_desk"]

_SHOWN: Final = (
    ("intervals.site_pass_s", FixedType.INTEGER),
    ("intervals.station_pass_s", FixedType.INTEGER),
    ("alerts.cooldown_s", FixedType.INTEGER),
    ("alerts.min_interval_s", FixedType.INTEGER),
    ("alerts.timezone", FixedType.TEXT),
    ("messages.start_outage_s", FixedType.INTEGER),
    ("repair.enabled", FixedType.BOOLEAN),
    ("repair.kinds", FixedType.FINDING_KINDS),
    ("repair.dry_run", FixedType.BOOLEAN),
    ("repair.account.dry_run", FixedType.BOOLEAN),
    ("repair.short.dry_run", FixedType.BOOLEAN),
    ("repair.wedged.dry_run", FixedType.BOOLEAN),
    ("repair.clock.dry_run", FixedType.BOOLEAN),
    ("wifi.enabled", FixedType.BOOLEAN),
    ("wifi.sample_interval_s", FixedType.INTEGER),
    ("wifi.retention_days", FixedType.INTEGER),
    ("wifi.report_days", FixedType.INTEGER),
    ("wifi.report_unknown_minutes", FixedType.INTEGER),
    ("wifi.link_back_minutes", FixedType.INTEGER),
    ("wifi.good_dbm", FixedType.INTEGER),
    ("wifi.fair_dbm", FixedType.INTEGER),
    ("wifi.weak_dbm", FixedType.INTEGER),
    ("admin.password", FixedType.HIDDEN),
    ("ntfy.token", FixedType.HIDDEN),
    ("heartbeat.secret_url", FixedType.HIDDEN),
)


def fixed_settings(settings: WatchdogSettings) -> tuple[FixedSetting, ...]:
    """The shown settings as ``settings`` has them.

    Examples:
        >>> shown = {each.setting_id: each.value for each in fixed_settings(WatchdogSettings())}
        >>> shown["intervals.site_pass_s"], shown["ntfy.token"]
        (600, False)
    """
    default = WatchdogSettings()
    return tuple(
        FixedSetting(setting_id=each, type=kind, value=_shown(settings, each), default=_shown(default, each))
        for each, kind in _SHOWN
    )


def settings_desk(settings: WatchdogSettings, *, store: SettingsStore) -> SettingsDesk:
    """What tells and changes the settings of this configuration.

    Args:
        settings: The settings the files give, without any stored change.
        store: Where changes are kept.
    """
    return SettingsDesk(
        store=store,
        configured=configured_values(settings),
        defaults=configured_values(WatchdogSettings()),
        fixed=fixed_settings(settings),
        time_zone=settings.alerts.timezone,
    )


def _shown(settings: WatchdogSettings, setting_id: str) -> FixedValue:
    found: object = settings
    for key in setting_id.split("."):
        found = getattr(found, key)
    if isinstance(found, SecretStr):
        return bool(found.get_secret_value())
    if isinstance(found, tuple):
        return tuple(str(each) for each in cast("tuple[object, ...]", found))
    return cast("bool | int | str", found)
