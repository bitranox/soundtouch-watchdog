"""The parts of a message an owner can switch off per notifier, and the levels each can have.

It lives on its own so that both the composers (which say which parts a message holds) and the
routing (which decides which notifier carries which part) can name a part: the routing imports the
composers, so the composers cannot import the routing.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["MessageLevel", "MessagePart"]


class MessagePart(StrEnum):
    """A part of a message that can be switched off per notifier; the value is its TOML key."""

    START = "start"
    CORRUPT_STATE = "corrupt_state"
    ALERTS = "alerts"
    RECOVERIES = "recoveries"
    BASELINE_SUMMARY = "first_pass_summary"
    FAILING_PASSES = "failing_passes"
    PASSES_COMPLETE_AGAIN = "passes_complete_again"
    REPAIRS = "repairs"
    WIFI_REPORT = "wifi_report"


class MessageLevel(StrEnum):
    """When a notifier is sent a part; the value is what the configuration says.

    ``on_error`` holds back only what tells of nothing wrong: a start after a short stop, a repair
    that worked, a Wi-Fi report whose every speaker reads OK for its day and for each earlier day of
    it nobody was told of, and the first-pass summary. An alert, its recovery and the watchdog's own
    trouble are errors by themselves and go as under ``always``.
    """

    ALWAYS = "always"
    ON_ERROR = "on_error"
    NEVER = "never"
