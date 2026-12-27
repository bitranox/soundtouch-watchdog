"""Every fixed word of a page and of a plain text goes through the message's words."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC
from html import unescape
from typing import Any, Final

import pytest
from wifi_samples import SPEAKER, at, reading, report_of

from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages
from soundtouch_watchdog.domain.mail_document import Document, Summary
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.spoken import Language, Words
from soundtouch_watchdog.domain.spoken_message import spoken_document
from soundtouch_watchdog.domain.wifi_report import UNNAMED_SPEAKER, Link

pytestmark = pytest.mark.os_agnostic

_LETTERS = re.compile(r"[A-Za-z]")
_WORD = re.compile(r"[A-Za-z]{2,}")
#: A station nobody named goes by its address.
_ADDRESS = re.compile(r"https?://\S+")
_PLACEHOLDER = re.compile(r"\{(\w+)(?::(\w))?\}")
#: The plain text's row of hours, a letter each, and the name one sample makes too long.
_HOURS = re.compile(r"[CDFNW]+|x+")
#: The parts a footer names as the configuration spells them.
_SETTING_NAMES = {name for part in MessagePart for name in part.value.split("_")}
#: What the samples call their speakers, stations, rooms and access points.
_SAMPLE_NAMES = {
    "pi",
    "home",
    "Bathroom",
    "Bedroom",
    "Garage",
    "Hall",
    "Jazz",
    "Kitchen",
    "Living",
    "Office",
    "Old",
    "Radio",
    "room",
} | {"big", "window", "by", "the", "second", "floor", "on", "hall", "ap", "speaker", "adapter"}
_NOT_WORDS = _SETTING_NAMES | _SAMPLE_NAMES | {"watchdog", "messages", "email", "UTC", "dBm", "GHz"}


def _struck(text: str) -> str:
    return _LETTERS.sub("#", text)


class _StrikingWords(Words):
    """Strikes out the letters of every text it is asked for, and leaves the values in it readable."""

    def say(self, template: str, /, **values: object) -> str:
        parts = _PLACEHOLDER.split(template)
        told = [_struck(parts[0])]
        for name, kind, fixed in zip(parts[1::3], parts[2::3], parts[3::3], strict=True):
            value = str(values[name])
            told += [_struck(value) if kind == "s" else value, _struck(fixed)]
        return "".join(told)

    def sentence(self, text: str) -> str:
        return _struck(text)

    def own_text(self, text: str) -> str:
        return _struck(text)

    def recognised(self, text: str) -> str | None:
        return _struck(text)

    def count(self, count: int, noun: str) -> str:
        return f"{count} {_struck(noun)}"


_CONTEXT: Final = PreviewContext(site="home", host="pi", now=1_796_360_400, tz=UTC, account_ending_chars=4)


def _visible(page: str) -> str:
    # Between two tags stands a blank, or two cells would read as one word.
    return unescape(re.sub(r"<style>.*?</style>|<!--.*?-->|<[^>]*>", " ", page))


@pytest.mark.parametrize("sample", sample_messages(_CONTEXT), ids=lambda sample: sample.name)
def test_nothing_but_names_units_and_setting_names_is_left(sample: Any) -> None:
    words = _StrikingWords(language=Language.DE, texts={}, nouns={}, decimal=",")
    document = spoken_document(sample.document, words)
    page = render_html(document, footer=MailFooter(host="pi", version="1.0", notifier="email"))
    told = (_ADDRESS.sub("", text) for text in (render_text(document), _visible(page), document.title))
    left = {word for text in told for word in _WORD.findall(text)}
    assert {word for word in left if not _HOURS.fullmatch(word)} <= _NOT_WORDS


def test_the_links_told_together_and_a_speaker_with_no_name_are_said_too() -> None:
    texts = {"others": "andere", "unnamed speaker": "Lautsprecher ohne Namen"}
    links = [Link(f"00:00:5e:00:53:{i:02x}", 5300) for i in range(15)]
    report = report_of({SPEAKER: [reading(at("08:00") + 60 * i, link=link) for i, link in enumerate(links)]})
    nameless = replace(report, speakers=(replace(report.speakers[0], name=UNNAMED_SPEAKER),))
    said = render_text(
        spoken_document(
            Document(title="t", summary=Summary(site="home"), blocks=(nameless,)), Words(Language.DE, texts, {}, ",")
        )
    )
    assert "Lautsprecher ohne Namen" in said
    assert "andere:3" in said
    assert "others" not in said
    assert "unnamed" not in said
