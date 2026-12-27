"""Every value a message shows by itself, one word or two in lower case, is said in each shipped language.

The test that reads the composers' source takes such a word for a value of the program's and passes it
by, and the sample mails hold only some of them. So each kind of value is asked for here by its enum: a
member added without its words is found.
"""

from __future__ import annotations

import itertools
from datetime import UTC
from typing import TYPE_CHECKING, Final

import pytest

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.application.mail_preview import PreviewContext, sample_messages
from soundtouch_watchdog.domain.baseline import Incomplete
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.mail_document import PresetRepairs
from soundtouch_watchdog.domain.readings import StreamVerdict
from soundtouch_watchdog.domain.repair_types import AdoptFailure, RefusalReason, RepairMode, RepairResult
from soundtouch_watchdog.domain.spoken import Language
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
