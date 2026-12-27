"""The HTML part: one card per speaker, the site and the watchdog first, every value escaped.

The documents come from the real composers, and the page is read back with the standard library's
``html.parser``, card by card: what a reader sees, not the markup it is written in. No byte-for-byte
snapshot: the layout may change, what each card says may not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import UTC
from html.parser import HTMLParser
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.notifiers import html_mail
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs
from soundtouch_watchdog.domain.account_report import owed_account_reports, with_account_reports
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import owed_reports, with_clock_reports
from soundtouch_watchdog.domain.digest import DigestContext, Message, VersionChange, compose_digest
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor, with_held_note
from soundtouch_watchdog.domain.mail_document import (
    AlertGroup,
    Alerts,
    Block,
    Document,
    Fault,
    FirstPassSummary,
    Note,
    Recovery,
    Repair,
    Repairs,
    Summary,
    Taken,
    TakenGroup,
    WatchdogNote,
)
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, fold, record_delivery
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.self_report import CorruptReport, SelfNotes, compose_test_alert, with_self_notes
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.spoken_message import spoken_document
from soundtouch_watchdog.domain.watch import AlertKey, KeyState

K = FindingKind
T0 = 1_789_998_000  # 2026-09-21 13:40 UTC
ACCOUNT = "3a1f9c0e8b2d4f6a8c0e2b4d6f8a1c3e"
KITCHEN, HALL, BATH, GARAGE = "F0F000000001", "F0F000000003", "F0F000000002", "F0F000000004"
CONTEXT = DigestContext(
    site="home", accounts={KITCHEN: ACCOUNT, HALL: ACCOUNT, BATH: ACCOUNT}, account_ending_chars=4, tz=UTC
)
FOOTER = MailFooter(host="pi", version="9.9.9", notifier="email")


@dataclass
class _Card:
    title: str = ""
    badge: str = ""
    text: str = ""


@dataclass
class _Page(HTMLParser):
    """Each ``st-card`` table's title, badge and text, in page order; the preview; the visible text outside cards."""

    cards: list[_Card] = field(default_factory=lambda: [])
    preview: str = ""
    outside: str = ""
    _skip: str = ""
    _card: _Card | None = None
    _depth: int = 0
    _into: str = ""

    def __post_init__(self) -> None:
        super().__init__(convert_charrefs=True)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = (dict(attrs).get("class") or "").split()
        if tag in ("title", "style") or "st-preview" in classes:
            self._skip = tag
        if tag == "table" and self._card is not None:
            self._depth += 1
        elif tag == "table" and "st-card" in classes:
            self._card, self._depth = _Card(), 1
        if self._card is not None and ("st-title" in classes or "st-badge" in classes):
            self._into = "title" if "st-title" in classes else "badge"

    def handle_endtag(self, tag: str) -> None:
        if tag == self._skip:
            self._skip = ""
        if tag in ("strong", "span"):
            self._into = ""
        if tag == "table" and self._card is not None:
            self._depth -= 1
            if self._depth == 0:
                self.cards.append(self._card)
                self._card = None

    def handle_data(self, data: str) -> None:
        if self._skip == "div":
            self.preview += data
            return
        if self._skip:
            return
        if self._card is None:
            self.outside += data
            return
        self._card.text += data
        if self._into == "title":
            self._card.title += data
        elif self._into == "badge":
            self._card.badge += data


def _read(page: str) -> _Page:
    parsed = _Page()
    parsed.feed(page)
    parsed.close()
    return parsed


class _Enclosing(HTMLParser):
    """The class and style of the innermost open element around the first text holding ``needle``."""

    _VOID = frozenset({"br", "meta", "hr", "img", "input", "link"})

    def __init__(self, needle: str) -> None:
        super().__init__(convert_charrefs=True)
        self._needle = needle
        self._open: list[dict[str, str | None]] = []
        self.found: dict[str, str | None] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self._VOID:
            self._open.append(dict(attrs))

    def handle_endtag(self, tag: str) -> None:
        if tag not in self._VOID and self._open:
            self._open.pop()

    def handle_data(self, data: str) -> None:
        if self.found is None and self._needle in data and self._open:
            self.found = self._open[-1]


def _enclosing(page: str, needle: str) -> dict[str, str | None]:
    parsed = _Enclosing(needle)
    parsed.feed(page)
    parsed.close()
    assert parsed.found is not None, f"no element holds {needle!r}"
    return parsed.found


def _folded(*alerting: Finding, recovered: tuple[Finding, ...] = ()) -> Folded:
    keys = {AlertKey.of(f): replace(KeyState.first(f, now=T0), streak=3) for f in alerting}
    for finding in recovered:
        keys[AlertKey.of(finding)] = replace(KeyState.first(finding, now=T0), streak=0, alerted=True, cleared_at=T0)
    return Folded(
        keys=keys,
        alerts=tuple(sorted(AlertKey.of(f) for f in alerting)),
        recoveries=tuple(sorted(AlertKey.of(f) for f in recovered)),
        pending=(),
        recheck_at=None,
    )


def _document_of(message: Message | None) -> Document:
    assert message is not None
    assert message.document is not None
    return message.document


def _page(message: Message | None) -> _Page:
    assert message is not None
    assert message.document is not None
    return _read(render_html(message.document, footer=FOOTER))


def _digest_findings() -> tuple[tuple[Finding, ...], tuple[Finding, ...]]:
    alerting = (
        Finding(K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", "no answer on /health"),
        Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing"),
        Finding(K.UNREACHABLE, KITCHEN, "Kitchen", "did not answer"),
    )
    return alerting, (Finding(K.UNREACHABLE, HALL, "Hall", "did not answer"),)


def _digest() -> Message | None:
    alerting, recovered = _digest_findings()
    return compose_digest(_folded(*alerting, recovered=recovered), CONTEXT)


def test_each_speaker_gets_one_card_after_the_site_card_with_its_status_faults_and_fixes() -> None:
    page = _page(_digest())
    assert [(card.title, card.badge.split()[-1]) for card in page.cards] == [
        ("Site", "ALERT"),
        ("Kitchen", "ALERT"),
        ("Hall", "OK"),
    ]
    site, kitchen, hall = page.cards
    assert "AfterTouch service: no answer on /health" in site.text
    assert f"Fix: {K.SERVICE_DOWN.fix}" in site.text
    for detail, kind in (("button(s) 3 missing", K.SHORT), ("did not answer", K.UNREACHABLE)):
        assert detail in kitchen.text
        assert f"Fix: {kind.fix}" in kitchen.text
    assert "for 3 passes since 2026-09-21 13:40 UTC" in kitchen.text
    assert "Account ...1c3e" in kitchen.text
    assert "unreachable fine again" in hall.text


def _site_scope_folds() -> tuple[Folded, Folded]:
    # unreachable_scope = "site": two speakers away fold into one site key, then every speaker answers.
    policy = AlertPolicy(
        thresholds=dict.fromkeys(K, 1), cooldown_s=3600, confirm_hold_s=0, unreachable_scope=UnreachableScope.SITE
    )
    every_kind = frozenset(K)

    def seen(*, every_speaker_read: bool) -> Observed:
        speakers: dict[str, frozenset[FindingKind]] = dict.fromkeys((KITCHEN, HALL, BATH), every_kind)
        return Observed(
            speakers=speakers,
            device_list=True,
            registry=True,
            registry_read=True,
            stations=frozenset(),
            pinned=None,
            all_speakers_read=every_speaker_read,
        )

    away = (Finding(K.UNREACHABLE, HALL, "Hall", "did not answer"), Finding(K.UNREACHABLE, BATH, "Bath", "refused"))
    down = fold({}, away, seen(every_speaker_read=False), now=T0 - 600, policy=policy)
    keys = record_delivery(down.keys, down, alerts=down.alerts, recoveries=(), now=T0 - 600)
    return down, fold(keys, (), seen(every_speaker_read=True), now=T0, policy=policy)


def test_the_site_wide_unreachable_alert_and_its_recovery_go_into_the_site_card() -> None:
    down, back = _site_scope_folds()
    alert = _page(compose_digest(down, CONTEXT))
    assert [(card.title, card.badge.split()[-1]) for card in alert.cards] == [("Site", "ALERT")]
    assert "Speakers: Bath, Hall (Bath: refused; Hall: did not answer)" in alert.cards[0].text
    assert f"Fix: {K.UNREACHABLE.fix}" in alert.cards[0].text
    recovered = _page(compose_digest(back, CONTEXT))
    assert [(card.title, card.badge.split()[-1]) for card in recovered.cards] == [("Site", "OK")]
    assert "Speakers: unreachable fine again" in recovered.cards[0].text


def test_the_summary_line_and_the_hidden_preview_count_what_the_mail_holds() -> None:
    page = _page(_digest())
    # A speaker's two faults are two alerts; the preview has the words, the summary line icons too.
    assert page.preview == "3 alerts - 1 recovered - site home"
    assert page.outside.startswith(f"! 3 alerts - {chr(0x2713)} 1 recovered - site home")


def test_the_watchdog_card_comes_first_and_is_an_alert_when_the_state_was_corrupt() -> None:
    notes = SelfNotes(corrupt=CorruptReport(moved_to="/s.corrupt", found_at=T0), recovered=True)
    page = _page(with_self_notes(_digest(), notes=notes, site="home", tz=UTC))
    first = page.cards[0]
    assert (first.title, first.badge.split()[-1]) == ("Watchdog", "ALERT")
    assert "moved aside to /s.corrupt" in first.text
    assert "Passes complete again." in first.text


def test_a_test_message_is_one_ok_watchdog_card_and_its_footer_names_no_switch() -> None:
    page = _page(compose_test_alert(site="home", host="pi", notifier="email", at=T0, tz=UTC))
    assert [(card.title, card.badge.split()[-1]) for card in page.cards] == [("Watchdog", "OK")]
    assert "it is sent whatever [watchdog.messages.email] switches off" in page.outside


def _held_floor() -> MessageFloor:
    return MessageFloor(last_sent_at=T0 - 3000).holding("[home] soundtouch-watchdog: started", at=T0 - 2400)


def test_a_held_back_note_alone_is_an_ok_watchdog_card_whose_footer_names_the_limit() -> None:
    page = _page(with_held_note(None, _held_floor(), site="home", interval_s=3600, tz=UTC))
    assert [(card.title, card.badge.split()[-1]) for card in page.cards] == [("Watchdog", "OK")]
    assert "Held back by the limit of one message every 60 min: 1 message" in page.cards[0].text
    assert "None of it is still open." in page.cards[0].text
    assert page.preview == "1 message held back - site home"
    # No switch governs the note, and it is no test message.
    assert "test message" not in page.outside
    assert "[watchdog.alerts] min_interval_s" in page.outside


def test_a_held_back_note_heads_the_watchdog_card_of_the_message_it_rides_ahead_of() -> None:
    notes = SelfNotes(recovered=True, failed_in_a_row=3)
    noted = with_self_notes(_digest(), notes=notes, site="home", tz=UTC)
    page = _page(with_held_note(noted, _held_floor(), site="home", interval_s=3600, tz=UTC))
    first = page.cards[0]
    assert first.title == "Watchdog"
    held, recovered = first.text.index("Held back by the limit"), first.text.index("Passes complete again")
    assert held < recovered
    assert [card.title for card in page.cards[1:]] == ["Site", "Kitchen", "Hall"]
    assert page.preview.endswith("passes complete again - 1 message held back - site home")
    assert "set them to never in [watchdog.messages.email]: alerts, recoveries, passes_complete_again." in page.outside


def test_a_repair_goes_into_its_speaker_s_card_and_a_speaker_with_only_a_repair_gets_its_own() -> None:
    refused = ClockRepairRecord(
        at=T0,
        result=ClockRepairResult.NOT_CONNECTED,
        clock_before=None,
        source=None,
        clock_after=None,
        detail="ssh: connect timed out",
        reported=False,
        fix="ssh-keygen -R 192.0.2.1",
    )
    held = replace(refused, result=ClockRepairResult.HELD, source="ntp.example", fix=None, detail="ntp rc 0")
    names = {KITCHEN: "Kitchen", BATH: "Bath", GARAGE: "Garage"}
    reports = owed_reports({KITCHEN: refused, BATH: held, GARAGE: refused}, names=names, window_s=60)
    page = _page(with_clock_reports(_digest(), reports, site="home", tz=UTC))
    by_title = {card.title: card for card in page.cards}
    assert "Repair: not-connected" in by_title["Kitchen"].text
    assert "Fix: ssh-keygen -R 192.0.2.1" in by_title["Kitchen"].text
    assert [card.title for card in page.cards].count("Kitchen") == 1
    assert by_title["Bath"].badge.split()[-1] == "OK"
    assert "Repair: held" in by_title["Bath"].text
    # Garage has no fault: only its failed repair can make its card an alert.
    assert by_title["Garage"].badge.split()[-1] == "ALERT"


def test_a_card_whose_only_unheld_repairs_are_dry_runs_is_neutral_not_ok_and_not_an_alert() -> None:
    dry = ClockRepairRecord(
        at=T0,
        result=ClockRepairResult.DRY_RUN,
        clock_before=1_420_070_405,
        source=None,
        clock_after=None,
        detail="would run ntpd -q -n over ssh",
        reported=False,
    )
    refused = replace(dry, result=ClockRepairResult.NOT_CONNECTED, detail="ssh: connect timed out")
    held = replace(dry, result=ClockRepairResult.HELD, source="ntp.example", clock_after=T0 + 5, detail="ntp rc 0")
    records = {BATH: dry, GARAGE: refused, HALL: held, KITCHEN: dry}
    names = {KITCHEN: "Kitchen", BATH: "Bath", GARAGE: "Garage", HALL: "Hall"}
    short = compose_digest(_folded(Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing")), CONTEXT)
    reports = owed_reports(records, names=names, window_s=60)
    page = _page(with_clock_reports(short, reports, site="home", tz=UTC))
    # The badge's words without its icon.
    status = {card.title: card.badge.split(maxsplit=1)[1] for card in page.cards}
    # Owner decisions P4 and 2026-12-05: a dry run changed nothing, so it is neither fixed (OK) nor
    # broken (ALERT); its grey badge says what it was, DRY RUN, in the neutral WATCHING colour.
    assert status == {"Kitchen": "ALERT", "Bath": "DRY RUN", "Garage": "ALERT", "Hall": "OK"}
    colours = _StatusColours()
    colours.feed(render_html(_document_of(with_clock_reports(short, reports, site="home", tz=UTC)), footer=FOOTER))
    first_pass = _StatusColours()
    first_pass.feed(render_html(_document_of(compose_digest(_folded(), CONTEXT, first_pass={})), footer=FOOTER))
    assert dict(colours.badges)["RUN"] == dict(first_pass.badges)["WATCHING"]
    bath = next(card for card in page.cards if card.title == "Bath")
    assert "Repair: dry-run" in bath.text


def test_a_preset_repair_gets_one_card_per_account_badged_by_its_outcome() -> None:
    held = AccountRepairRecord(
        at=T0,
        result=RepairResult.HELD,
        target=KITCHEN,
        writes=(),
        before={KITCHEN: (), BATH: ()},
        after={KITCHEN: (), BATH: ()},
        pending_verify=(),
        detail="every speaker of the account holds the written buttons",
    )
    records = {"1000001": held, "2000002": replace(held, result=RepairResult.DID_NOT_HOLD)}
    reports = owed_account_reports(
        AccountRepairs(records=records, views={}),
        names={KITCHEN: "Kitchen", BATH: "Bath"},
        window_s=60,
        ending_chars=4,
    )
    page = _page(with_account_reports(_digest(), reports, site="home", tz=UTC))
    by_title = {card.title: card for card in page.cards}
    assert by_title["Account ...0001"].badge.split()[-1] == "OK"
    assert by_title["Account ...0002"].badge.split()[-1] == "ALERT"
    assert "Preset repair: held" in by_title["Account ...0001"].text
    assert "Preset sharing is account-wide" in by_title["Account ...0001"].text
    assert "2 repairs" in page.preview


#: A repair report alone, one per way a repair ends with a report owed: a given-up not-verified
#: repair (no speaker pending any more) among them.
_ENDED_ALONE = (
    RepairResult.HELD,
    RepairResult.DID_NOT_HOLD,
    RepairResult.SPREAD,
    RepairResult.INTERRUPTED,
    RepairResult.NOT_VERIFIED,
)


@pytest.mark.parametrize("result", _ENDED_ALONE, ids=[result.value for result in _ENDED_ALONE])
def test_a_preset_repair_card_alerts_exactly_when_its_message_is_urgent(result: RepairResult) -> None:
    # One rule for "this report asks a person to act": the card's ALERT badge and the message's
    # urgency. A given-up repair that latches nothing is no ALERT in a mail that is not urgent.
    record = AccountRepairRecord(
        at=T0,
        result=result,
        target=KITCHEN,
        writes=(),
        before={KITCHEN: (), BATH: ()},
        after={KITCHEN: ()},
        pending_verify=(),
        detail="what the repair did",
    )
    reports = owed_account_reports(
        AccountRepairs(records={"1000001": record}, views={}),
        names={KITCHEN: "Kitchen", BATH: "Bath"},
        window_s=60,
        ending_chars=4,
    )
    message = with_account_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    card = next(card for card in _page(message).cards if card.title == "Account ...0001")
    assert (card.badge.split()[-1] == "ALERT") is message.urgent


def test_the_first_pass_summary_is_a_watching_card_naming_who_is_still_missing() -> None:
    message = compose_digest(_folded(), CONTEXT, first_pass={})
    page = _page(message)
    assert [(card.title, card.badge.split()[-1]) for card in page.cards] == [("Last-known-good", "WATCHING")]
    assert "None taken yet." in page.cards[0].text
    assert f"Not yet taken: {KITCHEN}, {BATH}, {HALL}" in page.cards[0].text


def test_a_remark_is_set_in_the_page_s_ink_and_font_so_dark_mode_can_lighten_it() -> None:
    # A remark sits outside every card, so nothing above it gives it a font or a colour of its own.
    context = replace(CONTEXT, version_change=VersionChange(old="1.0", new="2.0", at=T0 - 60))
    message = compose_digest(_folded(Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing")), context)
    assert message is not None
    assert message.document is not None
    page = render_html(message.document, footer=FOOTER)
    remark = _enclosing(page, "The AfterTouch service changed from 1.0 to 2.0")
    assert "st-ink" in (remark.get("class") or "").split()
    assert "font-family:-apple-system,'Segoe UI'" in (remark.get("style") or "")


#: Markup, an ampersand and both quotes: what a name must never add to the page.
HOSTILE = "<script>x</script> & \"q\" 'a' <b>"
#: Every string field the renderer writes, and how often the hostile string shows through it as text.
WHERE_IT_SHOWS: tuple[tuple[str, int], ...] = (
    ("the title, in <title>", 1),
    ("the site and a summary note, in the hidden preview", 2),
    ("the site and a summary note, in the summary line", 2),
    ("the watchdog note", 1),
    ("the site card's fault: its name, detail and since", 3),
    ("the site card's recovery: its name and at", 2),
    ("a speaker's fault: its card title, its group label, detail and since", 4),
    ("a speaker's recovery: its card title, its group label and at", 3),
    ("a repair: its speaker, result, the five values and its fix", 8),
    ("the remark", 1),
    ("the first-pass summary: group label, taken name and two missing names", 4),
    ("the footer: host and version, and the notifier twice", 4),
)


class _Texts(HTMLParser):
    """Every text node of a page outside ``<style>``: as written (``raw``) or as a reader sees it."""

    def __init__(self, *, raw: bool) -> None:
        super().__init__(convert_charrefs=not raw)
        self.chunks: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._in_style = self._in_style or tag == "style"

    def handle_endtag(self, tag: str) -> None:
        self._in_style = self._in_style and tag != "style"

    def handle_data(self, data: str) -> None:
        if not self._in_style:
            self.chunks.append(data)


def _texts(page: str, *, raw: bool) -> list[str]:
    parsed = _Texts(raw=raw)
    parsed.feed(page)
    parsed.close()
    return parsed.chunks


def _hostile_repair() -> Repair:
    return Repair(
        subject=BATH,
        speaker=HOSTILE,
        result=HOSTILE,
        held=False,
        dry_run=False,
        clock_before=HOSTILE,
        tried=HOSTILE,
        fix=HOSTILE,
        source=HOSTILE,
        clock_after=HOSTILE,
        next_attempt=HOSTILE,
    )


def _hostile_alerts() -> Alerts:
    site_fault = Fault(
        subject=SERVICE_SUBJECT, name=HOSTILE, kind=K.SERVICE_DOWN, detail=HOSTILE, since=HOSTILE, streak=2
    )
    fault = Fault(subject=KITCHEN, name=HOSTILE, kind=K.SHORT, detail=HOSTILE, since=HOSTILE, streak=1)
    site = AlertGroup(
        label="Site",
        faults=(site_fault,),
        recoveries=(Recovery(subject="notifier:x", name=HOSTILE, kind=K.NOTIFIER_FAILING, at=HOSTILE),),
    )
    account = AlertGroup(
        label=HOSTILE,
        faults=(fault,),
        recoveries=(Recovery(subject=HALL, name=HOSTILE, kind=K.UNREACHABLE, at=HOSTILE),),
    )
    return Alerts(groups=(site, account))


def _hostile_document() -> Document:
    taken = TakenGroup(label=HOSTILE, speakers=(Taken(name=HOSTILE, presets=2),))
    blocks: tuple[Block, ...] = (
        WatchdogNote(lines=(HOSTILE,), trouble=True),
        _hostile_alerts(),
        Repairs(reports=(_hostile_repair(),)),
        Note((HOSTILE,)),
        FirstPassSummary(groups=(taken,), missing=(HOSTILE, HOSTILE)),
    )
    summary = Summary(site=HOSTILE, alerts=2, recoveries=2, watching=3, repairs=1, notes=(HOSTILE,))
    return Document(title=HOSTILE, summary=summary, blocks=blocks, parts=frozenset({MessagePart.ALERTS}))


def test_every_value_is_escaped_so_no_field_can_add_markup_or_a_quote() -> None:
    page = render_html(_hostile_document(), footer=MailFooter(host=HOSTILE, version=HOSTILE, notifier=HOSTILE))
    assert "<script" not in page
    assert "<b>" not in page
    # As written, no text holds a character escape() replaces: the fix texts' own quotes included.
    assert [chunk for chunk in _texts(page, raw=True) if any(c in chunk for c in "<>\"'")] == []
    seen = "".join(_texts(page, raw=False)).count(HOSTILE)
    assert seen == sum(count for _, count in WHERE_IT_SHOWS)


def _held_repair_of_kitchen() -> Repair:
    return Repair(
        subject=KITCHEN,
        speaker="Kitchen",
        result="held",
        held=True,
        dry_run=False,
        clock_before="2015-01-01",
        tried="ntp.example rc 0",
        fix=None,
        source="ntp.example",
        clock_after="now",
        next_attempt="later",
    )


def test_a_held_repair_does_not_clear_the_alert_of_a_fault_on_the_same_speaker() -> None:
    fault = Fault(subject=KITCHEN, name="Kitchen", kind=K.SHORT, detail="button(s) 3 missing", since="now", streak=1)
    blocks: tuple[Block, ...] = (
        Alerts(groups=(AlertGroup(label="Account", faults=(fault,)),)),
        Repairs(reports=(_held_repair_of_kitchen(),)),
    )
    document = Document(title="t", summary=Summary(site="home", alerts=1, repairs=1), blocks=blocks)
    page = _read(render_html(document, footer=FOOTER))
    assert [(card.title, card.badge.split()[-1]) for card in page.cards] == [("Kitchen", "ALERT")]
    assert "Repair: held" in page.cards[0].text


def test_a_recovery_with_no_time_says_no_none_and_no_dangling_at() -> None:
    back = Recovery(subject=HALL, name="Hall", kind=K.UNREACHABLE, at=None)
    blocks: tuple[Block, ...] = (Alerts(groups=(AlertGroup(label="Account", recoveries=(back,)),)),)
    document = Document(title="t", summary=Summary(site="home", recoveries=1), blocks=blocks)
    [hall] = _read(render_html(document, footer=FOOTER)).cards
    assert hall.text.endswith("unreachable fine again")
    assert "None" not in hall.text
    assert " at" not in hall.text


def test_the_footer_names_the_host_the_version_and_the_switches_of_the_parts_in_the_mail() -> None:
    page = _page(_digest())
    assert "soundtouch-watchdog 9.9.9 on pi." in page.outside
    assert "set them to never in [watchdog.messages.email]: alerts, recoveries." in page.outside


@pytest.mark.parametrize(
    ("language", "sentence"),
    [
        ("en", "`soundtouch-watchdog settings list` shows levels changed without a file; they win over the file."),
        (
            "de",
            "Sieh mit `soundtouch-watchdog settings list` nach, welche Stufen ohne Datei geändert wurden: "
            "Sie gelten vor der Datei.",
        ),
        (
            "es",
            "Mira con `soundtouch-watchdog settings list` qué niveles se han cambiado sin archivo: "
            "prevalecen sobre el archivo.",
        ),
        (
            "fr",
            "Regarde avec `soundtouch-watchdog settings list` quels niveaux ont été modifiés sans fichier : "
            "ils l'emportent sur le fichier.",
        ),
        (
            "it",
            "Guarda con `soundtouch-watchdog settings list` quali livelli sono stati modificati senza file: "
            "prevalgono sul file.",
        ),
        (
            "ru",
            "`soundtouch-watchdog settings list` покажет уровни, изменённые без файла: они важнее файла.",
        ),
    ],
)
def test_the_footer_says_where_levels_changed_without_a_file_are_shown(language: str, sentence: str) -> None:
    document = spoken_document(_document_of(_digest()), words_of(Language(language)))
    page = _read(render_html(document, footer=FOOTER))
    # After the advice to edit the file, which such a level would make useless.
    assert page.outside.rstrip().endswith(f": alerts, recoveries. {sentence}")


def test_the_page_fetches_nothing_and_keeps_outlook_on_a_fixed_600_px_column() -> None:
    message = _digest()
    assert message is not None
    assert message.document is not None
    page = render_html(message.document, footer=FOOTER)
    assert "<img" not in page
    assert "<script" not in page
    assert "http" not in page.split("<body", 1)[0]  # no stylesheet or font link in the head
    assert '<!--[if mso]><table role="presentation" width="600"' in page
    assert "max-width:600px" in page


class _StatusColours(HTMLParser):
    """Each card's badge word with its badge background and the colour of the bar down its edge."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.bars: list[str] = []
        self.badges: list[tuple[str, str]] = []
        self._badge: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        classes, style = (found.get("class") or "").split(), found.get("style") or ""
        if "st-card" in classes:
            self.bars.append(re.findall(r"border-left:4px solid (#[0-9a-f]{6})", style)[0])
        if "st-badge" in classes:
            self._badge = re.findall(r"background:(#[0-9a-f]{6})", style)[0]

    def handle_data(self, data: str) -> None:
        if self._badge is not None:
            self.badges.append((data.rsplit(maxsplit=1)[-1], self._badge))
            self._badge = None


def _contrast(colour: str, against: str) -> float:
    # WCAG 2 relative luminance and contrast ratio.
    def luminance(hex_colour: str) -> float:
        channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(colour), luminance(against)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_every_status_badge_reads_white_on_its_colour_and_its_bar_has_the_same_colour() -> None:
    alerting, recovered = _digest_findings()
    message = compose_digest(_folded(*alerting, recovered=recovered), CONTEXT, first_pass={})
    assert message is not None
    assert message.document is not None
    colours = _StatusColours()
    colours.feed(render_html(message.document, footer=FOOTER))
    assert sorted({word for word, _ in colours.badges}) == ["ALERT", "OK", "WATCHING"]
    assert [colour for _, colour in colours.badges] == colours.bars
    for word, colour in colours.badges:
        # The badge text is white: WCAG AA for normal text asks 4.5:1 (the owner chose #087f08 for OK).
        assert _contrast(colour, "#ffffff") >= 4.5, (word, colour)
    assert ("OK", "#087f08") in colours.badges


def test_a_badge_of_two_words_may_break_so_a_long_translation_stays_inside_the_phone_s_width() -> None:
    # The badge column is 110 px wide on every screen. On one line, "SOTTO CONTROLLO" (Italian for WATCHING)
    # stood out of it and made the whole mail wider than a phone.
    alerting, recovered = _digest_findings()
    message = compose_digest(_folded(*alerting, recovered=recovered), CONTEXT, first_pass={})
    assert message is not None
    assert message.document is not None
    page = render_html(message.document, footer=FOOTER)
    badges = re.findall(r'<span class="st-badge" style="([^"]*)"', page)
    assert badges
    assert not [style for style in badges if "nowrap" in style]


def test_the_renderer_s_source_is_ascii_so_every_glyph_is_a_character_reference() -> None:
    source = Path(html_mail.__file__).read_bytes()
    assert source.isascii()
    message = _digest()
    assert message is not None
    assert message.document is not None
    assert "&#10003;" in render_html(message.document, footer=FOOTER)
