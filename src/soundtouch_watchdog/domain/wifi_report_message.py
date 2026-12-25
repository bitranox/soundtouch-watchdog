"""The daily Wi-Fi report as a message: riding after what a pass has to say, or on its own.

A report that could not be made is told by a short note in its place (:class:`ReportNotMade`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .digest import TOOL, Message, clean_field
from .mail_document import Document, Summary, WatchdogNote
from .mail_text import render_text
from .message_part import MessagePart
from .text import clip, plural
from .wifi_report import TimeSpent, whole_minutes

if TYPE_CHECKING:
    from datetime import date

    from .wifi_report import SpeakerReport, WifiReport

__all__ = ["ReportNotMade", "with_wifi_report"]

#: Speakers named in a subject, and how much of each name.
_NAMED = 8
_NAME_CHARS = 24
_NONE_MEASURED = "none of its speakers is measured any more"


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportNotMade:
    """What the owner is told when a day's report cannot be made.

    Attributes:
        site: The site's name.
        day: The day the report is for.
        reason: Why, without a secret in it.
    """

    site: str
    day: date
    reason: str


def with_wifi_report(message: Message | None, report: WifiReport | ReportNotMade) -> Message:
    """``message`` with the daily Wi-Fi report after it, or the report alone.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        report: The report, or why there is none.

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
    if isinstance(report, ReportNotMade):
        headline = summary = f"no Wi-Fi report for {report.day}"
        block: WifiReport | WatchdogNote = _not_made(report)
    else:
        headline, summary, block = f"Wi-Fi {report.day}: {_figures(report)}", _note(report), report
    subject = f"[{report.site}] {TOOL}: {headline}"
    document = Document(
        title=subject,
        summary=Summary(site=report.site, notes=(summary,)),
        blocks=(block,),
        parts=frozenset({MessagePart.WIFI_REPORT}),
    )
    alone = Message(subject=subject, body=render_text(document), urgent=False, document=document)
    if message is None:
        return alone
    return message.followed_by(alone, subject=f"{message.subject}; {headline}", urgent=message.urgent)


def _not_made(report: ReportNotMade) -> WatchdogNote:
    lines = (
        f"The Wi-Fi report for {report.day} could not be made: {clean_field(report.reason)}",
        "It is tried again and still comes if that works. The alerts about the speakers are not affected.",
        "To see whether it works by now, run on the watchdog's host, as the user the service runs as: "
        "soundtouch-watchdog wifi report",
    )
    return WatchdogNote(lines=lines, trouble=True)


def _figures(report: WifiReport) -> str:
    if report.none_measured:
        return _NONE_MEASURED
    if not report.sampled:
        return "NO SAMPLES - is sampling running?"
    # In the page's order, so the ones cut are never those in most trouble.
    told = [_speaker_figures(speaker) for speaker in report.measured[:_NAMED]]
    more = len(report.measured) - len(told)
    return ", ".join([*told, *([f"+{more} more"] if more else [])])


def _speaker_figures(speaker: SpeakerReport) -> str:
    day, name = speaker.last_day, clip(speaker.name, _NAME_CHARS)
    if not day.samples:
        return f"{name} no samples"
    remarks = f" ({', '.join(day.remarks())})" if day.remarks() else ""
    return f"{name} lost {whole_minutes(day.time.lost)} slow {whole_minutes(day.time.silent)}{remarks}"


def _note(report: WifiReport) -> str:
    if report.none_measured:
        return f"Wi-Fi report for {report.day}: {_NONE_MEASURED}"
    if not report.sampled:
        return f"Wi-Fi report: no samples on {report.day}"
    days = [speaker.last_day for speaker in report.measured]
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
