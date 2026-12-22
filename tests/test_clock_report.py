"""The clock repair report: what it says, which records it owes, and how a delivery marks them."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult, starts_window
from soundtouch_watchdog.domain.clock_report import (
    ClockReport,
    RepairKey,
    mark_reported,
    owed_reports,
    with_clock_reports,
)
from soundtouch_watchdog.domain.digest import Message

R = ClockRepairResult
AT = 1_790_519_120  # 2026-09-27 14:25:20 UTC
BEFORE = 1_420_070_405  # 2015-01-01 00:00:05 UTC: 4287 d 14 h 25 min 15 s behind AT
AFTER = AT + 25
WINDOW = 21_600
ONE, TWO, THREE = "F0F000000001", "F0F000000002", "F0F000000003"
NAMES = {ONE: "Speaker 1", TWO: "Speaker 2", THREE: "Speaker 3"}
RTL_OVERRIDE = chr(0x202E)

HELD = ClockRepairRecord(
    at=AT,
    result=R.HELD,
    clock_before=BEFORE,
    source="ntp.example",
    clock_after=AFTER,
    detail="192.0.2.1 rc 1: ntpd: no reply; ntp.example rc 0",
    reported=False,
)
NOT_CONNECTED = replace(
    HELD, result=R.NOT_CONNECTED, source=None, clock_after=None, detail="192.0.2.1 rc 255: ssh: connect timed out"
)


def _report(record: ClockRepairRecord = HELD, *, device_id: str = ONE) -> ClockReport:
    [report] = owed_reports({device_id: record}, names=NAMES, window_s=WINDOW)
    return report


def _body(*reports: ClockReport) -> str:
    message = with_clock_reports(None, reports, site="home", tz=UTC)
    assert message is not None
    return message.body


def test_the_report_says_every_part_of_the_attempt() -> None:
    lines = _body(_report()).splitlines()
    assert lines == [
        "Clock repairs:",
        "  Speaker 1: held",
        "    Clock before: 2015-01-01 00:00:05 UTC, 4287 d 14 h behind the watchdog's time",
        "    Tried: 192.0.2.1 rc 1: ntpd: no reply; ntp.example rc 0",
        "    Source used: ntp.example",
        "    Clock after: 2026-09-27 14:25:45 UTC",
        "    Next attempt: only if the clock is reset again, not before 2026-09-27 20:26 UTC",
    ]


@pytest.mark.parametrize("result", [R.DID_NOT_HOLD, R.NOT_VERIFIED, R.NO_TIME, R.DRY_RUN])
def test_a_result_that_did_not_set_the_clock_for_good_names_its_next_attempt(result: ClockRepairResult) -> None:
    # Only a clock that held needs no further attempt; every other result is tried again after its window.
    lines = _body(_report(replace(HELD, result=result))).splitlines()
    assert lines[-1] == "    Next attempt: not before 2026-09-27 20:26 UTC"


def test_a_result_that_starts_no_window_says_it_is_retried_on_the_next_pass() -> None:
    assert not starts_window(NOT_CONNECTED)
    lines = _body(_report(NOT_CONNECTED)).splitlines()
    assert "    Source used: none" in lines
    assert "    Clock after: not read" in lines
    assert lines[-1] == "    Next attempt: on the next pass"


def test_the_window_end_is_the_domains_window_decision() -> None:
    # Every result that starts a window shows its end; the one that does not, none.
    for result in R:
        if result is R.IN_PROGRESS:
            continue
        report = _report(replace(HELD, result=result))
        assert (report.window_ends_at is not None) is starts_window(report.record)
        assert report.window_ends_at in (None, AT + WINDOW)


def test_a_clock_ahead_and_an_unread_clock_before() -> None:
    ahead = _body(_report(replace(HELD, clock_before=AT + 3 * 3600 + 120)))
    assert "    Clock before: 2026-09-27 17:27:20 UTC, 3 h 2 min ahead of the watchdog's time" in ahead.splitlines()
    unread = _body(_report(replace(HELD, clock_before=None)))
    assert "    Clock before: not read" in unread.splitlines()


@pytest.mark.parametrize("epoch", [10**18, -(10**18)], ids=["far-future", "far-past"])
def test_a_clock_no_calendar_can_show_is_reported_by_its_number(epoch: int) -> None:
    lines = _body(_report(replace(HELD, clock_before=epoch, clock_after=epoch))).splitlines()
    assert any(line.startswith(f"    Clock before: epoch {epoch} (not a date)") for line in lines)
    assert f"    Clock after: epoch {epoch} (not a date)" in lines


def test_every_field_from_elsewhere_is_stripped_of_control_characters_and_clipped() -> None:
    names = {ONE: "Speaker\n1\x1b[31m"}
    record = replace(HELD, source=f"ntp{RTL_OVERRIDE}.example\nFAKE", detail="rc 0\nFAKE: forged line " + "x" * 1000)
    [report] = owed_reports({ONE: record}, names=names, window_s=WINDOW)
    lines = _body(report).splitlines()
    assert "  Speaker1[31m: held" in lines
    assert "    Source used: ntp.exampleFAKE" in lines
    tried = next(line for line in lines if line.startswith("    Tried: "))
    assert len(tried) == len("    Tried: ") + 300
    assert tried.endswith("...")
    assert not any(line.startswith("FAKE") for line in lines)


#: A fix as the ssh setter words it, with a state directory as long as a test's tmp_path.
_FIX = "the speaker's ssh host key changed; if it was reset, run: ssh-keygen -R 192.0.2.11 -f /" + "d" * 90 + "/kh"


def test_a_fix_is_shown_whole_on_its_own_line_after_tried_however_long_tried_is() -> None:
    # Tried: is clipped at its field's end; the fix is a field of its own and so is never cut by it.
    record = replace(NOT_CONNECTED, detail="192.0.2.1 rc 255: ssh host key changed; " + "x" * 1000, fix=_FIX)
    lines = _body(_report(record)).splitlines()
    tried = next(index for index, line in enumerate(lines) if line.startswith("    Tried: "))
    assert lines[tried].endswith("...")
    assert lines[tried + 1] == f"    Fix: {_FIX}"


def test_a_fix_is_stripped_of_control_characters_too() -> None:
    record = replace(NOT_CONNECTED, fix=f"run{RTL_OVERRIDE}: ssh-keygen\nFAKE: forged line")
    lines = _body(_report(record)).splitlines()
    assert "    Fix: run: ssh-keygenFAKE: forged line" in lines
    assert not any(line.startswith("FAKE") for line in lines)


def test_a_fix_naming_a_long_state_directory_is_shown_whole() -> None:
    # The fix names two paths (ssh-keygen and known_hosts): one field's bound would cut the command.
    fix = "the speaker's ssh host key changed; if it was reset, run: ssh-keygen -R 192.0.2.11 -f /" + "d" * 400 + "/kh"
    lines = _body(_report(replace(NOT_CONNECTED, fix=fix))).splitlines()
    assert f"    Fix: {fix}" in lines


@pytest.mark.parametrize("letter", ["d", "\u00fc", "\u5bb6", "\U0001f50a"], ids=["1 byte", "2", "3", "4"])
def test_a_long_fix_is_cut_at_2000_bytes_between_two_characters(letter: str) -> None:
    fix = "run: ssh-keygen -f /" + letter * 2000
    [shown] = [line for line in _body(_report(replace(NOT_CONNECTED, fix=fix))).splitlines() if "Fix:" in line]
    kept = shown.removeprefix("    Fix: ")
    assert 2000 - len(letter.encode()) < len(kept.encode()) <= 2000
    assert fix.startswith(kept.removesuffix("..."))


def test_a_fix_naming_a_path_that_is_not_unicode_does_not_stop_the_report() -> None:
    assert "    Fix: run: /\udce9" in _body(_report(replace(NOT_CONNECTED, fix="run: /\udce9"))).splitlines()


def test_a_clock_read_at_the_watchdog_s_own_time_is_not_called_ahead() -> None:
    lines = _body(_report(replace(HELD, clock_before=AT))).splitlines()
    assert "    Clock before: 2026-09-27 14:25:20 UTC, the same as the watchdog's time" in lines


@pytest.mark.parametrize(
    ("at", "shown"),
    [
        # The window ends at 20:25:00: that minute is not early.
        (AT - 20, "2026-09-27 20:25"),
        # It ends at 20:25:01 or 20:25:20: a pass at 20:25 is still inside it, so the next whole minute.
        (AT - 19, "2026-09-27 20:26"),
        (AT, "2026-09-27 20:26"),
    ],
)
def test_the_next_attempt_is_never_shown_before_the_window_ends(at: int, shown: str) -> None:
    lines = _body(_report(replace(HELD, at=at, result=R.DID_NOT_HOLD))).splitlines()
    assert lines[-1] == f"    Next attempt: not before {shown} UTC"


def test_a_report_with_no_fix_has_no_fix_line() -> None:
    lines = _body(_report(NOT_CONNECTED)).splitlines()
    assert NOT_CONNECTED.fix is None
    assert not [line for line in lines if "Fix:" in line]


def test_a_long_name_and_source_are_clipped_too() -> None:
    names = {ONE: "n" * 1000}
    [report] = owed_reports({ONE: replace(HELD, source="s" * 1000)}, names=names, window_s=WINDOW)
    lines = _body(report).splitlines()
    assert lines[1] == "  " + "n" * 297 + "...: held"
    assert lines[4] == "    Source used: " + "s" * 297 + "..."


def test_a_speaker_with_no_known_name_is_named_by_its_device_id() -> None:
    [report] = owed_reports({ONE: HELD}, names={}, window_s=WINDOW)
    assert report.speaker == ONE


def test_every_unreported_record_is_owed_but_one_in_progress_never_is() -> None:
    records = {
        THREE: replace(HELD, result=R.DRY_RUN),
        ONE: HELD,
        TWO: replace(HELD, result=R.IN_PROGRESS),
        "F0F000000004": replace(HELD, reported=True),
    }
    reports = owed_reports(records, names=NAMES, window_s=WINDOW)
    assert [r.key for r in reports] == [RepairKey(ONE, AT), RepairKey(THREE, AT)]


def test_reports_ride_after_the_pass_s_digest_and_name_themselves_in_its_subject() -> None:
    digest = Message(subject="[home] soundtouch-watchdog: 1 alert", body="the digest", urgent=True)
    message = with_clock_reports(digest, [_report(), _report(device_id=TWO)], site="home", tz=UTC)
    assert message is not None
    assert message.subject == "[home] soundtouch-watchdog: 1 alert; 2 clock repairs"
    assert message.body.startswith("the digest\n\nClock repairs:\n")
    assert message.urgent


def test_reports_alone_make_a_message_of_their_own_that_is_not_urgent() -> None:
    message = with_clock_reports(None, [_report()], site="home", tz=UTC)
    assert message is not None
    assert message.subject == "[home] soundtouch-watchdog: 1 clock repair"
    assert not message.urgent


def test_no_report_leaves_the_message_as_it_was() -> None:
    digest = Message(subject="s", body="b", urgent=False)
    assert with_clock_reports(digest, [], site="home", tz=UTC) is digest
    assert with_clock_reports(None, [], site="home", tz=UTC) is None


def test_a_delivery_marks_only_the_record_it_carried() -> None:
    newer = replace(HELD, at=AT + 600)
    records = {ONE: HELD, TWO: newer, THREE: replace(HELD, result=R.IN_PROGRESS)}
    marked = mark_reported(records, [RepairKey(ONE, AT), RepairKey(TWO, AT), RepairKey(THREE, AT)])
    assert marked[ONE] == replace(HELD, reported=True)
    assert marked[TWO] == newer  # a newer attempt on the same speaker is still owed
    assert marked[THREE] == records[THREE]  # an attempt still running is never marked
    assert records[ONE] is HELD  # the input is untouched


def test_a_carried_record_that_is_gone_marks_nothing() -> None:
    assert mark_reported({}, [RepairKey(ONE, AT)]) == {}
