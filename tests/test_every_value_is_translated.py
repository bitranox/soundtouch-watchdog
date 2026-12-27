"""Every value a message shows by itself, one word or two in lower case, is said in each shipped language.

The test that reads the composers' source takes such a word for a value of the program's and passes it
by, and the sample mails hold only some of them. So each kind of value is asked for here by its enum: a
member added without its words is found.
"""

from __future__ import annotations

import html
import itertools
import re
from datetime import UTC
from typing import TYPE_CHECKING, Final

import pytest

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages
from soundtouch_watchdog.domain.baseline import Incomplete
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.mail_document import PresetRepairs
from soundtouch_watchdog.domain.readings import StreamVerdict
from soundtouch_watchdog.domain.repair_types import AdoptFailure, RefusalReason, RepairMode, RepairResult
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.spoken_message import spoken_document
from soundtouch_watchdog.domain.wedge_repair import WedgeResult
from soundtouch_watchdog.domain.wifi_report import SignalLevel

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_agnostic

LANGUAGES: Final = [language for language in Language if language is not Language.EN]
_CONTEXT: Final = PreviewContext(site="home", host="pi", now=1_796_360_400, tz=UTC, account_ending_chars=4)


def _shown() -> Iterator[str]:
    for each in (ClockRepairResult, RepairResult, WedgeResult, FindingKind, AdoptFailure, Incomplete, SignalLevel):
        yield from (member.value for member in each)
    yield "on"
    yield from (mode.text for mode in RepairMode if mode is RepairMode.DRY_RUN)
    yield from (
        f"{verdict.value} (HTTP {status})"
        for verdict in StreamVerdict
        if not verdict.playable
        for status in (404, None)
    )
    # A reason keeps its name, by which CONFIG.md explains it; the words behind it say the same.
    yield from (f"not repaired ({reason.value}): the speaker is wedged" for reason in RefusalReason)


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_value_a_message_shows_is_said(language: Language) -> None:
    words = words_of(language)
    assert [text for text in _shown() if words.recognised(text) in (None, text)] == []


def _latch_states() -> set[str]:
    blocks = itertools.chain.from_iterable(s.document.blocks for s in sample_messages(_CONTEXT) if s.document)
    reports = itertools.chain.from_iterable(block.reports for block in blocks if isinstance(block, PresetRepairs))
    return {report.latch.partition(" ")[0] for report in reports}


def test_the_samples_show_a_repair_switched_on_and_one_latched_off() -> None:
    # The test over the samples then finds a state without its words.
    assert _latch_states() == {"on", "latched"}


#: A placeholder of an English template, with its kind where it has one.
_PLACEHOLDER: Final = re.compile(r"\{(?P<name>\w+)(?::(?P<kind>\w))?\}")
#: One value of each kind; the one without a kind is a name no text holds.
_VALUES: Final = {
    None: "Qx",
    "n": "7",
    "d": "52.5",
    "t": "2026-12-04 04:45 UTC",
    "s": "timed out",
    "f": "zzz",
    "l": "on",
}


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_text_is_said_by_its_own_translation(language: Language) -> None:
    # Another entry that fits the same text too would say half of it, and count it as said.
    words = words_of(language)
    wrong: dict[str, str | None] = {}
    for template in words.texts:
        values = {found["name"]: _VALUES[found["kind"]] for found in _PLACEHOLDER.finditer(template)}
        kinds = {found["name"]: found["kind"] for found in _PLACEHOLDER.finditer(template)}
        english = _PLACEHOLDER.sub(lambda found, values=values: values[found["name"]], template)
        said = {name: words.sentence(value) if kinds[name] in ("s", "l") else value for name, value in values.items()}
        if (told := words.sentence(english)) != words.say(template, **said):
            wrong[english] = told
    assert wrong == {}


@pytest.mark.parametrize(
    ("language", "said"), [(Language.DE, "2,4 GHz"), (Language.FR, "2,4 GHz"), (Language.RU, "2,4 ГГц")]
)
def test_a_band_is_written_as_the_language_writes_it(language: Language, said: str) -> None:
    documents = [sample.document for sample in sample_messages(_CONTEXT)]
    footer = MailFooter(host="pi", version="1.0.0", notifier="email")
    said_in = [spoken_document(document, words_of(language)) for document in documents]
    pages = [html.unescape(render_html(document, footer=footer)) for document in said_in]

    assert any(said in page for page in pages)
    assert [page for page in pages if "2.4 GHz" in page] == []
