"""A speaker that left the Wi-Fi set in the daily report: last, with a note since when, and out of the subject."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import time, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from mail_page import read_page
from wifi_samples import DAY, SPEAKER, VIENNA, StoredSamples, at, lost, reading, report_of

from soundtouch_watchdog.adapters.cli.wifi_report_json import wifi_report_json
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.wifi_report import WifiReportConfig, WifiReportPorts, build_report
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import Interface, NetworkState, WifiSetEntry
from soundtouch_watchdog.domain.wifi_report import LeftSet, SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportTime
from soundtouch_watchdog.domain.wifi_report_message import ReportNotMade, with_wifi_report
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.domain.digest import Message
    from soundtouch_watchdog.domain.wifi_report import WifiReport

pytestmark = pytest.mark.os_agnostic

THE_DAY_BEFORE = DAY - timedelta(days=1)
GONE = "F0F000000002"
NOTE = "not measured since 2026-12-03: no longer among the Wi-Fi speakers the watchdog measures"


def _report(gone: list[Any], *, here: list[Any] | None = None, in_set: tuple[str, ...] = (SPEAKER,)) -> WifiReport:
    stays = [reading(at("08:00"), name="Stays")] if here is None else here
    samples = StoredSamples({GONE: gone, SPEAKER: stays}, in_set=in_set)
    config = WifiReportConfig(
        site="home",
        due=ReportTime(time(7), VIENNA),
        days=2,
        interval_s=60,
        limits=SignalLimits(),
        unknown_minutes=120,
    )
    windows = day_windows(DAY, days=2, tz=VIENNA)
    return build_report(config, WifiReportPorts(open_samples=samples, names=None), windows=windows)


def _message(report: WifiReport) -> Message:
    return with_wifi_report(None, report)


def _page(report: WifiReport) -> str:
    document = _message(report).document
    assert document is not None
    return render_html(document, footer=MailFooter(host="pi", version="9.9.9", notifier="email"))


def _left() -> list[Any]:
    return [reading(at("08:00", THE_DAY_BEFORE), name="Gone")]


def test_a_speaker_that_left_the_set_is_last_and_out_of_the_subject_and_the_preview() -> None:
    report = _report(_left())
    assert [speaker.name for speaker in report.speakers] == ["Stays", "Gone"]
    message = _message(report)
    assert "Stays lost 0" in message.subject
    assert "Gone" not in message.subject
    assert message.document is not None
    # Only the minutes of the speaker still measured are unknown: one day less one minute.
    assert message.document.summary.notes == ("Wi-Fi report: 0 dropouts, 1439 min without samples on 2026-12-04",)


def test_it_is_last_even_behind_a_healthy_one_when_it_had_dropouts_that_day() -> None:
    report = _report([lost(at("08:00"))])
    assert [speaker.device_id for speaker in report.speakers] == [SPEAKER, GONE]
    assert "lost 1" not in _message(report).subject


def test_the_text_the_page_and_the_json_say_since_when() -> None:
    report = _report(_left())
    lines = wifi_report_lines(report)
    assert lines[lines.index("Gone") + 1].strip() == NOTE
    assert not any("not measured" in line for line in lines[: lines.index("Gone")])
    text = read_page(_page(report)).text
    assert text.count("NOT MEASURED") == 1
    assert "not measured since 3 Dec" in text
    by_id = {speaker["device_id"]: speaker for speaker in wifi_report_json(report)["speakers"]}
    assert by_id[GONE]["not_measured_since"] == at("08:00", THE_DAY_BEFORE)
    assert by_id[SPEAKER]["not_measured_since"] is None


def test_a_speaker_only_off_stays_as_it_was() -> None:
    report = _report(_left(), in_set=(SPEAKER, GONE))
    assert [speaker.name for speaker in report.speakers] == ["Gone", "Stays"]
    assert "Gone no samples" in _message(report).subject
    assert "not measured since" not in "\n".join(wifi_report_lines(report))
    assert "NO SAMPLES" in read_page(_page(report)).text


def test_a_speaker_that_left_after_the_report_s_day_is_told_as_on_any_day() -> None:
    after = at("00:00", DAY + timedelta(days=1))
    report = _report([lost(at("08:00")), reading(after)])
    assert report.speakers[0].device_id == GONE
    assert report.speakers[0].left is None


def test_with_no_speaker_left_to_measure_the_subject_says_so() -> None:
    report = _report(_left(), here=[], in_set=())
    message = _message(report)
    assert message.subject.endswith("Wi-Fi 2026-12-04: none of its speakers is measured any more")
    assert message.document is not None
    assert message.document.summary.notes == ("Wi-Fi report for 2026-12-04: none of its speakers is measured any more",)


def test_the_count_of_those_not_named_leaves_out_who_left() -> None:
    ids = [f"F0F0000001{index:02d}" for index in range(9)]
    samples = {device_id: [reading(at("08:00"))] for device_id in ids}
    report = report_of(samples)
    assert "+1 more" in _message(report).subject
    gone = replace(report.speakers[-1], left=LeftSet(at("08:00"), DAY))
    assert "more" not in _message(replace(report, speakers=(*report.speakers[:-1], gone))).subject


def test_a_day_with_samples_only_of_one_that_left_is_a_day_without_samples() -> None:
    report = _report([reading(at("08:00"))], here=[reading(at("08:00", THE_DAY_BEFORE))])
    assert not report.sampled


def test_the_note_cuts_a_reason_and_strips_its_control_characters() -> None:
    note = with_wifi_report(None, ReportNotMade(site="home", day=DAY, reason="bad\x1b[31m" + "x" * 5000))
    assert "\x1b" not in note.body
    assert len(note.body) < 1000


def test_a_report_without_a_speaker_that_left_is_unchanged() -> None:
    plain = report_of({SPEAKER: [reading(at("08:00"))]})
    assert plain.speakers[0].left is None


def test_the_store_names_the_speakers_in_the_set(tmp_path: Path) -> None:
    def entry(device_id: str, last: int, state: NetworkState) -> WifiSetEntry:
        return WifiSetEntry(
            device_id=device_id,
            name="Speaker",
            address=SpeakerAddress(f"192.0.2.{last}"),
            state=state,
            interface=Interface("wlan0") if state is NetworkState.WIFI else None,
        )

    with WatchdogDb.open(tmp_path / DB_FILE_NAME) as db:
        entries = [entry(SPEAKER, 21, NetworkState.WIFI), entry(GONE, 22, NetworkState.WIFI)]
        db.record_wifi_set(entries, read_at=1000)
        assert db.wifi_set_ids() == {SPEAKER, GONE}
        db.record_wifi_set([entries[0], entry(GONE, 22, NetworkState.WIRED)], read_at=1300)
        assert db.wifi_set_ids() == {SPEAKER}


def test_an_id_that_is_no_text_is_a_damaged_store(tmp_path: Path) -> None:
    path = tmp_path / DB_FILE_NAME
    WatchdogDb.open(path).close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(
            "INSERT INTO wifi_speaker (device_id, name, ip, wifi, read_at, seen_at) "
            "VALUES (?, 'S', '192.0.2.21', 1, 1, 1)",
            (b"\x01",),
        )
    with WatchdogDb.open(path) as db, pytest.raises(WifiStoreError, match="no valid device_id") as refused:
        db.wifi_set_ids()
    assert refused.value.fault is StoreFault.DAMAGED
