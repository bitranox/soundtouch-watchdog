"""Replaying an existing guard's journal through the watchdog's own alert policy.

The thresholds the watchdog ships were measured by an earlier guard against its journal. This
replay re-checks them through THIS policy: every guard run becomes one reading, each wake of a
poller one pass, each speaker line one speaker's reading, and the policy decides what would have
been sent. A synthetic journal stands in for the real one here; the real journals stay on the
owner's machines.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from replay_guard_journal import (
    DEFAULT_POLICY,
    GuardRun,
    Pass,
    main,
    parse_journal,
    parse_runs,
    replay,
    resample,
    run_reading,
    sweep,
)

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, SITE_SUBJECT, FindingKind
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from pathlib import Path

K = FindingKind
T0 = 1_787_000_400  # a whole ten minutes, so phases line up with the synthetic runs
GUARD_KINDS = {K.UNREACHABLE, K.SHORT, K.WEDGED, K.ACCOUNT_SHORT}
UNIT = "soundtouch-presets-check.service"


def _stamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _systemd(epoch: int, message: str) -> str:
    return f"{_stamp(epoch)} host systemd[1]: {message}"


def _guard(epoch: int, line: str) -> str:
    return f"{_stamp(epoch)} host soundtouch_presets.py[42]: {line}"


def _run(epoch: int, *speaker_lines: str, unit: str = UNIT) -> list[str]:
    return [
        _systemd(epoch, f"Starting {unit} - Restore presets..."),
        *(_guard(epoch, line) for line in speaker_lines),
        _systemd(epoch, f"Finished {unit} - Restore presets."),
    ]


def _ok(name: str) -> str:
    return f"{name:<18} ok                   wanted=6 found=6"


def _down(name: str) -> str:
    return f"{name:<18} unreachable          wanted=6"


def _journal(*runs: list[str]) -> list[str]:
    return [line for run in runs for line in run]


def _passes(runs: list[GuardRun]) -> list[Pass]:
    """One pass per run, woken at the run's own start: a journal already at the pass cadence."""
    return [Pass(run.at, run) for run in runs]


def _json_line(
    epoch: int,
    message: str,
    *,
    unit: str | None = None,
    cgroup_unit: str | None = None,
    microseconds: int | None = None,
) -> str:
    """One ``journalctl -o json`` entry. `microseconds` overrides the whole-second `epoch`
    conversion, to probe sub-second precision without changing which second it falls in."""
    us = microseconds if microseconds is not None else epoch * 1_000_000
    payload: dict[str, object] = {"__REALTIME_TIMESTAMP": str(us), "MESSAGE": message}
    if unit is not None:
        payload["UNIT"] = unit
    if cgroup_unit is not None:
        payload["_SYSTEMD_UNIT"] = cgroup_unit
    return json.dumps(payload)


def _json_systemd(epoch: int, message: str, *, unit: str = UNIT) -> str:
    return _json_line(epoch, message, unit=unit)


def _json_guard(epoch: int, line: str, *, unit: str = UNIT) -> str:
    return _json_line(epoch, line, cgroup_unit=unit)


def _json_run(epoch: int, *speaker_lines: str, unit: str = UNIT) -> list[str]:
    return [
        _json_systemd(epoch, f"Starting {unit} - Restore presets...", unit=unit),
        *(_json_guard(epoch, line, unit=unit) for line in speaker_lines),
        _json_systemd(epoch, f"Finished {unit} - Restore presets.", unit=unit),
    ]


# --- reading the journal -----------------------------------------------------------------------


def test_a_run_is_everything_between_its_start_and_its_end_stamped_by_its_start() -> None:
    lines = _journal(_run(T0, _ok("Speaker 1"), _down("Speaker 2")), _run(T0 + 120, _ok("Speaker 1")))
    runs = parse_runs(lines)
    assert [run.at for run in runs] == [T0, T0 + 120]
    assert [run.unit for run in runs] == [UNIT, UNIT]
    assert [(line.speaker, line.status) for line in runs[0].speakers] == [
        ("Speaker 1", "ok"),
        ("Speaker 2", "unreachable"),
    ]


def test_a_real_oneshot_run_deactivates_before_it_finishes_and_reports_its_cpu_after() -> None:
    # What systemd really logs around a oneshot unit; the lines after the run belong to no run.
    lines = [
        _systemd(T0, f"Starting {UNIT} - Restore presets..."),
        _guard(T0 + 1, _ok("Speaker 1")),
        _systemd(T0 + 2, f"{UNIT}: Deactivated successfully."),
        _guard(T0 + 2, _down("Speaker 2")),
        _systemd(T0 + 2, f"Finished {UNIT} - Restore presets."),
        _systemd(T0 + 2, f"{UNIT}: Consumed 1.234s CPU time."),
    ]
    journal = parse_journal(lines)
    assert [[line.speaker for line in run.speakers] for run in journal.runs] == [["Speaker 1"]]
    # Dropped, but counted: a guard whose stdout is flushed at exit logs after systemd's end.
    assert journal.orphan_lines == 1


def test_a_failed_run_with_no_finished_line_is_closed_by_the_next_start() -> None:
    lines = [
        _systemd(T0, f"Starting {UNIT} - Restore presets..."),
        _guard(T0 + 1, _down("Speaker 1")),
        "Traceback (most recent call last):",
        _systemd(T0 + 2, f"{UNIT}: Main process exited, code=exited, status=1/FAILURE"),
        _systemd(T0 + 2, f"{UNIT}: Failed with result 'exit-code'."),
        _systemd(T0 + 2, f"Failed to start {UNIT} - Restore presets."),
        *_run(T0 + 120, _ok("Speaker 1")),
    ]
    runs = parse_runs(lines)
    assert [(run.at, [line.status for line in run.speakers]) for run in runs] == [
        (T0, ["unreachable"]),
        (T0 + 120, ["ok"]),
    ]


def test_another_units_end_does_not_close_the_open_run() -> None:
    other = "soundtouch-presets.service"
    lines = [
        _systemd(T0, f"Starting {UNIT} - Restore presets..."),
        _systemd(T0 + 1, f"{other}: Deactivated successfully."),
        _systemd(T0 + 1, f"Finished {other} - Restore presets."),
        _guard(T0 + 1, _ok("Speaker 1")),
        _systemd(T0 + 2, f"Finished {UNIT} - Restore presets."),
    ]
    assert [line.speaker for line in parse_runs(lines)[0].speakers] == ["Speaker 1"]


def test_a_start_while_another_units_run_is_open_is_counted() -> None:
    # Two units merged in one journal: their lines cannot be told apart, so the overlap is reported.
    other = "soundtouch-presets.service"
    lines = [
        _systemd(T0, f"Starting {UNIT} - Restore presets..."),
        _guard(T0 + 1, _ok("Speaker 1")),
        *_run(T0 + 1, _ok("Speaker 1"), unit=other),
        _systemd(T0 + 2, f"Finished {UNIT} - Restore presets."),
    ]
    assert parse_journal(lines).overlapping_starts == 1
    assert (
        parse_journal(
            _journal(_run(T0, _ok("Speaker 1")), _run(T0 + 1, _ok("Speaker 1"), unit=other))
        ).overlapping_starts
        == 0
    )


def test_a_start_with_an_unreadable_stamp_opens_no_run_and_its_lines_join_none() -> None:
    lines = [
        *_run(T0, _ok("Speaker 1")),
        f"2026-08-21T25:61:00+00:00 host systemd[1]: Starting {UNIT} - Restore presets...",
        _guard(T0 + 120, _down("Speaker 1")),
        _systemd(T0 + 120, f"Finished {UNIT} - Restore presets."),
    ]
    journal = parse_journal(lines)
    assert [[line.status for line in run.speakers] for run in journal.runs] == [["ok"]]
    assert journal.bad_stamps == 1


def test_runs_out_of_time_order_are_sorted_and_counted() -> None:
    # A clock stepped back mid-journal: the replay reads the runs in time order.
    lines = _journal(_run(T0 + 600, _ok("Speaker 1")), _run(T0, _down("Speaker 1")), _run(T0 + 1200, _ok("Speaker 1")))
    journal = parse_journal(lines)
    assert [run.at for run in journal.runs] == [T0, T0 + 600, T0 + 1200]
    assert journal.reordered_runs == 1


def test_a_speaker_name_with_spaces_and_lowercase_words_is_kept_whole() -> None:
    runs = parse_runs(_run(T0, _ok("Kitchen upper floor")))
    assert [line.speaker for line in runs[0].speakers] == ["Kitchen upper floor"]


def test_a_run_still_open_at_the_end_of_the_journal_counts() -> None:
    lines = _run(T0, _ok("Speaker 1"))[:-1]
    assert [run.at for run in parse_runs(lines)] == [T0]


def test_a_line_the_replay_cannot_read_is_counted_not_guessed() -> None:
    lines = _run(T0, _ok("Speaker 1"), "Speaker 2          sideways             wanted=6", "restoring button 3")
    run = parse_runs(lines)[0]
    assert [line.speaker for line in run.speakers] == ["Speaker 1"]
    assert run.unread == ("Speaker 2          sideways             wanted=6", "restoring button 3")


def test_lines_before_the_first_start_belong_to_no_run() -> None:
    lines = [_guard(T0 - 60, _ok("Speaker 1")), *_run(T0, _ok("Speaker 1"))]
    assert len(parse_runs(lines)) == 1


def test_an_offset_without_a_colon_is_read_too() -> None:
    lines = [line.replace("+00:00", "+0000") for line in _run(T0, _ok("Speaker 1"))]
    assert parse_runs(lines)[0].at == T0


def test_a_stamp_with_fractional_seconds_is_read_to_the_whole_second() -> None:
    # journalctl -o short-iso-precise
    lines = [line.replace("+00:00", ".734512+00:00", 1) for line in _run(T0, _ok("Speaker 1"))]
    assert parse_runs(lines)[0].at == T0


# --- reading a json journal (journalctl -o json) -------------------------------------------------


def test_a_json_journal_is_detected_from_its_first_non_blank_line() -> None:
    lines = _json_run(T0, _ok("Speaker 1"), _down("Speaker 2"))
    runs = parse_runs(lines)
    assert [run.at for run in runs] == [T0]
    assert [run.unit for run in runs] == [UNIT]
    assert [(line.speaker, line.status) for line in runs[0].speakers] == [
        ("Speaker 1", "ok"),
        ("Speaker 2", "unreachable"),
    ]


def test_a_json_journal_preceded_by_a_blank_line_is_still_detected() -> None:
    lines = ["", "  ", *_json_run(T0, _ok("Speaker 1"))]
    assert parse_runs(lines)[0].at == T0


def test_json_and_short_iso_journals_of_the_same_content_read_identically() -> None:
    json_lines = _json_run(T0, _ok("Speaker 1"), _down("Speaker 2"))
    short_iso_lines = _run(T0, _ok("Speaker 1"), _down("Speaker 2"))
    assert parse_journal(json_lines) == parse_journal(short_iso_lines)


def test_the_realtime_timestamp_is_kept_exact_to_the_microsecond_before_flooring() -> None:
    """__REALTIME_TIMESTAMP is whole microseconds since the epoch: a value one microsecond short
    of the next second must still floor into the EARLIER second, not round up to it."""
    lines = _json_run(T0, _ok("Speaker 1"))
    just_under_next_second = (T0 + 1) * 1_000_000 - 1
    lines[0] = _json_line(
        T0,
        f"Starting {UNIT} - Restore presets...",
        unit=UNIT,
        microseconds=just_under_next_second,
    )
    assert parse_runs(lines)[0].at == T0


def test_a_line_that_is_not_valid_json_is_skipped_like_an_unreadable_short_iso_line() -> None:
    """Once the FIRST non-blank line establishes the format as json, a later line that is not
    valid JSON is dropped rather than crashing the parse -- the json analogue of a short-iso line
    that does not match the timestamp pattern."""
    run_lines = _json_run(T0, _ok("Speaker 1"))
    lines = [run_lines[0], "not json at all", *run_lines[1:]]
    assert len(parse_runs(lines)) == 1
    assert parse_runs(lines)[0].at == T0


def test_a_json_line_naming_neither_unit_nor_systemd_unit_is_skipped() -> None:
    lines = [
        *_json_run(T0, _ok("Speaker 1")),
        json.dumps({"__REALTIME_TIMESTAMP": str(T0 * 1_000_000), "MESSAGE": "x"}),
    ]
    run = parse_runs(lines)[0]
    assert run.unread == ()


def _json_user_run(epoch: int, *speaker_lines: str) -> list[str]:
    """A guard run under a user manager: systemd --user's own lines name the unit in
    ``USER_UNIT`` and the guard's output names it in ``_SYSTEMD_USER_UNIT``, while both carry the
    manager's own ``_SYSTEMD_UNIT`` (``user@1000.service``) instead."""
    manager = {"_SYSTEMD_UNIT": "user@1000.service"}

    def entry(message: str, **fields: str) -> str:
        return json.dumps({"__REALTIME_TIMESTAMP": str(epoch * 1_000_000), "MESSAGE": message, **manager, **fields})

    return [
        entry(f"Starting {UNIT} - Restore presets...", USER_UNIT=UNIT),
        *(entry(line, _SYSTEMD_USER_UNIT=UNIT) for line in speaker_lines),
        entry(f"Finished {UNIT} - Restore presets.", USER_UNIT=UNIT),
    ]


def test_a_json_journal_of_a_user_unit_reads_like_its_short_iso_form() -> None:
    """short-iso tells systemd's lines by their identifier, which is ``systemd`` for the user
    manager too; json must tell them by ``USER_UNIT`` as it does by ``UNIT`` for a system unit."""
    json_lines = _json_user_run(T0, _ok("Speaker 1"), _down("Speaker 2"))
    short_iso_lines = _run(T0, _ok("Speaker 1"), _down("Speaker 2"))

    journal = parse_journal(json_lines)

    assert [run.at for run in journal.runs] == [T0]
    assert journal == parse_journal(short_iso_lines)


def test_the_command_does_not_warn_about_a_json_journal_at_the_normal_cadence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end through ``main()``: a json journal at the pass cadence replays with no empty
    wake and no warning. Both formats floor to the same whole seconds, so this proves the json
    path reaches the replay, not that json is more precise."""
    starts = [T0 + 600 * i for i in range(5)]
    lines = [line for start in starts for line in _json_run(start, _ok("Speaker 1"))]
    journal = tmp_path / "guard.json"
    journal.write_text("\n".join(lines) + "\n")

    assert main(["--file", str(journal), "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert max(report["empty_wakes_by_phase"]) == 0
    assert "found no newer guard run" not in capsys.readouterr().err


# --- one run as one reading --------------------------------------------------------------------


def test_a_speaker_that_answered_speaks_for_every_kind_the_guard_judged() -> None:
    findings, observed = run_reading(parse_runs(_run(T0, _ok("Speaker 1")))[0])
    assert findings == ()
    assert all(observed.covers(AlertKey(kind, "Speaker 1")) for kind in GUARD_KINDS)


def test_a_speaker_that_did_not_answer_speaks_only_for_unreachable() -> None:
    findings, observed = run_reading(parse_runs(_run(T0, _down("Speaker 1")))[0])
    assert [(f.kind, f.subject) for f in findings] == [(K.UNREACHABLE, "Speaker 1")]
    assert observed.covers(AlertKey(K.UNREACHABLE, "Speaker 1"))
    assert not observed.covers(AlertKey(K.SHORT, "Speaker 1"))


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("short", K.SHORT),
        ("account-short", K.ACCOUNT_SHORT),
        ("wedged", K.WEDGED),
        ("radio-not-mounted", K.UNREACHABLE),
    ],
)
def test_each_guard_status_is_the_watchdog_kind_for_the_same_fault(status: str, kind: FindingKind) -> None:
    # radio-not-mounted: the speaker answers but cannot play, which the watchdog counts on the
    # unreachable streak (C1 decision 8).
    run = parse_runs(_run(T0, f"Speaker 1          {status:<20} wanted=6"))[0]
    assert [f.kind for f in run_reading(run)[0]] == [kind]


SERVICE_REFUSED = (
    "error                wanted=6  [GET http://127.0.0.1:8000/api/setup/devices: <urlopen error refused>]"
)
SPEAKER_TIMED_OUT = "error                wanted=6  [GET http://192.0.2.11:8090/presets: timed out]"


def _error(request: str) -> str:
    return f"error                wanted=6  [GET {request}: <urlopen error refused>]"


def test_an_error_reaching_the_service_is_the_service_down_and_says_nothing_about_the_speaker() -> None:
    # The guard read its speaker list from the service first; when that failed it logged every
    # speaker as an error without reading any of them. The watchdog reads speakers directly.
    run = parse_runs(_run(T0, f"Speaker 1          {SERVICE_REFUSED}", f"Speaker 2          {SERVICE_REFUSED}"))[0]
    findings, observed = run_reading(run)
    assert [(f.kind, f.subject) for f in findings] == [(K.SERVICE_DOWN, SERVICE_SUBJECT)]
    assert not observed.covers(AlertKey(K.UNREACHABLE, "Speaker 1"))
    assert not observed.covers(AlertKey(K.UNREACHABLE, SITE_SUBJECT))


def test_a_run_that_read_every_speaker_speaks_for_the_site_wide_unreachable_key() -> None:
    _, observed = run_reading(parse_runs(_run(T0, _ok("Speaker 1"), _down("Speaker 2")))[0])
    assert observed.covers(AlertKey(K.UNREACHABLE, SITE_SUBJECT))


@pytest.mark.parametrize(
    "request_",
    ["http://[::1]:8000/api/setup/devices", "http://aftertouch.lan/api/setup/devices"],
    ids=["ipv6-literal", "no-port"],
)
def test_the_service_is_known_by_its_api_path_whatever_its_host(request_: str) -> None:
    run = parse_runs(_run(T0, f"Speaker 1          {_error(request_)}"))[0]
    assert [f.kind for f in run_reading(run)[0]] == [K.SERVICE_DOWN]


def test_a_service_request_about_one_speaker_failing_for_it_alone_says_nothing_about_anyone() -> None:
    # The service answers per-device paths; one of them failing is neither the service down (it
    # answered the others) nor the speaker unreachable (nobody asked the speaker).
    request = "http://127.0.0.1:8000/api/control/devices/192.0.2.11/stored-presets/"
    run = parse_runs(_run(T0, f"Speaker 1          {_error(request)}", _ok("Speaker 2"), _ok("Speaker 3")))[0]
    findings, observed = run_reading(run)
    assert findings == ()
    assert not observed.covers(AlertKey(K.UNREACHABLE, "Speaker 1"))
    assert observed.covers(AlertKey(K.UNREACHABLE, "Speaker 2"))


def test_a_per_speaker_service_request_failing_for_every_speaker_is_the_service() -> None:
    first = "http://127.0.0.1:8000/api/control/devices/192.0.2.11/stored-presets/"
    second = "http://127.0.0.1:8000/api/control/devices/192.0.2.12/stored-presets/"
    run = parse_runs(_run(T0, f"Speaker 1          {_error(first)}", f"Speaker 2          {_error(second)}"))[0]
    assert [f.kind for f in run_reading(run)[0]] == [K.SERVICE_DOWN]


def test_one_endpoint_failing_for_every_speaker_is_the_service_whatever_its_path() -> None:
    request = "http://192.0.2.5:8000/devices"
    run = parse_runs(_run(T0, f"Speaker 1          {_error(request)}", f"Speaker 2          {_error(request)}"))[0]
    assert [f.kind for f in run_reading(run)[0]] == [K.SERVICE_DOWN]


@pytest.mark.parametrize(
    "request_",
    ["http://192.0.2.11:8090/presets", "http://192.0.2.11:8080/info", "http://[fe80::1]:8090/presets"],
    ids=["speaker-port", "other-speaker-port", "ipv6-speaker"],
)
def test_an_error_reaching_one_speaker_is_that_speaker_unreachable(request_: str) -> None:
    run = parse_runs(_run(T0, f"Speaker 1          {_error(request_)}", _ok("Speaker 2")))[0]
    findings, observed = run_reading(run)
    assert [(f.kind, f.subject) for f in findings] == [(K.UNREACHABLE, "Speaker 1")]
    assert observed.covers(AlertKey(K.UNREACHABLE, "Speaker 1"))


def test_a_service_outage_alerts_as_the_service_and_not_as_every_speaker() -> None:
    lines = _journal(
        *(
            _run(T0 + 600 * i, f"Speaker 1          {SERVICE_REFUSED}", f"Speaker 2          {SERVICE_REFUSED}")
            for i in range(4)
        ),
        _run(T0 + 2400, _ok("Speaker 1"), _ok("Speaker 2")),
    )
    result = replay(_passes(parse_runs(lines)), policy=_policy(2))
    assert [(a.at, a.key.kind, a.key.subject) for a in result.alerts] == [(T0 + 1200, K.SERVICE_DOWN, SERVICE_SUBJECT)]
    assert [r.key.kind for r in result.recoveries] == [K.SERVICE_DOWN]


@pytest.mark.parametrize("order", [(True, False), (False, True)], ids=["down-first", "ok-first"])
def test_a_speaker_logged_twice_in_a_run_speaks_only_for_what_both_lines_can(order: tuple[bool, bool]) -> None:
    run = parse_runs(_run(T0, *(_down("Speaker 1") if down else _ok("Speaker 1") for down in order)))[0]
    _, observed = run_reading(run)
    assert observed.covers(AlertKey(K.UNREACHABLE, "Speaker 1"))
    assert not observed.covers(AlertKey(K.SHORT, "Speaker 1"))


def test_a_wedged_speaker_says_nothing_about_its_presets() -> None:
    _, observed = run_reading(parse_runs(_run(T0, "Speaker 1          wedged               wanted=6"))[0])
    assert observed.covers(AlertKey(K.WEDGED, "Speaker 1"))
    assert not observed.covers(AlertKey(K.SHORT, "Speaker 1"))


# --- resampling to the watchdog's interval -----------------------------------------------------


def _every_two_minutes(count: int) -> list[GuardRun]:
    return parse_runs(_journal(*(_run(T0 + 120 * i, _ok("Speaker 1")) for i in range(count))))


def _read(runs: list[GuardRun], *, every_s: int, phase_s: int) -> list[tuple[int, int]]:
    return [(p.at, p.run.at) for p in resample(runs, every_s=every_s, phase_s=phase_s).passes]


def test_each_wake_is_a_pass_at_its_own_time_reading_the_latest_run_before_it() -> None:
    runs = _every_two_minutes(16)
    assert _read(runs, every_s=600, phase_s=0) == [
        (T0, T0),
        (T0 + 600, T0 + 600),
        (T0 + 1200, T0 + 1200),
        (T0 + 1800, T0 + 1800),
    ]
    assert _read(runs, every_s=600, phase_s=300) == [
        (T0 + 300, T0 + 240),
        (T0 + 900, T0 + 840),
        (T0 + 1500, T0 + 1440),
        (T0 + 2100, T0 + 1800),
    ]


def test_the_last_run_is_read_by_the_wake_after_it() -> None:
    runs = _every_two_minutes(16)  # last run at +30 min
    assert _read(runs, every_s=600, phase_s=480)[-1] == (T0 + 2280, T0 + 1800)


def test_a_wake_that_finds_no_newer_run_makes_no_pass_and_is_counted() -> None:
    # A gap in the guard's journal says the guard did not run, not that the speakers were away.
    runs = parse_runs(_journal(_run(T0, _ok("Speaker 1")), _run(T0 + 3000, _ok("Speaker 1"))))
    resampled = resample(runs, every_s=600, phase_s=0)
    assert [(p.at, p.run.at) for p in resampled.passes] == [(T0, T0), (T0 + 3000, T0 + 3000)]
    assert (resampled.wakes, resampled.empty_wakes) == (6, 4)


def test_a_wake_before_the_first_run_is_not_an_empty_one() -> None:
    runs = parse_runs(_run(T0 + 300, _ok("Speaker 1")))
    resampled = resample(runs, every_s=600, phase_s=0)
    assert (resampled.wakes, resampled.empty_wakes) == (1, 0)


def test_a_run_with_no_speaker_lines_is_no_reading() -> None:
    # A guard run that crashed before reading anyone speaks for nothing, so it must not clear a
    # streak: the wake reads the latest run that has speaker lines.
    crashed = [
        _systemd(T0 + 600, f"Starting {UNIT} - Restore presets..."),
        _guard(T0 + 600, "Traceback (most recent call last):"),
        _systemd(T0 + 600, f"Finished {UNIT} - Restore presets."),
    ]
    runs = parse_runs(_journal(_run(T0, _down("Speaker 1")), crashed, _run(T0 + 1200, _down("Speaker 1"))))
    assert _read(runs, every_s=600, phase_s=0) == [(T0, T0), (T0 + 1200, T0 + 1200)]


def test_resampling_never_invents_passes_the_journal_does_not_have() -> None:
    runs = _every_two_minutes(4)
    assert [p.run for p in resample(runs, every_s=60, phase_s=0).passes] == runs


# --- replay ------------------------------------------------------------------------------------


def _policy(unreachable: int, *, hold_s: int = 0) -> AlertPolicy:
    thresholds = dict(DEFAULT_POLICY.thresholds)
    thresholds[K.UNREACHABLE] = unreachable
    return AlertPolicy(
        thresholds=thresholds, cooldown_s=6 * 3600, confirm_hold_s=hold_s, unreachable_scope=UnreachableScope.SPEAKER
    )


def _pattern(*down: bool, name: str = "Speaker 1", step_s: int = 600) -> list[GuardRun]:
    lines = _journal(*(_run(T0 + step_s * i, _down(name) if d else _ok(name)) for i, d in enumerate(down)))
    return parse_runs(lines)


def test_an_alert_is_sent_at_the_wake_not_at_the_run_the_wake_read() -> None:
    # Runs at +0, +10, +20 min; wakes at +5 and +15 min read the first two, and the second wake
    # is when the watchdog would send: its time starts the cooldown.
    runs = _pattern(True, True, True)
    result = replay(resample(runs, every_s=600, phase_s=300).passes, policy=_policy(2))
    assert [a.at for a in result.alerts] == [T0 + 900]


def test_an_outage_alerts_once_at_its_threshold_and_recovers_once() -> None:
    result = replay(_passes(_pattern(False, *([True] * 4), False)), policy=_policy(3))
    assert [(a.at, a.key.kind, a.key.subject, a.streak) for a in result.alerts] == [
        (T0 + 1800, K.UNREACHABLE, "Speaker 1", 3)
    ]
    assert [(r.at, r.key.subject) for r in result.recoveries] == [(T0 + 3000, "Speaker 1")]


def test_a_sleeping_speaker_that_misses_every_other_pass_never_alerts() -> None:
    result = replay(_passes(_pattern(*([True, False] * 20))), policy=_policy(3))
    assert result.alerts == ()


def test_each_speaker_keeps_its_own_streak() -> None:
    # Two speakers down on alternate passes: the old guard's one fleet-wide streak would count
    # every pass; per speaker neither reaches the threshold.
    lines = _journal(
        *(
            _run(
                T0 + 600 * i,
                *((_down("Speaker 1"), _ok("Speaker 2")) if i % 2 else (_ok("Speaker 1"), _down("Speaker 2"))),
            )
            for i in range(10)
        )
    )
    assert replay(_passes(parse_runs(lines)), policy=_policy(3)).alerts == ()


def test_a_held_alert_is_confirmed_by_a_run_inside_the_hold() -> None:
    # The watchdog rechecks after the hold; a denser journal has a run there to recheck with.
    runs = parse_runs(
        _journal(
            _run(T0, _down("Speaker 1")),
            _run(T0 + 300, _down("Speaker 1")),
            _run(T0 + 600, _down("Speaker 1")),
        )
    )
    result = replay(resample(runs, every_s=600, phase_s=0).passes, policy=_policy(1, hold_s=300), rechecks=runs)
    assert [a.at for a in result.alerts] == [T0 + 300]


def test_a_recheck_runs_when_the_hold_ends_and_reads_the_latest_run_before_it() -> None:
    # The watchdog rechecks at the end of the hold. A journal every two minutes has no run at
    # +5 min, so the recheck sees the run at +4 min, and the alert goes out at +5 min.
    runs = _pattern(*([True] * 6), step_s=120)
    result = replay(resample(runs, every_s=600, phase_s=0).passes, policy=_policy(1, hold_s=300), rechecks=runs)
    assert [(a.at, a.streak) for a in result.alerts] == [(T0 + 300, 2)]


def test_the_hold_starts_at_the_wake_not_at_the_run_the_wake_read() -> None:
    # Down at +0, +2 and +4 min, back from +6 min. A watchdog waking at +100 s reads the +0 run,
    # holds, and rechecks at +400 s: the +360 s run says the speaker is back, so nothing is sent.
    # Holding from the run's own start would recheck at +300 s, read the +240 s run and alert.
    runs = _pattern(True, True, True, *([False] * 7), step_s=120)
    result = replay(resample(runs, every_s=600, phase_s=100).passes, policy=_policy(1, hold_s=300), rechecks=runs)
    assert result.alerts == ()


def test_a_recheck_due_after_the_next_pass_is_left_to_that_pass() -> None:
    # A hold longer than the interval: time never runs backwards. The recheck the first pass
    # asks for (+15 min) comes after the second pass (+10 min), so it is not run; the second pass
    # asks for the same +15 min (the hold is not armed again), which finds no newer run, and the
    # third pass, past the hold, confirms.
    runs = _pattern(True, True, True, step_s=600)
    result = replay(_passes(runs), policy=_policy(1, hold_s=900), rechecks=runs)
    assert [(a.at, a.streak) for a in result.alerts] == [(T0 + 1200, 3)]


def test_a_speaker_back_inside_the_hold_is_never_reported() -> None:
    runs = parse_runs(
        _journal(_run(T0, _down("Speaker 1")), _run(T0 + 300, _ok("Speaker 1")), _run(T0 + 600, _ok("Speaker 1")))
    )
    passes = resample(runs, every_s=600, phase_s=0).passes
    assert replay(passes, policy=_policy(1, hold_s=300), rechecks=runs).alerts == ()


def test_without_a_run_inside_the_hold_the_next_pass_confirms() -> None:
    result = replay(_passes(_pattern(True, True, False)), policy=_policy(1, hold_s=300))
    assert [a.at for a in result.alerts] == [T0 + 600]


def test_a_recheck_never_reads_the_pass_it_follows_again() -> None:
    # No run inside the hold: the latest run before its end is the pass's own, which must not be
    # counted a second time.
    runs = _pattern(True, True, True)
    result = replay(_passes(runs), policy=_policy(2, hold_s=300), rechecks=runs)
    assert [(a.at, a.streak) for a in result.alerts] == [(T0 + 1200, 3)]


def test_a_crashed_run_is_never_a_recheck() -> None:
    # The speaker is back at +2 min; the guard then crashes at +4 min. The recheck at +5 min reads
    # the +2 min run and drops the hold; reading the crashed run would keep it, and the next pass
    # (down again) would send at +10 min instead of holding afresh and sending at +20 min.
    crashed = [
        _systemd(T0 + 240, f"Starting {UNIT} - Restore presets..."),
        _systemd(T0 + 240, f"Finished {UNIT} - Restore presets."),
    ]
    runs = parse_runs(
        _journal(
            _run(T0, _down("Speaker 1")),
            _run(T0 + 120, _ok("Speaker 1")),
            crashed,
            _run(T0 + 600, _down("Speaker 1")),
            _run(T0 + 1200, _down("Speaker 1")),
        )
    )
    result = replay(resample(runs, every_s=600, phase_s=0).passes, policy=_policy(1, hold_s=300), rechecks=runs)
    assert [(a.at, a.streak) for a in result.alerts] == [(T0 + 1200, 2)]


def test_the_counts_say_on_how_many_passes_each_subject_had_each_kind() -> None:
    result = replay(_passes(_pattern(True, False, True)), policy=_policy(18))
    assert result.passes == 3
    assert result.counts == {K.UNREACHABLE: 2}


def test_a_service_outage_counts_once_per_pass_not_once_per_speaker_line() -> None:
    run = _run(T0, f"Speaker 1          {SERVICE_REFUSED}", f"Speaker 2          {SERVICE_REFUSED}")
    assert replay(_passes(parse_runs(run)), policy=_policy(18)).counts == {K.SERVICE_DOWN: 1}


def test_a_speaker_logged_down_twice_in_a_pass_counts_once() -> None:
    run = _run(T0, _down("Speaker 1"), _down("Speaker 1"))
    assert replay(_passes(parse_runs(run)), policy=_policy(18)).counts == {K.UNREACHABLE: 1}


def test_crashed_runs_between_service_errors_do_not_clear_the_service_down_streak() -> None:
    def crashed(at: int) -> list[str]:
        return [
            _systemd(at, f"Starting {UNIT} - Restore presets..."),
            _guard(at, "Traceback (most recent call last):"),
            _systemd(at, f"Finished {UNIT} - Restore presets."),
        ]

    lines = _journal(
        *(
            crashed(T0 + 600 * i) if i % 2 else _run(T0 + 600 * i, f"Speaker 1          {SERVICE_REFUSED}")
            for i in range(7)
        )
    )
    runs = parse_runs(lines)
    result = replay(resample(runs, every_s=600, phase_s=0).passes, policy=_policy(18), rechecks=runs)
    assert [a.key.kind for a in result.alerts] == [K.SERVICE_DOWN]


# --- sweeping the wake phase and the threshold -------------------------------------------------


def test_the_sweep_reports_the_phase_that_sends_the_most() -> None:
    # Down from +2 min to +22 min in a journal every 2 min. A ten-minute pass waking at +2 min sees
    # it three times (+2, +12, +22) and alerts at threshold 3; every other phase sees it twice.
    down = [False] + [True] * 11 + [False] * 4
    report = sweep(_pattern(*down, step_s=120), policy=_policy(3), every_s=600, phase_step_s=120)
    assert [p.phase_s for p in report.phases] == [0, 120, 240, 360, 480]
    assert [len(p.replay.alerts) for p in report.phases] == [0, 1, 0, 0, 0]
    assert report.worst.phase_s == 120
    assert [a.at for a in report.worst.replay.alerts] == [T0 + 1320]


def test_the_worst_phase_is_the_one_where_the_swept_kind_alerts_most() -> None:
    # Phase 0 reads a service outage, phase +5 min a speaker outage: one alert each. The sweep is
    # about the unreachable threshold, so the phase that shows the speaker is the worst one.
    lines: list[str] = []
    for i in range(12):
        at = T0 + 300 * i
        if i % 2 == 0:
            lines += _run(at, f"Speaker 1          {SERVICE_REFUSED}" if i < 6 else _ok("Speaker 1"))
        else:
            lines += _run(at, _down("Speaker 1") if i > 6 else _ok("Speaker 1"))
    report = sweep(parse_runs(lines), policy=_policy(2), every_s=600, phase_step_s=300)
    assert [dict(p.alerts_by_kind) for p in report.phases] == [{K.SERVICE_DOWN: 1}, {K.UNREACHABLE: 1}]
    assert report.worst.phase_s == 300


# --- the command -------------------------------------------------------------------------------


def _write(tmp_path: Path, starts: list[int], line: str | None = None) -> Path:
    journal = tmp_path / "guard.journal"
    journal.write_text("\n".join(_journal(*(_run(at, line or _ok("Speaker 1")) for at in starts))) + "\n")
    return journal


@pytest.mark.parametrize(
    ("gaps_s", "empty"),
    [
        ((3600,) * 4, 20),
        ((600,) * 4, 0),
        ((640, 580, 660, 600), 1),
        ((600, 3600, 3600, 600), 10),
    ],
    ids=["hourly", "every-pass", "timer-jitter", "slow-during-a-fault"],
)
def test_the_command_warns_about_wakes_that_found_no_newer_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], gaps_s: tuple[int, ...], empty: int
) -> None:
    # Resampling never invents passes, so where a wake found nothing new a streak counts runs, not
    # passes; a guard can slow down exactly while speakers time out, so these sit on the faults.
    starts = [T0 + sum(gaps_s[:i]) for i in range(len(gaps_s) + 1)]
    assert main(["--file", str(_write(tmp_path, starts)), "--json"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert max(report["empty_wakes_by_phase"]) == empty
    assert report["longest_gap_s"] == max(gaps_s)
    assert ("found no newer guard run" in captured.err) is (empty > 0)


def test_the_command_replays_a_saved_journal_for_each_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    journal = _write(tmp_path, [T0 + 600 * i for i in range(4)], _down("Speaker 1"))
    assert main(["--file", str(journal), "--unreachable", "2,5", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert [(row["unreachable"], row["alerts"]) for row in report["thresholds"]] == [(2, 1), (5, 0)]
    assert report["runs"] == 4
    assert report["speakers"] == {"Speaker 1": 4}


def test_the_command_prints_each_alert_it_would_have_sent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    journal = _write(tmp_path, [T0 + 600 * i for i in range(4)], _down("Speaker 1"))
    assert main(["--file", str(journal), "--unreachable", "2"]) == 0
    out = capsys.readouterr().out
    assert "unreachable   2: 1 alerts, 0 recoveries" in out
    # The default 5 min hold: held at the second pass, no run inside it, sent at the third.
    sent_at = datetime.fromtimestamp(T0 + 1200, tz=UTC).isoformat()
    assert f"{sent_at}  unreachable    Speaker 1  streak 3" in out
    assert "Speaker 1 (4 lines)" in out


def test_the_command_refuses_a_journal_with_no_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    journal = tmp_path / "empty.journal"
    journal.write_text("nothing here\n")
    assert main(["--file", str(journal)]) == 2
    error = capsys.readouterr().err
    assert "no guard runs" in error
    assert "-o short-iso" in error
    assert "-o json" in error, "the hint must name both formats the command reads"


@pytest.mark.parametrize("kind", ["missing", "directory", "no-runs"])
def test_the_command_reports_every_failure_as_json_on_stdout_with_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    path = {"missing": tmp_path / "absent.journal", "directory": tmp_path}.get(kind, tmp_path / "empty.journal")
    if kind == "no-runs":
        path.write_text("nothing here\n")
    assert main(["--file", str(path), "--json"]) == 2
    captured = capsys.readouterr()
    envelope = json.loads(captured.out)
    assert envelope["ok"] is False
    assert str(path) in envelope["error"]
    assert captured.err


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_the_command_refuses_an_unreadable_file_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    path = tmp_path / "absent.journal" if kind == "missing" else tmp_path
    assert main(["--file", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot read" in captured.err
    assert "Traceback" not in captured.err


def test_the_command_reports_what_the_journal_did_not_let_it_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = "soundtouch-presets.service"
    lines = [
        *_run(T0 + 600, _ok("Speaker 1")),
        *_run(T0, _ok("Speaker 1")),
        _systemd(T0 + 1200, f"Starting {UNIT} - Restore presets..."),
        *_run(T0 + 1201, _ok("Speaker 1"), unit=other),
        f"2026-08-21T25:61:00+00:00 host systemd[1]: Starting {UNIT} - Restore presets...",
    ]
    journal = tmp_path / "guard.journal"
    journal.write_text("\n".join(lines) + "\n")
    assert main(["--file", str(journal), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["reordered_runs"], report["overlapping_starts"], report["bad_stamps"]) == (1, 1, 1)
    assert report["runs_without_speakers"] == 1


def test_the_command_refuses_a_journal_where_no_run_logged_a_speaker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Zero passes would read as "nothing would have been sent", which says nothing.
    journal = tmp_path / "crashed.journal"
    lines = [_systemd(T0, f"Starting {UNIT} - Restore presets..."), _systemd(T0, f"Finished {UNIT} - Restore presets.")]
    journal.write_text("\n".join(lines) + "\n")
    assert main(["--file", str(journal)]) == 2
    assert "no guard run logged a speaker" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["--unreachable", "8,x"],
        ["--unreachable", "0"],
        ["--every", "ten"],
        ["--every", "0"],
        ["--phase-step", "-1"],
    ],
    ids=["threshold-not-a-number", "threshold-zero", "every-not-a-number", "every-zero", "phase-step-negative"],
)
def test_the_command_refuses_arguments_it_cannot_use(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    journal = _write(tmp_path, [T0])
    with pytest.raises(SystemExit) as exited:
        main(["--file", str(journal), *args])
    assert exited.value.code == 2
    assert args[0] in capsys.readouterr().err


def test_resampling_and_sweeping_refuse_a_step_that_is_not_positive() -> None:
    runs = _every_two_minutes(2)
    with pytest.raises(ValueError, match="interval"):
        resample(runs, every_s=0, phase_s=0)
    with pytest.raises(ValueError, match="phase step"):
        sweep(runs, policy=DEFAULT_POLICY, every_s=600, phase_step_s=0)


def test_a_journal_with_no_speaker_line_resamples_to_nothing() -> None:
    crashed = parse_runs([_systemd(T0, f"Starting {UNIT} - x"), _systemd(T0, f"Finished {UNIT} - x")])
    assert resample(crashed, every_s=600, phase_s=0) == (resample([], every_s=600, phase_s=0))
    assert resample(crashed, every_s=600, phase_s=0).passes == ()


def test_the_command_warns_about_guard_lines_outside_any_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = [*_run(T0, _ok("Speaker 1")), _guard(T0 + 1, _down("Speaker 2"))]
    journal = tmp_path / "guard.journal"
    journal.write_text("\n".join(lines) + "\n")
    assert main(["--file", str(journal), "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["orphan_lines"] == 1
    assert "outside any run" in captured.err


def test_an_argument_the_command_cannot_use_still_prints_one_json_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    journal = _write(tmp_path, [T0])
    with pytest.raises(SystemExit) as exited:
        main(["--file", str(journal), "--json", "--every", "0"])
    assert exited.value.code == 2
    captured = capsys.readouterr()
    failure = json.loads(captured.out)
    assert failure["ok"] is False
    assert "--every" in failure["error"]
    assert "--every" in captured.err


def test_the_command_takes_the_interval_and_phase_step_it_is_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    journal = _write(tmp_path, [T0 + 300 * i for i in range(4)])
    assert main(["--file", str(journal), "--json", "--every", "5", "--phase-step", "100"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["every_s"] == 300
    assert [row["phase_s"] for row in report["thresholds"][0]["alerts_by_phase"]] == [0, 100, 200]


def test_the_command_replays_the_shipped_interval_and_threshold_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shipped = WatchdogSettings()
    assert main(["--file", str(_write(tmp_path, [T0])), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["every_s"] == shipped.intervals.site_pass_s
    assert [row["unreachable"] for row in report["thresholds"]] == [shipped.thresholds.unreachable]
