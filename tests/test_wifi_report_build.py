"""The daily Wi-Fi report built from stored samples, and the day ``serve``'s reporter owes."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from datetime import date, time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from wifi_samples import ATTIC_5, DAY, HALL_2, HALL_5, SPEAKER, VIENNA, StoredSamples, at, reading

from soundtouch_watchdog.adapters.memory.access_points import LookUp, NamedAccessPoints
from soundtouch_watchdog.adapters.memory.site import ManualMonotonic
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.wifi_report import (
    READ_BUDGET_S,
    TELL_AFTER_S,
    WifiReportConfig,
    WifiReporter,
    WifiReportPorts,
    build_report,
)
from soundtouch_watchdog.domain.errors import (
    WIFI_STORE_REFUSALS,
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiReportTooSlowError,
    WifiStoreError,
)
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import Interface, ProbeResult, SshOutcome, WifiSpeaker, build_sample
from soundtouch_watchdog.domain.wifi_report import Link, SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportDue, ReportTime

if TYPE_CHECKING:
    from collections.abc import Iterator

    from soundtouch_watchdog.application.ports import OpenSamples
    from soundtouch_watchdog.domain.wifi_report import Reading, WifiReport

pytestmark = pytest.mark.os_agnostic

NEXT_DAY = date(2026, 12, 5)
OTHER = "F0F000000002"
THIRTEEN = [Link(f"00:00:5e:00:53:{index:02x}", 5300) for index in range(13)]
BUSY = WifiStoreError("database is locked", fault=StoreFault.BUSY)


def _config(**changed: Any) -> WifiReportConfig:
    fields: dict[str, Any] = {
        "site": "home",
        "due": ReportTime(time(7), VIENNA),
        "days": 2,
        "interval_s": 60,
        "limits": SignalLimits(),
        "unknown_minutes": 120,
    }
    return WifiReportConfig(**{**fields, **changed})


def _built(samples: StoredSamples, *, names: NamedAccessPoints | None = None, **changed: Any) -> WifiReport:
    config = _config(**changed)
    windows = day_windows(DAY, days=config.days, tz=VIENNA)
    return build_report(config, WifiReportPorts(open_samples=samples, names=names), windows=windows)


# --- the build ----------------------------------------------------------------------------------


@pytest.mark.parametrize("before_s", [60, 300, 3600])
def test_the_radio_before_the_first_day_is_known_whatever_interval_ran_then(before_s: int) -> None:
    first = at("00:00", date(2026, 12, 3))
    earlier = [reading(first - before_s * back, link=ATTIC_5) for back in (3, 2, 1)]
    report = _built(StoredSamples({SPEAKER: [*earlier, *(reading(first + 60 * minute) for minute in range(10))]}))
    [speaker] = report.speakers
    assert [(change.at, change.before) for change in speaker.days[0].changes] == [("00:00", ATTIC_5)]


def test_only_the_last_sample_before_the_days_says_what_came_before() -> None:
    first = at("00:00", date(2026, 12, 3))
    links = [Link(f"00:00:5e:00:53:{index:02x}", 5300) for index in range(13)]
    earlier = [reading(first - 60 * (13 - index), link=link) for index, link in enumerate(links)]
    report = _built(StoredSamples({SPEAKER: [*earlier, reading(first, link=links[0])]}))
    [speaker] = report.speakers
    assert speaker.links == (links[0],)
    assert [change.before for change in speaker.days[0].changes] == [links[-1]]


def test_each_speaker_is_read_over_the_window_and_the_samples_that_tell_its_interval() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))], OTHER: [reading(at("08:00"), name="Speaker B")]})
    report = _built(samples)
    first, end = at("00:00", date(2026, 12, 3)), at("00:00", NEXT_DAY)
    assert samples.read == [(first - 12 * 3600, end + 3 * 3600)] * 2
    assert [speaker.name for speaker in report.speakers] == ["Speaker A", "Speaker B"]
    assert report.day == DAY


def test_a_speaker_without_a_sample_in_the_days_is_left_out() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))], OTHER: [reading(at("08:00", date(2026, 11, 20)))]})
    assert [speaker.device_id for speaker in _built(samples).speakers] == [SPEAKER]


@pytest.mark.parametrize(("limit", "too_much"), [(30, True), (31, False)])
def test_the_configured_limit_of_unknown_minutes_judges_the_day(limit: int, *, too_much: bool) -> None:
    samples = StoredSamples({SPEAKER: [reading(at("00:00") + 60 * minute) for minute in range(30, 1440)]})
    [speaker] = _built(samples, days=1, unknown_minutes=limit).speakers
    assert speaker.last_day.too_unknown is too_much


def test_a_name_set_by_hand_wins_and_only_the_other_radios_are_looked_up() -> None:
    names = NamedAccessPoints({HALL_5.bssid: "ap-from-dns", HALL_2.bssid: "ap-hall", ATTIC_5.bssid: "ap-attic"})
    samples = StoredSamples(
        {SPEAKER: [reading(at("08:00")), reading(at("08:01"), link=HALL_2), reading(at("08:02"), link=ATTIC_5)]}
    )
    report = _built(samples, names=names, access_points={HALL_5.bssid: "Hall"})
    assert names.asked == [LookUp(radios=(HALL_2.bssid, ATTIC_5.bssid), near=("192.0.2.21",))]
    assert [report.access_point(link) for link in (HALL_5, HALL_2, ATTIC_5)] == ["Hall", "ap-hall", "ap-attic"]


def test_a_radio_used_only_before_the_days_is_looked_up_for_the_first_change() -> None:
    first = at("00:00", date(2026, 12, 3))
    names = NamedAccessPoints({ATTIC_5.bssid: "ap-attic"})
    samples = StoredSamples({SPEAKER: [reading(first - 60, link=ATTIC_5), reading(first)]})
    report = _built(samples, names=names)
    assert [ask.radios for ask in names.asked] == [(HALL_5.bssid, ATTIC_5.bssid)]
    assert report.access_point(ATTIC_5) == "ap-attic"


def test_nothing_is_looked_up_when_every_radio_has_a_name_by_hand() -> None:
    names = NamedAccessPoints()
    _built(StoredSamples({SPEAKER: [reading(at("08:00"))]}), names=names, access_points={HALL_5.bssid: "Hall"})
    assert names.asked == []


def _on_thirteen_radios() -> StoredSamples:
    return StoredSamples({SPEAKER: [reading(at("08:00") + 60 * i, link=link) for i, link in enumerate(THIRTEEN)]})


def test_radios_past_the_ones_told_apart_are_never_looked_up() -> None:
    names = NamedAccessPoints()
    _built(_on_thirteen_radios(), names=names)
    assert [ask.radios for ask in names.asked] == [tuple(link.bssid for link in THIRTEEN[:12])]


def test_nothing_is_looked_up_for_radios_past_the_ones_told_apart_alone() -> None:
    names = NamedAccessPoints()
    _built(_on_thirteen_radios(), names=names, access_points={link.bssid: "Hall" for link in THIRTEEN[:12]})
    assert names.asked == []


def test_the_samples_are_closed_before_the_access_points_are_looked_up() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    open_at_look_up: list[bool] = []

    class Watching(NamedAccessPoints):
        def look_up(self, radios: Any, *, near: Any) -> dict[str, str]:
            open_at_look_up.append(samples.is_open)
            return {}

    _built(samples, names=Watching())
    assert open_at_look_up == [False]


def test_a_read_past_its_budget_ends_at_the_next_sample() -> None:
    clock = ManualMonotonic()
    taken: list[int] = []

    def slow() -> Iterator[Reading]:
        for minute in range(1000):
            clock.advance(10)
            taken.append(minute)
            yield reading(at("08:00") + minute * 60)

    class Slow(StoredSamples):
        def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
            return slow()

    ports = WifiReportPorts(open_samples=Slow({SPEAKER: ()}), names=None, monotonic=clock)
    with pytest.raises(WifiReportTooSlowError, match=r"longer than 25 s; a smaller report_days"):
        build_report(_config(), ports, windows=day_windows(DAY, days=1, tz=VIENNA), budget_s=25)
    assert taken == [0, 1, 2]


# --- the reporter -------------------------------------------------------------------------------


def _reporter(samples: OpenSamples, *, names: NamedAccessPoints | None = None) -> WifiReporter:
    return WifiReporter(_config(), WifiReportPorts(open_samples=samples, names=names))


def test_a_built_report_is_kept_until_its_day_is_delivered() -> None:
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    reporter = _reporter(samples)
    assert reporter.report(DAY) is reporter.report(DAY)
    assert samples.opened == 1
    later = reporter.report(NEXT_DAY)
    assert later is not None
    assert later.day == NEXT_DAY
    assert samples.opened == 2
    reporter.delivered(NEXT_DAY)
    assert reporter.report(NEXT_DAY) is not later


def test_a_delivered_day_whose_record_was_not_written_is_recorded_and_not_sent_again() -> None:
    reporter = _reporter(StoredSamples())
    now, held = at("08:00", NEXT_DAY), date(2026, 12, 3)
    assert reporter.due(held, now=now) == ReportDue(day=DAY)
    reporter.delivered(DAY)
    assert reporter.due(held, now=now) == ReportDue(settle=DAY)
    assert reporter.due(DAY, now=now) == ReportDue()
    assert reporter.due(DAY, now=now + 86_400) == ReportDue(day=NEXT_DAY)


def test_no_database_yet_is_a_report_that_says_so() -> None:
    report = _reporter(StoredSamples(refuses=DatabaseMissingError(Path("/state/watchdog.sqlite")))).report(DAY)
    assert report is not None
    assert not report.sampled
    assert report.day == DAY


UNREADABLE = (
    BUSY,
    DatabaseNewerError(Path("/state/watchdog.sqlite"), stored=2, known=1),
    DatabaseOlderError(Path("/state/watchdog.sqlite"), stored=0, known=1),
    SqliteTooOldError((3, 29, 0), floor=(3, 30, 0)),
)


def test_every_refusal_of_the_store_is_tried_below() -> None:
    assert {DatabaseMissingError, *map(type, UNREADABLE)} == set(WIFI_STORE_REFUSALS)


@pytest.mark.parametrize("refusal", UNREADABLE, ids=["busy", "newer", "older", "sqlite"])
def test_a_database_that_cannot_be_read_gives_no_report_and_one_warning(
    refusal: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    samples = StoredSamples(refuses=refusal)
    reporter = _reporter(samples)
    with caplog.at_level(logging.WARNING):
        assert reporter.report(DAY) is None
        assert reporter.report(DAY) is None
    assert samples.opened == 2
    assert [record.getMessage() for record in caplog.records] == [
        f"the Wi-Fi report for 2026-12-04 could not be built and stays owed: {refusal}"
    ]
    samples.refuses = None
    assert reporter.report(DAY) is not None


@pytest.mark.os_linux
def test_a_damaged_sample_costs_the_report_and_one_warning_a_day_never_the_pass(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / DB_FILE_NAME
    speaker = WifiSpeaker(
        device_id=SPEAKER, name="Speaker A", address=SpeakerAddress("192.0.2.21"), interface=Interface("wlan0")
    )
    probe = ProbeResult(reachable=False, outcome=SshOutcome.LOST, stdout="", stderr_tail="timed out", took_ms=9)
    with WatchdogDb.open(path) as database:
        database.write_round([build_sample(speaker, ts=at("08:00"), probe=probe)])
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("UPDATE sample SET tx_failed = 'many'")
    connection.close()
    reporter = _reporter(lambda: WatchdogDb.open(path, read_only=True))
    with caplog.at_level(logging.WARNING):
        assert reporter.report(DAY) is None
        assert reporter.report(DAY) is None
    [told] = [record.getMessage() for record in caplog.records]
    assert told.endswith("stays owed: the Wi-Fi store refused (damaged): a stored sample holds no valid tx_failed")


def test_a_read_that_takes_too_long_gives_no_report(caplog: pytest.LogCaptureFixture) -> None:
    clock = ManualMonotonic()
    samples = StoredSamples({SPEAKER: [reading(at("08:00"))]})
    ports = WifiReportPorts(open_samples=samples, names=None, monotonic=clock)
    late = WifiReporter(_config(), replace(ports, monotonic=_stepping(clock, READ_BUDGET_S + 1)))
    with caplog.at_level(logging.WARNING):
        assert late.report(DAY) is None
    assert "took longer than 25 s" in caplog.text


def _stepping(clock: ManualMonotonic, step: float) -> Any:
    def read() -> float:
        clock.advance(step)
        return clock()

    return read


def test_the_budget_holds_the_read_and_the_look_up() -> None:
    assert _reporter(StoredSamples()).budget_s == READ_BUDGET_S
    assert _reporter(StoredSamples(), names=NamedAccessPoints(budget_s=5)).budget_s == READ_BUDGET_S + 5


def test_a_clock_set_back_starts_the_hour_before_the_note_anew() -> None:
    reporter = _reporter(StoredSamples(refuses=BUSY))
    ahead, right = 1_800_000_000, 1_700_000_000
    assert reporter.report(DAY) is None
    assert reporter.not_made(DAY, now=ahead) is None
    assert reporter.not_made(DAY, now=right) is None
    assert reporter.not_made(DAY, now=right + TELL_AFTER_S - 1) is None
    told = reporter.not_made(DAY, now=right + TELL_AFTER_S)
    assert told is not None
    assert "database is locked" in told.reason
