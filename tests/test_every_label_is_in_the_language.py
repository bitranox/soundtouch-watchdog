"""Every word the renderers write is in each language's file, and every place that writes one asks the message's words.

A label the language file lacks is written in English: an alert is never lost to a gap. So nothing but
a test shows the gap. The words used here refuse a text they do not have, and remember where they were
asked from: a place no message reaches, or one that asks other words, is named.
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import replace
from datetime import UTC, date, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from wifi_samples import (
    ATTIC_5,
    DAY,
    HALL_2,
    HALL_5,
    SPEAKER,
    at,
    check_failed,
    filled,
    lost,
    off_wifi,
    reading,
    refused,
    report_of,
)

import soundtouch_watchdog
from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.adapters.notifiers.html_wifi_charts import DAY_NAMES
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.mail_document import AlertGroup, Alerts, Document, Fault, FirstPassSummary, Summary
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.spoken import Language, Words
from soundtouch_watchdog.domain.spoken_message import spoken_document
from soundtouch_watchdog.domain.wifi_report import LeftSet, Link

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from soundtouch_watchdog.domain.wifi_report import Reading, WifiReport

pytestmark = pytest.mark.os_agnostic

SOURCE: Final = Path(soundtouch_watchdog.__file__).parent
RENDERERS: Final = (
    SOURCE / "domain" / "mail_text.py",
    SOURCE / "domain" / "wifi_report_text.py",
    SOURCE / "adapters" / "notifiers" / "html_mail.py",
    SOURCE / "adapters" / "notifiers" / "html_wifi.py",
    SOURCE / "adapters" / "notifiers" / "html_wifi_charts.py",
)
LANGUAGES: Final = [language for language in Language if language is not Language.EN]
_CONTEXT: Final = PreviewContext(site="home", host="pi", now=1_796_360_400, tz=UTC, account_ending_chars=4)
_ASKS: Final = ("say", "count", "sentence")

#: A place in a file: the file's name, and the line and column a call ends at.
type Place = tuple[str, int, int]


def _place() -> Place:
    # Two frames up: the renderer that asked these words.
    here = inspect.currentframe()
    frame = here and here.f_back and here.f_back.f_back
    assert frame is not None
    positions = list(frame.f_code.co_positions())[frame.f_lasti // 2]
    return Path(frame.f_code.co_filename).name, positions[1] or 0, positions[3] or 0


def _strict(language: Language, asked: set[Place]) -> Words:
    """The shipped words of ``language``, refusing a text they do not have and adding to ``asked``."""

    class _Strict(Words):
        def say(self, template: str, /, **values: object) -> str:
            asked.add(_place())
            said = super().say(template, **values)
            assert not self.unsaid
            return said

        def count(self, count: int, noun: str) -> str:
            asked.add(_place())
            said = super().count(count, noun)
            assert not self.unsaid
            return said

        def sentence(self, text: str) -> str:
            asked.add(_place())
            return super().sentence(text)

    shipped = words_of(language)
    return _Strict(language, shipped.texts, shipped.nouns, shipped.decimal)


def _day(each: Callable[[int], Reading], minutes: range = range(1440), *, back: int = 0) -> list[Reading]:
    start = at("00:00", DAY - timedelta(days=back))
    return [each(start + 60 * minute) for minute in minutes]


def _on(link: Link) -> Callable[[int], Reading]:
    return partial(reading, link=link)


def _hopping(ts: int) -> Reading:
    # Ten minutes of four hours a day on another radio: too short for a lane to show.
    minute = (ts - at("00:00")) // 60 % 1440
    return reading(ts, link=HALL_2 if minute // 60 in range(8, 12) and minute % 60 < 10 else HALL_5)


def _reports() -> Iterator[WifiReport]:
    """Reports of days the samples do not have, so that every line a report can hold is written."""
    radios = [Link(f"00:00:5e:00:53:{index:02x}", 5300) for index in range(14)]
    # Past six radios some get no lane, past twelve they are told together.
    crowded = [reading(at("00:00") + 60 * index, link=link) for index, link in enumerate(radios)]
    crowded += _day(_on(radios[13]), range(60, 660))
    shared = [_on(radios[minute // 180])(at("00:00") + 60 * minute) for minute in range(1440)]
    hopping = [each for back in range(6, -1, -1) for each in _day(_hopping, back=back)]
    moment = [*_day(_on(HALL_5), back=1), *_day(_on(HALL_5))]
    moment[600] = replace(moment[600], link=HALL_2)
    once = {
        "crowded": crowded,
        "shared": shared,
        "lost all day": _day(lost),
        "no network": _day(off_wifi),
        "no channel": _day(partial(reading, link=None, signal_dbm=None)),
        "little known": [*_day(refused)[:900], *_day(reading)[1380:]],
        "another access point": [*_day(_on(HALL_5))[:700], *_day(_on(ATTIC_5))[700:]],
        "dropouts": list(filled(lost(at(f"{hour:02d}:00")) for hour in range(11))),
    }
    for seen in once.values():
        yield report_of({SPEAKER: seen})
    yield report_of({SPEAKER: hopping}, days=7)
    yield report_of({SPEAKER: moment}, days=2)
    blind = [
        *_day(refused, range(200), back=2),
        *_day(reading, range(200, 1440), back=2),
        *_day(check_failed, back=1),
        *_day(reading),
    ]
    yield report_of({SPEAKER: blind}, days=3)
    # Quiet, one day known in part and one not at all.
    yield report_of({SPEAKER: [*_day(reading, range(900), back=2), *_day(reading)]}, days=3)
    yield report_of({SPEAKER: _day(reading, back=1)}, days=2)
    known = report_of({SPEAKER: _day(reading)})
    yield replace(known, speakers=())
    left = LeftSet(ts=at("08:00"), day=DAY)
    yield replace(known, speakers=tuple(replace(speaker, left=left) for speaker in known.speakers))
    # The clock went back that night.
    yield report_of({SPEAKER: [reading(at("08:00", date(2026, 10, 25)))]}, last=date(2026, 10, 25))
    # More speakers, all in trouble, than one page holds.
    [busy] = report_of(
        {SPEAKER: list(filled((lost(at(f"{hour:02d}:00")) for hour in range(11)), days=7))}, days=7
    ).speakers
    crowd = tuple(replace(busy, device_id=str(index), name=f"Speaker {index}") for index in range(60))
    yield replace(report_of({}, days=7), speakers=crowd)


def _documents() -> Iterator[Document]:
    for sample in sample_messages(_CONTEXT):
        assert sample.document is not None
        yield sample.document
    summary = Summary(site="home")
    fault = Fault(
        subject=SPEAKER,
        name="Kitchen",
        kind=FindingKind.UNREACHABLE,
        detail="",
        since="2026-12-04 08:00",
        streak=3,
        repair_note="not repaired",
    )
    yield Document(title="", summary=summary, blocks=(Alerts((AlertGroup(label="Site", faults=(fault,)),)),))
    yield Document(title="", summary=summary, blocks=(FirstPassSummary(groups=(), missing=("Kitchen",)),))
    for report in _reports():
        yield Document(title="", summary=summary, blocks=(report,))


def _asked(language: Language, documents: Iterable[Document]) -> set[Place]:
    asked: set[Place] = set()
    words = _strict(language, asked)
    footer = MailFooter(host="pi", version="1.0", notifier="email")
    for document in documents:
        told = spoken_document(document, words)
        render_text(told)
        render_html(told, footer=footer)
    return asked


def _places(path: Path) -> set[Place]:
    calls = [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, ast.Call)]
    return {
        (path.name, call.end_lineno or 0, call.end_col_offset or 0)
        for call in calls
        if (isinstance(call.func, ast.Name) and call.func.id in _ASKS)
        or (isinstance(call.func, ast.Attribute) and call.func.attr in _ASKS)
    }


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_label_of_every_message_is_in_the_language(language: Language) -> None:
    assert _asked(language, _documents())


def test_every_place_that_writes_a_word_asks_the_message_s_words() -> None:
    places = {place for path in RENDERERS for place in _places(path)}
    assert places
    assert sorted(places - _asked(Language.DE, _documents())) == []


#: Strings of the renderers that are no words for a reader and look like some.
_NOT_FOR_A_READER: Final = {"ascii", "xmlcharrefreplace", "fine"}
_MARKUP: Final = re.compile(r"[<;#]|=\S|-apple-system|&nbsp")
_NAMES_OF_A_DAY: Final = {*DAY_NAMES, *(date(2026, month, 1).strftime("%B") for month in range(1, 13))}


def _written(source: str) -> set[str]:
    """The texts in a renderer's source that are neither markup, a docstring nor a piece of an f-string."""
    aside: set[int] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        match node:
            case ast.JoinedStr():
                aside |= {id(part) for part in node.values}
            case ast.Expr(value=ast.Constant()):
                aside.add(id(node.value))
            case ast.Assign(targets=[ast.Name(id="__all__")]):
                aside |= {id(part) for part in ast.walk(node)}
            case _:
                pass
    texts = {
        node.value.strip()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in aside
    }
    return {text for text in texts if re.search("[A-Za-z]{2}", text) and not _MARKUP.search(text)}


def _not_in(language: Language, source: str) -> list[str]:
    words = words_of(language)
    keys = {re.sub(r"\{(\w+):\w\}", r"{\1}", text).strip() for text in words.texts} | set(words.nouns)
    return sorted(_written(source) - keys - _NOT_FOR_A_READER - _NAMES_OF_A_DAY)


@pytest.mark.parametrize("path", RENDERERS, ids=lambda path: path.stem)
@pytest.mark.parametrize("language", LANGUAGES)
def test_every_text_a_renderer_holds_is_in_the_language(language: Language, path: Path) -> None:
    # A label picked from a table is asked for one state at a time: this sees all of them.
    assert _not_in(language, path.read_text(encoding="utf-8")) == []


def test_a_label_nobody_translated_is_found() -> None:
    source = """
def _card(words):
    'Doc words.'
    title = words.say("What went on")
    return f"<p>{title}</p>" + "<br>" + words.count(2, "mouse")
"""
    assert _not_in(Language.DE, source) == ["What went on", "mouse"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_day_of_a_year_is_said(language: Language) -> None:
    words = words_of(language)
    days = [date(2026, 1, 1) + timedelta(days=index) for index in range(365)]
    named = [f"{day.day} {day:%B}" for day in days]
    named += [f"{DAY_NAMES[day.weekday()]} {name}" for day, name in zip(days, named, strict=True)]
    assert [name for name in named if words.recognised(name) is None] == []
