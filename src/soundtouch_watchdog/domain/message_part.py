"""The parts of a message an owner can switch off per notifier.

It lives on its own so that both the composers (which say which parts a message holds) and the
routing (which decides which notifier carries which part) can name a part: the routing imports the
composers, so the composers cannot import the routing.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["MessagePart"]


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
