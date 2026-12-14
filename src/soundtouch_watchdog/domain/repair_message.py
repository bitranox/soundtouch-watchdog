"""The envelope every repair report section shares, the clock repair's and the account repair's alike.

A section of repair reports rides after the notifier's message, or is a message of its own: its
count joins the subject ("[site] soundtouch-watchdog: 2 clock repairs"), its document carries the
reports' block under a summary counting them, and its own urgency joins the message's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .digest import TOOL, Message
from .mail_document import Document, Summary
from .mail_text import render_text
from .message_part import MessagePart
from .text import plural

if TYPE_CHECKING:
    from .mail_document import Block

__all__ = ["ReportSection", "with_report_section"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportSection:
    """A section of repair reports, as a message carries it.

    Attributes:
        block: The reports, as the section's one block.
        count: How many reports the block holds.
        noun: What one report is, in the subject's count: ``clock repair``, ``preset repair``.
        urgent: The section asks a person to act.
    """

    block: Block
    count: int
    noun: str
    urgent: bool


def with_report_section(message: Message | None, section: ReportSection, *, site: str) -> Message:
    """``message`` with a section of repair reports after it, or that section alone.

    Args:
        message: The notifier's message so far; ``None`` when it had nothing else to say.
        section: The reports; an urgent section makes the message urgent, and a message it
            follows stays urgent if it was.
        site: The site's name, shown in the subject of a message made of the section alone.

    Returns:
        The section after ``message``'s body, its count added to the subject, or the section alone.

    Examples:
        >>> from .mail_document import Note
        >>> section = ReportSection(block=Note(("x",)), count=2, noun="clock repair", urgent=False)
        >>> alone = with_report_section(None, section, site="home")
        >>> alone.subject
        '[home] soundtouch-watchdog: 2 clock repairs'
    """
    counted = plural(section.count, section.noun)
    subject = f"[{site}] {TOOL}: {counted}"
    document = Document(
        title=subject,
        summary=Summary(site=site, repairs=section.count),
        blocks=(section.block,),
        parts=frozenset({MessagePart.REPAIRS}),
    )
    alone = Message(subject=subject, body=render_text(document), urgent=section.urgent, document=document)
    if message is None:
        return alone
    return message.followed_by(alone, subject=f"{message.subject}; {counted}", urgent=message.urgent or section.urgent)
