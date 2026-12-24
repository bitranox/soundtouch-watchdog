"""The daily Wi-Fi report as a message: riding after what a pass has to say, or on its own."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .digest import TOOL, Message
from .mail_document import Document, Summary
from .mail_text import render_text
from .message_part import MessagePart
from .text import clip, plural
from .wifi_report import TimeSpent, whole_minutes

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
    told = [_speaker_figures(speaker) for speaker in report.speakers[:_NAMED]]
    more = len(report.speakers) - len(told)
    return ", ".join([*told, *([f"+{more} more"] if more else [])])


def _speaker_figures(speaker: SpeakerReport) -> str:
    day, name = speaker.last_day, clip(speaker.name, _NAME_CHARS)
    if not day.samples:
        return f"{name} no samples"
    remarks = f" ({', '.join(day.remarks())})" if day.remarks() else ""
    return f"{name} lost {whole_minutes(day.time.lost)} slow {whole_minutes(day.time.silent)}{remarks}"


def _note(report: WifiReport) -> str:
    if not report.sampled:
        return f"Wi-Fi report: no samples on {report.day}"
    days = [speaker.last_day for speaker in report.speakers]
    spent = sum((day.time for day in days), start=TimeSpent())
    # A few unknown minutes of each speaker are noise; they must not add up to a remark.
    unknown = sum((day.time for day in days if day.unknown_for_long), start=TimeSpent())
    told = [
        ("without an answer", spent.silent),
        ("not on Wi-Fi", spent.off_wifi),
        ("without a login", unknown.no_login),
        ("with a failed check", unknown.check_failed),
        ("without samples", unknown.missing),
    ]
    figures = [plural(sum(day.lost_span_count for day in days), "dropout")]
    figures += [f"{whole_minutes(seconds)} min {how}" for how, seconds in told if seconds]
    return f"Wi-Fi report: {', '.join(figures)} on {report.day}"
