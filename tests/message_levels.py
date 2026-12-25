"""Settings that send every message, for the tests about what a message says and how it is delivered.

The shipped level is ``on_error``, under which a start after a short stop or a repair that worked is
not sent; ``test_message_settings.py`` and ``test_message_levels.py`` are about the levels themselves.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.config.watchdog import MessagesSettings
from soundtouch_watchdog.domain.message_part import MessagePart

if TYPE_CHECKING:
    from collections.abc import Mapping

_ALWAYS = {part.value: "always" for part in MessagePart}
#: Every message for both notifiers, ntfy's Wi-Fi report left out, as a configuration states it.
EVERY_MESSAGE_DATA: dict[str, dict[str, str]] = {"email": _ALWAYS, "ntfy": {**_ALWAYS, "wifi_report": "never"}}


def every_message(changed: Mapping[str, Mapping[str, object]] | None = None) -> MessagesSettings:
    """Settings that send every message but what ``changed`` says otherwise.

    Args:
        changed: Keys that differ, by notifier.
    """
    differs = changed or {}
    return MessagesSettings.model_validate(
        {name: {**table, **differs.get(name, {})} for name, table in EVERY_MESSAGE_DATA.items()}
    )
