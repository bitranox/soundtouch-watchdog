"""A message's :class:`~soundtouch_watchdog.domain.mail_document.Document` as one HTML page for a mail app.

The page is the HTML part beside the plain text (:func:`~soundtouch_watchdog.domain.mail_text.render_text`),
built from the same records. Mail apps are not browsers: Gmail drops much of a ``<style>`` block on
some clients, Outlook on Windows renders with Word, and nothing may be fetched when the mail is
opened. So the layout is tables with inline styles that work with no stylesheet at all; the small
``<style>`` block only adds what a capable app can use (larger text and edge-to-edge cards on a
phone, a dark variant); desktop Outlook gets a fixed 600 px wrapper inside conditional comments
only it reads. No image, no web font, no script.

What it shows: a summary line (each count with an icon and a word, the same words as the hidden
preview text an inbox shows), then a "Watchdog" card for the watchdog's own notes and what the
hourly floor held back, a "Site" card for faults that name no speaker, one card per speaker (its
faults, recoveries and clock repairs), one card per repaired account (its preset repair), the
remarks, the first-pass summary, the daily Wi-Fi report (:mod:`.html_wifi`), and a footer naming the
host, the version and the switches that turn these parts off. A status is a badge with an icon and
a word (ALERT, OK, WATCHING, DRY RUN) and a bar down the card's edge in the same colour; colour
never carries the meaning alone.

Every value from a record goes through :func:`html.escape`: the records are cleaned and bounded
text (control characters stripped, each field cut to its bound), but a name may still hold ``<``, ``&``
or quotes. The renderer's own words are said through the document's ``words`` before that, so a page is
in one language. The source is ASCII only; every non-ASCII glyph is written as a character reference.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from html import escape
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.mail_document import (
    Alerts,
    FirstPassSummary,
    HeldNote,
    Note,
    PresetRepairs,
    Repairs,
    WatchdogNote,
)
from soundtouch_watchdog.domain.mail_text import BEFORE_AND_AFTER
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.wifi_report import WifiReport

from .html_wifi import wifi_sections
from .html_wifi_charts import WIFI_STYLE

if TYPE_CHECKING:
    from collections.abc import Sequence

    from soundtouch_watchdog.domain.mail_document import (
        Document,
        Fault,
        PresetRepair,
        Recovery,
        Repair,
        Summary,
    )
    from soundtouch_watchdog.domain.spoken import Language, Words

__all__ = ["PAGE_BYTES", "MailFooter", "render_html"]

#: The size a page with a Wi-Fi report keeps under, well below where Gmail cuts one off (:mod:`.html_wifi`).
PAGE_BYTES = 80_000

_FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_INK = "#1f1e1c"
_MUTED = "#6b6963"
_PAGE = "#f4f3f0"
_CARD = "#fbfbfa"
_CRITICAL = "#d03b3b"
# White text needs 4.5:1 on a badge (WCAG AA); the palette's #0ca30c gives 3.35:1, this 5.19:1.
_GOOD = "#087f08"
_NEUTRAL = "#6b6963"
_CHECK = "&#10003;"
_DOT = "&#8226;"
_REPEAT = "&#8635;"
_WRAP = "word-break:break-word;overflow-wrap:anywhere;"
_HEADER = ("Account", "Speaker", "Presets")
_STYLE = (
    "body{margin:0;padding:0;}"
    "@media only screen and (max-width:480px){"
    ".st-body{font-size:16px !important;line-height:1.5 !important;}"
    ".st-outer{padding:8px 0 !important;}"
    ".st-card{border-radius:0 !important;}"
    "}"
    "@media (prefers-color-scheme:dark){"
    ".st-page{background:#1a1a19 !important;}"
    ".st-card{background:#262624 !important;}"
    ".st-ink{color:#e8e6e1 !important;}"
    ".st-muted{color:#a8a59e !important;}"
    f"{WIFI_STYLE}"
    "}"
)


class _Status(Enum):
    """A card's status: the word on its badge, the icon before it, and its colour."""

    ALERT = ("ALERT", "!", _CRITICAL)
    OK = ("OK", _CHECK, _GOOD)
    WATCHING = ("WATCHING", _DOT, _NEUTRAL)
    # Neither fixed nor broken: the repair only said what it would do (owner decision 2026-12-05).
    DRY_RUN = ("DRY RUN", _DOT, _NEUTRAL)

    @property
    def word(self) -> str:
        """The word on the badge, in English."""
        return self.value[0]

    @property
    def icon(self) -> str:
        """The icon before the word, as markup (a character reference or ASCII)."""
        return self.value[1]

    @property
    def colour(self) -> str:
        """The badge's and the bar's colour."""
        return self.value[2]


@dataclass(frozen=True, slots=True, kw_only=True)
class MailFooter:
    """What the footer says besides the message: where it came from and which switches govern it.

    Attributes:
        host: The name of the host the watchdog runs on.
        version: The watchdog's version.
        notifier: The notifier the page is sent through; it names the
            ``[watchdog.messages.<notifier>]`` table whose switches turn its parts off.
    """

    host: str
    version: str
    notifier: str


@dataclass(slots=True)
class _Card:
    title: str
    label: str = ""
    entries: list[str] = field(default_factory=lambda: [])
    alerting: bool = False
    dry_run: bool = False

    @property
    def status(self) -> _Status:
        # A fault or a repair that failed is an alert; a dry run changed nothing, so a card whose only
        # unheld repairs are dry runs is neither fixed nor broken (owner decisions P4, 2026-12-04, and
        # its badge word, 2026-12-05).
        if self.alerting:
            return _Status.ALERT
        return _Status.DRY_RUN if self.dry_run else _Status.OK


def render_html(document: Document, *, footer: MailFooter) -> str:
    """The HTML page of ``document``.

    Args:
        document: The message as structure.
        footer: The host, version and notifier the footer names.

    Returns:
        One complete HTML document: markup only, every record value escaped, the renderer's own
        glyphs written as character references.

    Examples:
        >>> from soundtouch_watchdog.domain.mail_document import Document, Note, Summary
        >>> page = render_html(
        ...     Document(title="[home] x", summary=Summary(site="home"), blocks=(Note(("a < b",)),)),
        ...     footer=MailFooter(host="pi", version="1.0", notifier="email"),
        ... )
        >>> "a &lt; b" in page, page.startswith("<!DOCTYPE html>")
        (True, True)
    """
    words = document.words
    sections = [_summary_line(document.summary, words), *(_card(card, words) for card in _cards(document))]
    sections += [_remark(line) for block in document.blocks if isinstance(block, Note) for line in block.lines]
    sections += [_first_pass_card(b, words) for b in document.blocks if isinstance(b, FirstPassSummary)]
    rows = [_row(section) for section in [*sections, _footer(document, footer)]]
    rows[-1:-1] = _wifi_rows(document, taken=len(_whole_page(document, rows).encode()))
    return _whole_page(document, rows)


def _whole_page(document: Document, rows: Sequence[str]) -> str:
    preview = _preview(document.summary, document.words)
    return _page(document.title, preview, "".join(rows), language=document.words.language)


def _wifi_rows(document: Document, *, taken: int) -> list[str]:
    # The report gets what the rest of the page leaves; a page without one has no size to keep.
    reports = [block for block in document.blocks if isinstance(block, WifiReport)]
    return [
        _row(section)
        for report in reports
        # The summary, the legend and the line for speakers left out are sections besides the speakers'.
        for section in wifi_sections(report, room=PAGE_BYTES - taken - len(_row("")) * (len(report.speakers) + 3))
    ]


def _page(title: str, preview: str, rows: str, *, language: Language) -> str:
    return (
        f'<!DOCTYPE html><html lang="{language.value}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f'<body class="st-page" style="margin:0;padding:0;background:{_PAGE};">'
        '<div class="st-preview" style="display:none;max-height:0;overflow:hidden;mso-hide:all;font-size:1px;'
        'line-height:1px;">'
        f"{escape(preview)}</div>"
        f'<table role="presentation" class="st-page" width="100%" cellpadding="0" cellspacing="0" '
        f'style="width:100%;background:{_PAGE};"><tr><td class="st-outer" align="center" style="padding:16px 8px;">'
        '<!--[if mso]><table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0">'
        "<tr><td><![endif]-->"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="width:100%;max-width:600px;margin:0 auto;table-layout:fixed;">{rows}</table>'
        "<!--[if mso]></td></tr></table><![endif]-->"
        "</td></tr></table></body></html>"
    )


def _row(content: str) -> str:
    return f'<tr><td style="padding:0 0 12px 0;">{content}</td></tr>'


def _text_style(size: int = 15) -> str:
    return f"font-family:{_FONT};font-size:{size}px;line-height:1.45;color:{_INK};{_WRAP}"


def _summary_items(summary: Summary, words: Words) -> list[tuple[str, str, str]]:
    # (icon markup, words, colour); the words alone are the preview text.
    items: list[tuple[str, str, str]] = []
    if summary.alerts:
        items.append(("!", words.count(summary.alerts, "alert"), _CRITICAL))
    if summary.recoveries:
        items.append((_CHECK, words.say("{count} recovered", count=summary.recoveries), _GOOD))
    if summary.watching is not None:
        watching = words.say("watching {speakers}", speakers=words.count(summary.watching, "speaker"))
        items.append((_DOT, watching, _NEUTRAL))
    if summary.repairs:
        items.append((_REPEAT, words.count(summary.repairs, "repair"), _NEUTRAL))
    items += [("i", note, _NEUTRAL) for note in summary.notes]
    return items


def _preview(summary: Summary, words: Words) -> str:
    items = [item for _, item, _ in _summary_items(summary, words)]
    return " - ".join([*items, words.say("site {site}", site=summary.site)])


def _summary_line(summary: Summary, words: Words) -> str:
    items = [
        f'<span{_dark(colour)} style="color:{colour};font-weight:bold;">{icon}</span> {escape(item)}'
        for icon, item, colour in _summary_items(summary, words)
    ]
    items.append(escape(words.say("site {site}", site=summary.site)))
    return (
        f'<div class="st-body st-ink" style="{_text_style(16)}font-weight:bold;padding:0 4px;">'
        f"{' - '.join(items)}</div>"
    )


def _dark(colour: str) -> str:
    # The neutral grey is too dark for the dark page; the class lightens it there.
    return ' class="st-muted"' if colour == _NEUTRAL else ""


def _cards(document: Document) -> list[tuple[_Card, _Status]]:
    # The watchdog's own notes and the floor's held-back note, in the order the text tells them.
    watchdog = [block for block in document.blocks if isinstance(block, (WatchdogNote, HeldNote))]
    words = document.words
    cards: list[tuple[_Card, _Status]] = []
    if watchdog:
        note = _Card(title=words.say("Watchdog"), entries=[_paragraph(line) for b in watchdog for line in b.lines])
        trouble = any(isinstance(b, WatchdogNote) and b.trouble for b in watchdog)
        cards.append((note, _Status.ALERT if trouble else _Status.OK))
    site = _Card(title=words.say("Site"))
    speakers: dict[str, _Card] = {}
    for block in document.blocks:
        if isinstance(block, Alerts):
            _add_alerts(block, site=site, speakers=speakers, words=words)
    for block in document.blocks:
        if isinstance(block, Repairs):
            _add_repairs(block, speakers=speakers, words=words)
    owned = [site] if site.entries else []
    owned += speakers.values()
    presets = [report for b in document.blocks if isinstance(b, PresetRepairs) for report in b.reports]
    owned += [_preset_repair_card(report, words) for report in presets]
    return cards + [(card, card.status) for card in owned]


def _preset_repair_card(report: PresetRepair, words: Words) -> _Card:
    # One card per account: a preset repair writes the account's copy, which every speaker of the
    # account shares, so it belongs to no single speaker's card.
    say = words.say
    told = [
        say("Written: {written}", written=report.written),
        say("Outcome: {outcome}", outcome=report.outcome),
        *(f"{s.name}: {say(BEFORE_AND_AFTER, before=s.before, after=s.after)}" for s in report.speakers),
        say("Next repair of this account: {when}", when=report.next_repair),
        say("Preset repair: {what}", what=report.latch),
    ]
    lines = "".join(f"<br>{escape(line)}" for line in told)
    hint = "" if report.hint is None else f"<br>{escape(report.hint)}"
    result = escape(say("Preset repair: {what}", what=report.result))
    entry = (
        f'<div style="margin:8px 0 0 0;"><strong>{result}</strong><br>'
        f"{escape(report.sharing)}"
        f'<span class="st-muted" style="color:{_MUTED};font-size:13px;">{lines}</span>{hint}</div>'
    )
    return _Card(
        title=say("Account {account}", account=report.account),
        entries=[entry],
        alerting=report.alerting,
        dry_run=report.dry_run,
    )


def _add_alerts(block: Alerts, *, site: _Card, speakers: dict[str, _Card], words: Words) -> None:
    for group in block.groups:
        for fault in group.faults:
            card = _owner(fault, group.label, site=site, speakers=speakers)
            card.entries.append(_fault_entry(fault, named=card is site, words=words))
            card.alerting = True
        for back in group.recoveries:
            card = _owner(back, group.label, site=site, speakers=speakers)
            card.entries.append(_recovery_entry(back, named=card is site, words=words))


def _owner(record: Fault | Recovery, label: str, *, site: _Card, speakers: dict[str, _Card]) -> _Card:
    # A fault that names no speaker (the service, a station, a notifier, every unreachable speaker
    # at once under unreachable_scope = "site") belongs to the site, as the text groups it.
    if not record.names_a_speaker:
        return site
    return speakers.setdefault(record.subject, _Card(title=record.name, label=label))


def _add_repairs(block: Repairs, *, speakers: dict[str, _Card], words: Words) -> None:
    for report in block.reports:
        card = speakers.setdefault(report.subject, _Card(title=report.speaker))
        card.entries.append(_repair_entry(report, words))
        card.dry_run = card.dry_run or report.dry_run
        card.alerting = card.alerting or not (report.held or report.dry_run)


def _card(entry: tuple[_Card, _Status], words: Words) -> str:
    card, status = entry
    label = f'<br><span class="st-muted" style="color:{_MUTED};font-size:13px;">{escape(card.label)}</span>'
    head = label if card.label else ""
    return _card_frame(title=card.title, label=head, status=status, body="".join(card.entries), words=words)


def _card_frame(*, title: str, label: str, status: _Status, body: str, words: Words) -> str:
    badge = (
        f'<span class="st-badge" style="display:inline-block;background:{status.colour};color:#ffffff;'
        f"font-family:{_FONT};font-size:12px;font-weight:bold;line-height:1.2;padding:3px 8px;"
        f'border-radius:4px;text-align:center;">{status.icon} {escape(words.say(status.word))}</span>'
    )
    return (
        f'<table role="presentation" class="st-card" width="100%" cellpadding="0" cellspacing="0" '
        f'style="width:100%;table-layout:fixed;border-collapse:separate;background:{_CARD};'
        f'border-left:4px solid {status.colour};border-radius:6px;">'
        f'<tr><td class="st-body st-ink" style="padding:12px 8px 4px 14px;{_text_style()}">'
        f'<strong class="st-title">{escape(title)}</strong>{label}</td>'
        '<td width="110" align="right" style="width:110px;padding:12px 12px 4px 0;vertical-align:top;">'
        f"{badge}</td></tr>"
        f'<tr><td colspan="2" class="st-body st-ink" style="padding:0 12px 12px 14px;{_text_style()}">{body}</td></tr>'
        "</table>"
    )


def _fault_entry(fault: Fault, *, named: bool, words: Words) -> str:
    what = f"{fault.name}: {fault.detail}" if named else fault.detail
    if fault.streak > 1:
        stood = words.say("for {passes} passes since {since}", passes=fault.streak, since=fault.since)
    else:
        stood = words.say("since {since}", since=fault.since)
    note = f"{escape(words.say('Repair: {note}', note=fault.repair_note))}<br>" if fault.repair_note else ""
    return (
        f'<div style="margin:8px 0 0 0;"><strong>{escape(what)}</strong><br>'
        f'<span class="st-muted" style="color:{_MUTED};font-size:13px;">'
        f"{escape(words.say(fault.kind.value))} - {escape(stood)}</span><br>"
        f"{note}{escape(words.say('Fix: {fix}', fix=words.own_text(fault.fix)))}</div>"
    )


def _recovery_entry(back: Recovery, *, named: bool, words: Words) -> str:
    who = f"{back.name}: " if named else ""
    what = words.say("{kind} fine again", kind=words.say(back.kind.value))
    when = ""
    if back.at is not None:
        at = escape(words.say("at {when}", when=back.at))
        when = f' <span class="st-muted" style="color:{_MUTED};">{at}</span>'
    return (
        f'<div style="margin:8px 0 0 0;"><span style="color:{_GOOD};font-weight:bold;">{_CHECK}</span> '
        f"{escape(who)}{escape(what)}{when}</div>"
    )


def _repair_entry(report: Repair, words: Words) -> str:
    say = words.say
    told = [
        say("Clock before: {clock}", clock=report.clock_before),
        say("Tried: {tried}", tried=report.tried),
        say("Source used: {source}", source=report.source),
        say("Clock after: {clock}", clock=report.clock_after),
        say("Next attempt: {when}", when=report.next_attempt),
    ]
    lines = "".join(f"<br>{escape(line)}" for line in told)
    fix = "" if report.fix is None else f"<br>{escape(say('Fix: {fix}', fix=report.fix))}"
    return (
        f'<div style="margin:8px 0 0 0;"><strong>{escape(say("Repair: {note}", note=report.result))}</strong>'
        f'<span class="st-muted" style="color:{_MUTED};font-size:13px;">{lines}</span>{fix}</div>'
    )


def _first_pass_card(summary: FirstPassSummary, words: Words) -> str:
    cell = f"padding:4px 6px 4px 0;text-align:left;vertical-align:top;{_WRAP}"
    head = "".join(
        f'<th class="st-muted" style="{cell}color:{_MUTED};font-size:13px;">{escape(words.say(h))}</th>'
        for h in _HEADER
    )
    rows = "".join(
        f'<tr><td style="{cell}">{escape(group.label)}</td><td style="{cell}">{escape(taken.name)}</td>'
        f'<td style="{cell}">{taken.presets}</td></tr>'
        for group in summary.groups
        for taken in group.speakers
    )
    table = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="width:100%;table-layout:fixed;border-collapse:collapse;margin:8px 0 0 0;">'
        f"<tr>{head}</tr>{rows}</table>"
        if rows
        else _paragraph(words.say("None taken yet."))
    )
    held = words.say("Not yet taken: {names}", names=", ".join(summary.missing))
    body = table + (_paragraph(held) if summary.missing else "")
    title = words.say("Last-known-good")
    return _card_frame(title=title, label="", status=_Status.WATCHING, body=body, words=words)


def _paragraph(line: str) -> str:
    # Inside a card: it inherits the card cell's font, colour and dark-mode class.
    return f'<div style="margin:8px 0 0 0;">{escape(line)}</div>'


def _remark(line: str) -> str:
    # Outside every card nothing above sets a font or a colour, so a remark carries the page's own,
    # with the class the dark variant lightens; bare, it shows black on the dark page.
    return f'<div class="st-body st-ink" style="{_text_style()}padding:0 4px;">{escape(line)}</div>'


def _footer(document: Document, footer: MailFooter) -> str:
    say = document.words.say
    table = f"[watchdog.messages.{footer.notifier}]"
    if document.parts:
        keys = ", ".join(part.value for part in MessagePart if part in document.parts)
        stop = "To stop these parts reaching {notifier}, set them to never in {table}: {keys}."
        # A level changed without a file wins, so the advice to edit the file alone could do nothing.
        changed = say(
            "`soundtouch-watchdog settings list` shows levels changed without a file; they win over the file."
        )
        switches = f"{say(stop, notifier=footer.notifier, table=table, keys=keys)} {changed}"
    elif any(isinstance(block, HeldNote) for block in document.blocks):
        # A held-back note alone: no switch governs it, the limit it reports does.
        switches = say(
            "This note is sent whatever {table} switches off; [watchdog.alerts] min_interval_s sets the limit "
            "it reports, 0 sends every message at once.",
            table=table,
        )
    else:
        switches = say("A test message: it is sent whatever {table} switches off.", table=table)
    origin = say("soundtouch-watchdog {version} on {host}.", version=footer.version, host=footer.host)
    return (
        f'<div class="st-muted" style="font-family:{_FONT};font-size:12px;line-height:1.5;color:{_MUTED};'
        f'{_WRAP}padding:4px 4px 0 4px;">{escape(origin)}<br>{escape(switches)}</div>'
    )
