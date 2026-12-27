"""A finished message is put into the owner's language, its names left alone."""

from __future__ import annotations

import logging
from dataclasses import fields, is_dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.memory.serve import SpyNotifier
from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.application.alert_trial import AlertTrial, run_alert_trial
from soundtouch_watchdog.application.delivery import deliver_each
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages
from soundtouch_watchdog.domain import spoken_message
from soundtouch_watchdog.domain.digest import FIELD_LIMIT, Message, clean_field
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.mail_document import (
    AlertGroup,
    Alerts,
    Document,
    Fault,
    Note,
    PresetRepair,
    PresetRepairs,
    Recovery,
    Repair,
    Repairs,
    SpeakerPresets,
    Summary,
    WatchdogNote,
)
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.spoken import ENGLISH, Language, Words
from soundtouch_watchdog.domain.spoken_message import spoken, spoken_document
from soundtouch_watchdog.domain.text import clip
from soundtouch_watchdog.domain.wifi_report import WifiReport

if TYPE_CHECKING:
    from collections.abc import Iterator

    from soundtouch_watchdog.domain.notify import SendOutcome

pytestmark = pytest.mark.os_agnostic

GERMAN = Words(
    language=Language.DE,
    texts={
        "[{site}] soundtouch-watchdog: {what:s}": "[{site}] soundtouch-watchdog: {what}",
        "Site": "Standort",
        "started": "gestartet",
        "no answer from {where}": "keine Antwort von {where}",
        "notifier {name}": "Meldeweg {name}",
    },
    nouns={"alert": {"one": "Alarm", "other": "Alarme"}},
    decimal=",",
)
PREVIEW = PreviewContext(site="home", host="pi", now=1_796_360_400, tz=UTC, account_ending_chars=4)


class _MarkingWords(Words):
    def recognised(self, text: str) -> str | None:
        return f"<{text}>"

    def sentence(self, text: str) -> str:
        return f"<{text}>"


class _SameWords(Words):
    def recognised(self, text: str) -> str | None:
        return text

    def sentence(self, text: str) -> str:
        return text


def _message(*blocks: Any, title: str = "[Site] soundtouch-watchdog: started") -> Message:
    document = Document(title=title, summary=Summary(site="Site", notes=("started",)), blocks=blocks)
    return Message(subject=title, body=render_text(document), urgent=True, document=document)


def _fault(name: str, kind: FindingKind = FindingKind.UNREACHABLE, *, subject: str = "A0B000000001") -> Fault:
    return Fault(subject=subject, name=name, kind=kind, detail="no answer from Site", since="now", streak=1)


def _document(message: Message) -> Document:
    assert message.document is not None
    return message.document


def test_english_is_the_same_message() -> None:
    message = _message(Note(("started",)))
    assert spoken(message, ENGLISH).message is message
    assert spoken_document(_document(message), ENGLISH) is message.document


@pytest.mark.parametrize("sample", sample_messages(PREVIEW), ids=lambda sample: sample.name)
def test_words_that_change_nothing_leave_a_document_as_it_was(sample: Any) -> None:
    # A field the translation forgot, emptied or named anew shows here.
    same = _SameWords(language=Language.DE, texts={}, nouns={}, decimal=",")
    document = sample.document
    told = spoken_document(document, same)
    blocks = tuple(replace(block, words=ENGLISH) if isinstance(block, WifiReport) else block for block in told.blocks)
    assert replace(told, words=ENGLISH, blocks=blocks) == document


def test_the_subject_the_blocks_and_the_text_are_said_and_the_site_keeps_its_name() -> None:
    told = spoken(_message(WatchdogNote(lines=("  started",), trouble=True)), GERMAN).message
    assert told.subject == "[Site] soundtouch-watchdog: gestartet"
    assert told.body == "  gestartet"
    assert told.urgent
    document = _document(told)
    assert (document.title, document.words, document.summary.site) == (told.subject, GERMAN, "Site")
    assert document.summary.notes == ("gestartet",)


def test_a_speaker_named_like_a_word_of_the_watchdog_keeps_its_name() -> None:
    back = Recovery(subject="A0B000000001", name="Site", kind=FindingKind.UNREACHABLE, at=None)
    group = AlertGroup(label="Site", faults=(_fault("Site"),), recoveries=(back,))
    [block] = _document(spoken(_message(Alerts((group,))), GERMAN).message).blocks
    [told] = cast("Alerts", block).groups
    assert (told.label, told.faults[0].name, told.recoveries[0].name) == ("Standort", "Site", "Site")
    assert told.faults[0].detail == "keine Antwort von Site"


def test_what_is_no_speaker_is_named_in_the_language() -> None:
    fault = _fault("notifier email", FindingKind.NOTIFIER_FAILING, subject="notifier:email")
    [block] = _document(spoken(_message(Alerts((AlertGroup(label="Site", faults=(fault,)),))), GERMAN).message).blocks
    assert cast("Alerts", block).groups[0].faults[0].name == "Meldeweg email"


@pytest.mark.parametrize("station", ["Monday Night Jazz", "Channel 4", "Song of the day", "Site", "Rock and on Air"])
def test_a_station_keeps_its_name(station: str) -> None:
    fault = _fault(station, FindingKind.STATION_DEAD, subject="station:http://radio.example/live")
    back = Recovery(subject=fault.subject, name=station, kind=fault.kind, at=None)
    group = AlertGroup(label="Site", faults=(fault,), recoveries=(back,))
    [block] = _document(spoken(_message(Alerts((group,))), words_of(Language.DE)).message).blocks
    [told] = cast("Alerts", block).groups
    assert (told.faults[0].name, told.recoveries[0].name) == (station, station)


def _after_a_repair(before: str, after: str) -> SpeakerPresets:
    report = PresetRepair(
        account="...12",
        result="held",
        alerting=False,
        dry_run=False,
        sharing="",
        written="nothing",
        outcome="nothing was written",
        speakers=(SpeakerPresets(name="Kitchen", before=before, after=after),),
        hint=None,
        next_repair="on the next pass",
        latch="",
    )
    [block] = _document(spoken(_message(PresetRepairs((report,))), words_of(Language.DE)).message).blocks
    return cast("PresetRepairs", block).reports[0].speakers[0]


def test_a_list_of_buttons_keeps_every_station() -> None:
    buttons = "1 Song of the day, 2 News: unknown, 3 Channel 4"
    told = _after_a_repair(buttons, "1 unchanged; 2 alerts")
    assert (told.before, told.after) == (buttons, "1 unchanged; 2 alerts")


@pytest.mark.parametrize(
    ("english", "german"),
    [
        ("no buttons", "keine Tasten"),
        ("unchanged", "unverändert"),
        ("not judged", "nicht beurteilt"),
        ("not kept, the repair was interrupted", "nicht festgehalten, die Reparatur wurde unterbrochen"),
    ],
)
def test_what_stands_in_place_of_a_list_of_buttons_is_said(english: str, german: str) -> None:
    told = _after_a_repair(english, english)
    assert (told.before, told.after) == (german, german)


def test_a_name_that_is_a_word_of_the_watchdog_too_stays_a_name_in_the_mail() -> None:
    fault = replace(_fault("Speaker"), repair_note="not read this pass: Speaker")
    told = spoken(_message(Alerts((AlertGroup(label="Site", faults=(fault,)),))), words_of(Language.DE)).message
    for body in (told.body, html_renderer(host="pi")(_document(told))):
        assert "Reparatur: in diesem Durchgang nicht gelesen: Speaker" in body


def test_what_a_repair_did_for_a_fault_is_said() -> None:
    fault = replace(_fault("Bath"), repair_note="started")
    [block] = _document(spoken(_message(Alerts((AlertGroup(label="Site", faults=(fault,)),))), GERMAN).message).blocks
    assert cast("Alerts", block).groups[0].faults[0].repair_note == "gestartet"


def test_another_programs_words_are_no_gap() -> None:
    report = Repair(
        subject="A0B000000001",
        speaker="Bath",
        result="started",
        held=True,
        dry_run=False,
        clock_before="started",
        tried="ntpd: no server suitable",
        fix="ssh-keygen -R 192.0.2.7",
        source="192.0.2.1",
        clock_after="started",
        next_attempt="started",
    )
    told = spoken(_message(Repairs((report,))), GERMAN)
    assert told.texts_left == 0
    [block] = _document(told.message).blocks
    assert cast("Repairs", block).reports[0].tried == "ntpd: no server suitable"


def test_the_name_of_what_is_no_speaker_is_no_gap() -> None:
    fault = _fault("https://radio.example/live.mp3", FindingKind.NOTIFIER_FAILING, subject="notifier:email")
    group = AlertGroup(label="Site", faults=(replace(fault, detail="started"),))
    assert spoken(_message(Alerts((group,))), GERMAN).texts_left == 0


def test_the_wifi_report_is_handed_the_language_its_renderers_write_in() -> None:
    told = [spoken_document(sample.document, GERMAN) for sample in sample_messages(PREVIEW)]
    reports = [block for document in told for block in document.blocks if isinstance(block, WifiReport)]
    assert reports
    assert all(report.words == GERMAN for report in reports)


@pytest.mark.parametrize(
    ("note", "german"),
    [
        (
            "the preset repair spread: Kitchen lost a button it held before the write",
            "Tasten-Reparatur (Tasten verloren): Kitchen hat eine Taste verloren, die vor dem Schreiben belegt war",
        ),
        (
            "not repaired (account-diverges): Kitchen does not hold Jazz FM on button 3",
            "nicht repariert (account-diverges): bei Kitchen liegt Jazz FM nicht auf Taste 3",
        ),
        (
            "repair is latched off: account ...12, preset repair spread: "
            "Kitchen lost a button it held before the write",
            "die Reparatur ist gesperrt: Konto ...12, Tasten-Reparatur (Tasten verloren): "
            "Kitchen hat eine Taste verloren, die vor dem Schreiben belegt war",
        ),
        ("site office did not answer the re-read", "site office hat beim erneuten Lesen nicht geantwortet"),
    ],
)
def test_a_speakers_name_does_not_take_in_the_words_before_it(note: str, german: str) -> None:
    group = AlertGroup(label="Site", faults=(replace(_fault("Kitchen"), repair_note=note),))
    [block] = _document(spoken(_message(Alerts((group,))), words_of(Language.DE)).message).blocks
    assert cast("Alerts", block).groups[0].faults[0].repair_note == german


def test_a_name_with_a_comma_does_not_take_in_the_sentence_before_it() -> None:
    detail = "dead (HTTP 404); held by Bath, upstairs button 3"
    fault = replace(_fault("Jazz FM", FindingKind.STATION_DEAD, subject="station:x"), detail=detail)
    told = spoken(_message(Alerts((AlertGroup(label="Site", faults=(fault,)),))), words_of(Language.DE))
    [block] = _document(told.message).blocks
    assert cast("Alerts", block).groups[0].faults[0].detail == (
        "keine Antwort vom Sender (HTTP 404); belegt auf: Bath, upstairs, Taste 3"
    )
    # "Bath" alone could be anything, so the text counts as not known whole.
    assert told.left == 1


def test_a_name_with_a_semicolon_is_taken_whole() -> None:
    fault = replace(_fault("Bath"), detail="Bath; upstairs did not answer the re-read")
    told = spoken(_message(Alerts((AlertGroup(label="Site", faults=(fault,)),))), words_of(Language.DE))
    [block] = _document(told.message).blocks
    assert cast("Alerts", block).groups[0].faults[0].detail == (
        "Bath; upstairs hat beim erneuten Lesen nicht geantwortet"
    )


@pytest.mark.parametrize("letters", [250, 5000], ids=["cut", "far-too-long"])
def test_a_text_cut_to_its_field_is_said_before_it_is_cut(letters: int) -> None:
    station = "x" * letters
    english = clean_field(f"not repaired (account-diverges): Kitchen does not hold {station} on button 3")
    assert (len(english), english[-4:]) == (FIELD_LIMIT, "x...")
    fault = replace(_fault("Kitchen"), detail=english, repair_note=english)
    message = _message(Alerts((AlertGroup(label="Site", faults=(fault,)),)))
    assert message.body.count(english) == 2
    told = spoken(message, words_of(Language.DE))
    [block] = _document(told.message).blocks
    said = cast("Alerts", block).groups[0].faults[0]
    if letters == 250:
        german = f"nicht repariert (account-diverges): bei Kitchen liegt {station} nicht auf Taste 3"
        assert (said.detail, said.repair_note) == (clip(german, FIELD_LIMIT),) * 2
        assert told.left == 0
    assert (len(said.detail), len(said.repair_note)) == (FIELD_LIMIT, FIELD_LIMIT)
    assert told.message.body.count(said.detail) == 2


def test_the_line_about_a_latch_is_said_whole() -> None:
    [worst] = [sample for sample in sample_messages(PREVIEW) if sample.name == "worst-case"]
    said = render_text(spoken_document(worst.document, words_of(Language.DE)))
    assert "preset repair spread" in render_text(worst.document)
    assert "preset repair spread" not in said


def test_a_message_of_text_alone_is_said_line_by_line() -> None:
    message = Message(subject="started", body="2 alerts\n\n    started", urgent=False)
    told = spoken(message, GERMAN)
    assert told.message == Message(subject="gestartet", body="2 Alarme\n\n    gestartet", urgent=False)
    assert told.left == 0


def test_what_has_no_translation_stays_english_and_is_counted() -> None:
    told = spoken(_message(Note(("started", "nobody translated this"))), GERMAN)
    assert told.message.body == "gestartet\nnobody translated this"
    assert told.left == 1


#: Texts that name a thing, or that a renderer words; every other text of a document must be said.
NAMES = {
    "site", "subject", "name", "speaker", "account", "since", "at", "missing", "kind", "before", "after",
}  # fmt: skip


def _texts(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, tuple):
        for each in cast("tuple[Any, ...]", value):
            yield from _texts(each, path)
    elif is_dataclass(value) and not isinstance(value, (WifiReport, Words)):
        for field in fields(value):
            yield from _texts(getattr(value, field.name), field.name)


@pytest.mark.parametrize("sample", sample_messages(PREVIEW), ids=lambda sample: sample.name)
def test_no_text_of_any_sample_is_passed_over(sample: Any) -> None:
    # Words that know any text: whatever comes out unmarked was never handed to them.
    marking = _MarkingWords(language=Language.DE, texts={}, nouns={}, decimal=",")
    document = spoken_document(sample.document, marking)
    passed = {(path, text) for path, text in _texts(document) if text and "<" not in text}
    assert {path for path, _ in passed} <= NAMES


def test_a_notifier_is_sent_the_message_in_the_language() -> None:
    email = SpyNotifier("email")
    delivery = deliver_each({"email": _message(Note(("started",)))}, (email,), words=GERMAN)
    assert delivery.delivered
    assert [message.body for message in email.sent] == ["gestartet"]


@pytest.mark.parametrize("language", Language)
def test_a_page_names_its_language(language: Language) -> None:
    # A screen reader chooses its voice by it, and a browser what to offer a translation for.
    document = spoken_document(_document(_message(Note(("started",)))), words_of(language))
    assert f'<html lang="{language.value}">' in html_renderer(host="pi")(document)


def test_how_many_texts_went_out_in_english_is_logged_without_them(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    deliver_each({"email": _message(Note(("SENTINEL",)))}, (SpyNotifier("email"),), words=GERMAN)
    assert "1 text(s) of the message to email have no translation into de" in caplog.text
    assert "SENTINEL" not in caplog.text


def test_a_label_the_language_lacks_is_counted_when_the_page_is_written(caplog: pytest.LogCaptureFixture) -> None:
    class PageNotifier(SpyNotifier):
        def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
            html_renderer(host="pi")(_document(message))
            return super().send(message, within_s=within_s)

    caplog.set_level(logging.INFO)
    german = words_of(Language.DE)
    label = "soundtouch-watchdog {version}"
    damaged = replace(german, texts={text: said for text, said in german.texts.items() if not text.startswith(label)})
    message = _message(Note(("started",)))
    deliver_each({"email": message}, (PageNotifier("email"),), words=german)
    assert "no translation" not in caplog.text
    deliver_each({"email": message}, (PageNotifier("email"),), words=damaged)
    assert "1 text(s) of the message to email have no translation into de" in caplog.text


def test_what_one_message_remembers_is_not_kept_with_the_words() -> None:
    german = words_of(Language.DE)
    told = spoken(_message(Note(("Kitchen: no answer",))), german)
    assert told.words is not german
    assert german.unsaid == frozenset()
    assert spoken(_message(Note(("started",))), german).left == 0


def test_a_translation_that_breaks_sends_the_english_message(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> object:
        raise RuntimeError("SECRET")

    monkeypatch.setattr("soundtouch_watchdog.application.delivery.spoken", broken)
    email, message = SpyNotifier("email"), _message(Note(("started",)))
    assert deliver_each({"email": message}, (email,), words=GERMAN).delivered
    assert email.sent == [message]
    assert "RuntimeError" in caplog.text
    assert spoken_message.spoken is not broken


def test_the_test_message_is_sent_in_the_language() -> None:
    email = SpyNotifier("email")
    subject = "[{site}] soundtouch-watchdog: "
    words = replace(GERMAN, texts={subject + "{what}": subject + "PROBE {what}"})
    trial = AlertTrial(site="home", host="pi", tz=UTC)
    now = datetime(2026, 12, 4, tzinfo=UTC)
    outcome = run_alert_trial((email,), trial=trial, now=lambda: int(now.timestamp()), heartbeat=None, words=words)
    assert outcome.all_delivered
    assert email.sent[0].subject.startswith("[home] soundtouch-watchdog: PROBE ")
