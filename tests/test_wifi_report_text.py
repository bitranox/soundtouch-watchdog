"""The daily Wi-Fi report in words: its plain text and the message it makes."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest
from wifi_samples import (
    ATTIC_5,
    DAY,
    HALL_2,
    HALL_5,
    at,
    check_failed,
    filled,
    lost,
    off_wifi,
    reading,
    refused,
    report_of,
    silent,
)

from soundtouch_watchdog.adapters.notifiers.html_wifi_charts import MARKS
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.mail_document import Document, Note, Summary
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_report import HourState, SignalLimits
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report
from soundtouch_watchdog.domain.wifi_report_text import wifi_report_lines

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.wifi_report import Link, Reading, WifiReport

DAY_BEFORE = DAY - timedelta(days=1)
A, B = "F0F000000001", "F0F000000002"

GOLDEN = """\
Wi-Fi per speaker and day on home, 2026-12-03 to 2026-12-04.

Legend: D dropout (Wi-Fi link gone)  N not reachable (port 8090 silent)
        C link change (access point or channel)  ? no ssh login
        . ok  - no samples
Signal: median and weakest reading of a day in dBm, closer to 0 is stronger:
        good -65 or better, fair -66 to -70, weak -71 to -76, very weak -77 or worse
Table:  samples = checks made of those expected, one every 60 seconds
        lost = checks without Wi-Fi, slow = on Wi-Fi but no answer, nologin = no ssh login
        tx_failed+ = failed sends the speaker counted, resets = times that count began anew
        links = last byte of the access point's address @ MHz : checks on it

Access points: 1c = ap-hall

Speaker A
              0     6     12    18   23
  2026-12-04  ..-.D...NCC.-----------?  lost 2  slow 1  links 1c@5300:10 1e@2437:1 \
(in checks)  no login 1 min, no samples 1426 min
  2026-12-03  -----------------------.  lost 0  slow 0  links 1c@5300:1 (in checks)  no samples 1439 min
  events 2026-12-04:
    04:00-04:03 dropout, 2 of 4 minutes lost
    08:00 not reachable, 1 of 1 minutes without an answer
    09:00 link 1c@5300 -> 1e@2437
    10:00 link 1e@2437 -> 1c@5300
    23:30 no ssh login: ssh refused

Speaker B
              0     6     12    18   23
  2026-12-04  ------------------------  lost 0  slow 0  links none (in checks)  no samples 1440 min
  2026-12-03  ------------.-----------  lost 0  slow 0  links 1f@5300:1 (in checks)  no samples 1439 min

day         speaker    samples  median  weakest  lost  slow  nologin  tx_failed+  resets  links
2026-12-04  Speaker A  14/1440  -60     -83      2     1     1        7           0       1c@5300:10 1e@2437:1
2026-12-03  Speaker A  1/1440   -60     -60      0     0     0        0           0       1c@5300:1
2026-12-04  Speaker B  0/1440   -       -        0     0     0        0           0       none
2026-12-03  Speaker B  1/1440   -60     -60      0     0     0        0           0       1f@5300:1"""


def _golden_report() -> WifiReport:
    # A few samples a day, at uneven times: an even hour apart they would read as sampled hourly.
    hours = [reading(at(clock)) for clock in ("00:00", "01:00", "03:00", "05:00", "06:07", "07:01")]
    first = [
        reading(at("23:00", DAY_BEFORE), tx_failed=5),
        *hours,
        reading(at("04:01")),
        lost(at("04:00")),
        lost(at("04:03")),
        silent(at("08:00")),
        reading(at("09:00"), link=HALL_2),
        reading(at("10:00"), link=HALL_5, tx_failed=12),
        reading(at("11:07"), signal_dbm=-83),
        reading(at("23:30"), outcome=SshOutcome.REFUSED, link=None, error="ssh refused"),
    ]
    first.sort(key=lambda seen: seen.ts)
    second = [reading(at("12:00", DAY_BEFORE), name="Speaker B", link=ATTIC_5)]
    names = {HALL_5.bssid: "ap-hall", "00:00:5e:00:53:99": "never seen"}
    return report_of({A: first, B: second}, days=2, access_points=names)


def test_the_text_is_laid_out_as_the_design_shows_it() -> None:
    assert "\n".join(wifi_report_lines(_golden_report())) == GOLDEN


@pytest.mark.parametrize(
    ("last", "letters"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)], ids=["clock-forward", "clock-back"]
)
def test_a_day_the_clock_changed_has_a_letter_per_hour_it_had_and_says_so(last: date, letters: int) -> None:
    lines = wifi_report_lines(report_of({A: [reading(at("23:00", last))]}, last=last))
    [day] = [line for line in lines if line.startswith(f"  {last}  ")]
    assert day[14 : 14 + letters] == "-" * (letters - 1) + "."
    assert day[14 + letters :].strip().startswith("lost")
    assert "A day the clock changed has 23 or 25 letters, from its midnight on." in lines


def test_the_legend_names_the_site_s_own_limits_and_interval() -> None:
    limits = SignalLimits(good=-50, fair=-60, weak=-70)
    text = "\n".join(wifi_report_lines(report_of({A: [reading(at("08:00"))]}, limits=limits, interval_s=300)))
    assert "good -50 or better, fair -51 to -60, weak -61 to -70, very weak -71 or worse" in text
    assert "one every 300 seconds" in text


def test_an_ordinary_week_does_not_mention_the_clock() -> None:
    assert not any("clock changed" in line for line in wifi_report_lines(_golden_report()))


def _busy_day() -> list[Reading]:
    links: list[Link] = [HALL_5, HALL_2, ATTIC_5]
    return [
        seen
        for hour in range(12)
        for seen in (lost(at(f"{hour:02d}:00")), reading(at(f"{hour:02d}:30"), link=links[hour % 3]))
    ]


def test_a_day_tells_its_first_eight_events_in_time_order_and_counts_the_rest() -> None:
    lines = wifi_report_lines(report_of({A: _busy_day()}))
    start = lines.index(f"  events {DAY}:")
    told = lines[start + 1 : start + 10]
    assert [line.split()[0] for line in told[:8]] == [
        "00:00", "01:00", "01:30", "02:00", "02:30", "03:00", "03:30", "04:00",
    ]  # fmt: skip
    # Twelve dropouts and eleven changes.
    assert told[8] == "    +15 more events"


def test_a_host_key_fix_is_told_whole() -> None:
    fix = "the host key changed; if you replaced the speaker, run: ssh-keygen -f /var/lib/w/known_hosts -R 192.0.2.21"
    seen = [reading(at("08:00"), outcome=SshOutcome.HOSTKEY, link=None, error=fix)]
    assert f"    08:00 no ssh login: {fix}" in wifi_report_lines(report_of({A: seen}))


def test_a_window_without_any_sample_asks_whether_sampling_runs() -> None:
    lines = wifi_report_lines(report_of({}))
    assert lines[-1] == "No sample was recorded in these days: is Wi-Fi sampling running?"


# --- the message --------------------------------------------------------------------------------


def test_the_report_alone_names_each_speaker_by_name_with_its_figures() -> None:
    message = with_wifi_report(None, _golden_report())
    figures = "Speaker A lost 2 slow 1 (no login 1 min, no samples 1426 min), Speaker B no samples"
    headline = f"Wi-Fi 2026-12-04: {figures}"
    assert message.subject == f"[home] soundtouch-watchdog: {headline}"
    assert message.body == "\n".join(wifi_report_lines(_golden_report()))
    assert not message.urgent
    assert message.document is not None
    assert message.document.parts == {MessagePart.WIFI_REPORT}
    assert message.document.summary.notes == (
        "Wi-Fi report: 1 dropout, 1 min without an answer, 1 min without a login, 2866 min without samples"
        " on 2026-12-04",
    )


@pytest.mark.parametrize("urgent", [True, False])
def test_the_report_follows_a_message_and_keeps_its_urgency(*, urgent: bool) -> None:
    document = Document(title="s", summary=Summary(site="home", alerts=1), blocks=(Note(("x",)),))
    first = Message(subject="s", body=render_text(document), urgent=urgent, document=document)
    both = with_wifi_report(first, _golden_report())
    assert both.subject.startswith("s; Wi-Fi 2026-12-04: Speaker A lost 2 slow 1 (")
    assert both.body.startswith("x\n\nWi-Fi per speaker and day on home")
    assert both.urgent is urgent


def test_a_day_without_a_sample_says_so_although_the_window_has_some() -> None:
    message = with_wifi_report(None, report_of({B: [reading(at("12:00", DAY_BEFORE))]}, days=2))
    assert message.subject.endswith("Wi-Fi 2026-12-04: NO SAMPLES - is sampling running?")
    assert message.document is not None
    assert message.document.summary.notes == ("Wi-Fi report: no samples on 2026-12-04",)
    assert "2026-12-03  ------------.-----------" in message.body


def test_a_subject_names_the_speakers_in_trouble_before_the_healthy_ones_it_cuts() -> None:
    crowd = {f"F0F0000001{i:02d}": filled([reading(at("08:00"), name=f"Attic {i:02d}")]) for i in range(12)}
    seen = {
        **crowd,
        A: filled(silent(at("08:00") + 60 * minute) for minute in range(20)),
        B: filled([replace(lost(at("08:00")), name="Workshop")]),
    }
    subject = with_wifi_report(None, report_of(seen)).subject
    assert "Wi-Fi 2026-12-04: Workshop lost 1 slow 0, Speaker A lost 0 slow 20, Attic 00 lost 0 slow 0" in subject
    assert subject.endswith(", +6 more")


def test_a_subject_counts_minutes_as_the_page_does() -> None:
    seen = [*(lost(at(f"08:{minute:02d}")) for minute in range(0, 60, 5)), silent(at("09:00"))]
    subject = with_wifi_report(None, report_of({A: filled(seen, every_s=300)}, interval_s=300)).subject
    assert subject.endswith("Speaker A lost 60 slow 5")


def test_a_subject_names_eight_speakers_with_short_names_and_counts_the_rest() -> None:
    report = report_of({A: filled([reading(at("08:00"))])})
    [speaker] = report.speakers
    crowd = tuple(replace(speaker, device_id=str(i), name=f"Speaker {i} {'x' * 40}") for i in range(10))
    subject = with_wifi_report(None, replace(report, speakers=crowd)).subject
    assert subject.count(" lost ") == 8
    assert subject.endswith(", +2 more")
    assert max(len(name) for name in subject.split(": ")[-1].split(", ")) <= 24 + len(" lost 0 slow 0")


# --- a day little is known of, a speaker on no network ------------------------------------------


def _day(each: Callable[[int], Reading], *, minutes: range = range(1440)) -> list[Reading]:
    return [each(at("00:00") + 60 * minute) for minute in minutes]


def test_a_subject_names_the_unknown_time_from_fifteen_minutes_on() -> None:
    well = _day(reading)
    subjects = [
        with_wifi_report(None, report_of({A: seen})).subject.partition(": Speaker A ")[2]
        for seen in (well, well[14:], well[15:], [*_day(refused)[:10], *well[15:]], [*well[:5], *_day(refused)[5:]])
    ]
    assert subjects == [
        "lost 0 slow 0",
        "lost 0 slow 0",
        "lost 0 slow 0 (no samples 15 min)",
        "lost 0 slow 0 (no login 10 min, no samples 5 min)",
        "lost 0 slow 0 (no login 1435 min)",
    ]


def test_a_headline_leaves_out_the_few_unknown_minutes_of_each_speaker() -> None:
    crowd = {f"F0F0000001{i:02d}": _day(reading)[14:] for i in range(3)}
    few = with_wifi_report(None, report_of(crowd)).document
    much = with_wifi_report(None, report_of({**crowd, A: _day(refused)})).document
    assert few is not None
    assert much is not None
    assert few.summary.notes == ("Wi-Fi report: 0 dropouts on 2026-12-04",)
    assert much.summary.notes == ("Wi-Fi report: 0 dropouts, 1440 min without a login on 2026-12-04",)


def test_the_text_tells_a_speaker_on_no_network_apart_and_explains_the_letter() -> None:
    seen = [*_day(off_wifi)[:120], *_day(reading)[120:]]
    report = report_of({A: seen})
    lines = wifi_report_lines(report)
    assert f"  {DAY}  WW{'.' * 22}  lost 0  slow 0  links 1c@5300:1320 (in checks)  not on Wi-Fi 120 min" in lines
    assert "    00:00 answered while on no Wi-Fi, 120 minutes in all" in lines
    assert "        W not on Wi-Fi (it answered, and its radio is on no network)" in lines
    head, row = (line.split() for line in lines[-2:])
    assert dict(zip(head, [*row[:1], " ".join(row[1:3]), *row[3:]], strict=False))["offwifi"] == "120"
    message = with_wifi_report(None, report)
    assert message.subject.endswith("Speaker A lost 0 slow 0 (not on Wi-Fi 120 min)")
    assert message.document is not None
    assert message.document.summary.notes == ("Wi-Fi report: 0 dropouts, 120 min not on Wi-Fi on 2026-12-04",)


def test_an_ordinary_report_does_not_explain_what_it_does_not_have() -> None:
    text = "\n".join(wifi_report_lines(report_of({A: _day(reading)})))
    assert not [
        words
        for words in ("not on Wi-Fi", "offwifi", "no Wi-Fi,", "check failed", "nocheck", "(in checks)")
        if words in text
    ]


def test_a_check_that_failed_is_never_told_as_a_failed_login() -> None:
    report = report_of({A: [*_day(check_failed)[:120], *_day(reading)[120:]]})
    lines = wifi_report_lines(report)
    [day] = [line for line in lines if line.startswith(f"  {DAY}  F")]
    assert day.startswith(f"  {DAY}  FF{'.' * 22}  lost 0  slow 0  ")
    assert day.endswith(" (in checks)  check failed 120 min")
    assert "    00:00 the check failed: sh: iw: not found" in lines
    assert "        F check failed (it brought no usable answer, for another reason than a login)" in lines
    head, row = (line.split() for line in lines[-2:])
    told = dict(zip(head, [*row[:1], " ".join(row[1:3]), *row[3:]], strict=False))
    assert (told["nologin"], told["nocheck"]) == ("0", "120")
    message = with_wifi_report(None, report)
    assert message.subject.endswith("Speaker A lost 0 slow 0 (check failed 120 min)")
    assert message.document is not None
    assert message.document.summary.notes == ("Wi-Fi report: 0 dropouts, 120 min with a failed check on 2026-12-04",)


def test_the_minutes_on_no_network_count_among_the_events_left_out() -> None:
    drops = [lost(at(f"{hour:02d}:{hour:02d}")) for hour in range(10)]
    lines = wifi_report_lines(report_of({A: [*drops, off_wifi(at("23:00"))]}))
    assert "    +3 more events" in lines


def test_every_state_of_an_hour_has_a_letter_of_its_own_and_a_mark_in_the_mail() -> None:
    seen = [
        lost(at("01:00")), silent(at("02:00")), off_wifi(at("03:00")), reading(at("04:00")),
        reading(at("05:00"), link=ATTIC_5), refused(at("06:00")), check_failed(at("07:00")),
    ]  # fmt: skip
    report = report_of({A: seen})
    assert {cell.state for cell in report.speakers[0].days[0].cells} == set(HourState) == set(MARKS)
    assert "  2026-12-04  -DNW.C?F---" in "\n".join(wifi_report_lines(report))
