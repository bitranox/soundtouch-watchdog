"""The word each Wi-Fi state has in JSON, one for ``wifi report --json`` and the status socket."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from soundtouch_watchdog.domain.wifi_report import HourState

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["WIFI_STATE_WORDS"]

#: What JSON calls a Wi-Fi state. The state's own value is the word the mail shows, which may be
#: reworded without a reader of the JSON noticing.
WIFI_STATE_WORDS: Final[Mapping[HourState, str]] = MappingProxyType(
    {
        HourState.LOST: "lost",
        HourState.SILENT: "not_reachable",
        HourState.OFF_WIFI: "not_on_wifi",
        HourState.CHANGED: "changed",
        HourState.NO_LOGIN: "no_login",
        HourState.CHECK_FAILED: "check_failed",
        HourState.OK: "ok",
        HourState.NO_SAMPLES: "no_samples",
    }
)
