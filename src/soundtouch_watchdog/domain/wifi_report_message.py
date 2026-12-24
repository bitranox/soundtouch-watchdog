"""The daily Wi-Fi report as a message: riding after what a pass has to say, or on its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .digest import TOOL, Message
from .mail_document import Document, Summary
from .mail_text import render_text
from .message_part import MessagePart
from .text import clip, plural

if TYPE_CHECKING:
    from .wifi_report import SpeakerReport, WifiReport

__all__ = ["with_wifi_report"]

#: Speakers named in a subject, and how much of each name.
_NAMED = 8
_NAME_CHARS = 24


def with_wifi_report(message: Message | None, report: WifiReport) -> Message:
    """``message`` with the daily Wi-Fi report after it, or the report alone.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        report: The report.

    Returns:
        The report after ``message``'s body and its headline after the subject, or a message of its
        own. The report is never urgent; a message it follows stays urgent if it was.

    Examples:
        >>> from datetime import UTC, date
        >>> from .wifi_report import SignalLimits, WifiReport, day_windows
        >>> windows = day_windows(date(2026, 12, 4), days=1, tz=UTC)
        >>> empty = WifiReport(site="home", interval_s=60, limits=SignalLimits(), windows=windows)
        >>> with_wifi_report(None, empty).subject
        '[home] soundtouch-watchdog: Wi-Fi 2026-12-04: NO SAMPLES - is sampling running?'
    """
    headline = f"Wi-Fi {report.day}: {_figures(report)}"
    subject = f"[{report.site}] {TOOL}: {headline}"
    document = Document(
        title=subject,
        summary=Summary(site=report.site, notes=(_note(report),)),
        blocks=(report,),
        parts=frozenset({MessagePart.WIFI_REPORT}),
    )
    alone = Message(subject=subject, body=render_text(document), urgent=False, document=document)
    if message is None:
        return alone
    return message.followed_by(alone, subject=f"{message.subject}; {headline}", urgent=message.urgent)


def _figures(report: WifiReport) -> str:
    if not report.sampled:
        return "NO SAMPLES - is sampling running?"
    # In the page's order, so the ones cut are never those in most trouble.
    told = [_speaker_figures(speaker, report) for speaker in report.speakers[:_NAMED]]
    more = len(report.speakers) - len(told)
    return ", ".join([*told, *([f"+{more} more"] if more else [])])


def _speaker_figures(speaker: SpeakerReport, report: WifiReport) -> str:
    day, name = speaker.last_day, clip(speaker.name, _NAME_CHARS)
    if not day.samples:
        return f"{name} no samples"
    return f"{name} lost {report.minutes(day.lost)} slow {report.minutes(day.silent)}"


def _note(report: WifiReport) -> str:
    if not report.sampled:
        return f"Wi-Fi report: no samples on {report.day}"
    days = [speaker.last_day for speaker in report.speakers]
    silent = report.minutes(sum(day.silent for day in days))
    unanswered = f", {silent} min without an answer" if silent else ""
    return f"Wi-Fi report: {plural(sum(day.lost_span_count for day in days), 'dropout')}{unanswered} on {report.day}"
