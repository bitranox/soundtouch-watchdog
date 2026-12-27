"""A value the watchdog writes into a sentence itself is said too: how long, how far off, which service where."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC
from typing import TYPE_CHECKING, Final

import pytest

from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.domain.classify import classify_site
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import owed_reports, with_clock_reports
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor, with_held_note
from soundtouch_watchdog.domain.mail_document import Repairs
from soundtouch_watchdog.domain.readings import (
    BmxService,
    DeviceRef,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
)
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.spoken_message import spoken

if TYPE_CHECKING:
    from collections.abc import Iterable

pytestmark = pytest.mark.os_agnostic

LANGUAGES: Final = [language for language in Language if language is not Language.EN]
NOW: Final = 1_790_519_120
DAY: Final = 86_400
SPEAKER: Final = "F0F000000001"
#: The units in Russian, whose letters are its own.
RUSSIAN: Final = {"d": chr(0x434), "h": chr(0x447), "min": chr(0x43C) + chr(0x438) + chr(0x43D), "s": chr(0x441)}
#: Each pair of units and each unit alone.
SPANS: Final = {
    4355 * DAY + 4 * 3600: "4355 d 4 h",
    2 * DAY + 5 * 60: "2 d 5 min",
    2 * DAY + 7: "2 d 7 s",
    3 * 3600 + 5 * 60 + 1: "3 h 5 min",
    3 * 3600 + 7: "3 h 7 s",
    5 * 60 + 7: "5 min 7 s",
    2 * DAY: "2 d",
    3600: "1 h",
    300: "5 min",
    1: "1 s",
}


def _in_russian(span: str) -> str:
    return " ".join(RUSSIAN.get(part, part) for part in span.split())


def _clock_line(language: Language, offset: int) -> tuple[str, int]:
    record = ClockRepairRecord(
        at=NOW,
        result=ClockRepairResult.HELD,
        clock_before=NOW + offset,
        source="ntp.example",
        clock_after=NOW + 25,
        detail="ntp.example rc 0",
        reported=False,
    )
    reports = owed_reports({SPEAKER: record}, names={SPEAKER: "Kitchen"}, window_s=21_600)
    message = with_clock_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    told = spoken(message, words_of(language))
    document = told.message.document
    assert document is not None
    [block] = document.blocks
    assert isinstance(block, Repairs)
    return block.reports[0].clock_before, told.left


@pytest.mark.parametrize("sign", [-1, 1], ids=["behind", "ahead"])
@pytest.mark.parametrize("seconds", SPANS, ids=str)
def test_how_far_off_a_clock_was_has_the_units_of_the_language(seconds: int, sign: int) -> None:
    line, left = _clock_line(Language.RU, sign * seconds)
    assert _in_russian(SPANS[seconds]) in line
    assert left == 0


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("seconds", SPANS, ids=str)
def test_every_span_is_known_in_every_language(language: Language, seconds: int) -> None:
    assert _clock_line(language, seconds)[1] == 0


@pytest.mark.parametrize(("interval_s", "said"), [(3600, "60 min"), (90, "90 s")])
def test_the_hourly_limit_has_the_unit_of_the_language(interval_s: int, said: str) -> None:
    held = replace(MessageFloor(), last_sent_at=NOW - 600, held_count=2, last_held_at=NOW)
    note = with_held_note(None, held, site="home", interval_s=interval_s, tz=UTC)
    assert isinstance(note, Message)
    told = spoken(note, words_of(Language.RU))
    assert _in_russian(said) in told.message.body
    assert told.left == 0


def _foreign(services: Iterable[str]) -> str:
    registry = tuple(BmxService(name, "http://198.51.100.20:8000/bmx") for name in services)
    service = ServiceReading(status=ServiceStatus.UP, url="http://192.0.2.10:8000", registry=registry)
    speaker = SpeakerReading(
        device=DeviceRef(ip="192.0.2.11", device_id=SPEAKER, name="Kitchen"),
        reachable=True,
        info=SpeakerInfo(device_id=SPEAKER, name="Kitchen", account="1000001", marge_url=service.url),
    )
    findings = classify_site(SiteReading(service=service, speakers=(speaker,)), now=NOW, clock_tolerance_s=3600)
    [detail] = [each.detail for each in findings if each.kind is FindingKind.REGISTRY_FOREIGN]
    return detail


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("services", [["TUNEIN"], ["TUNEIN", "LOCAL_INTERNET_RADIO"]], ids=["one", "two"])
def test_where_a_service_is_advertised_is_said(language: Language, services: list[str]) -> None:
    said = words_of(language).recognised(_foreign(services))
    assert said is not None
    assert " at '" not in said
    assert all(f"{name} " in said for name in services)
    assert said.count("'http://198.51.100.20:8000/bmx'") == len(services)
