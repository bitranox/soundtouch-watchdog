"""The Wi-Fi sampler: rounds on the wall-clock grid, probes on a bounded pool, its warnings capped, retention hourly.

The sampler runs on its ports only: :class:`MemoryWifiStore` is its database (rounds, prunes, the
Wi-Fi set), :class:`ScriptedProber` its prober, and a :class:`ClockedStop` (or a
:class:`JumpingStop`, which also steps the wall clock) its stop signal, whose every wait moves the
:class:`FakeClock` instead of sleeping. So :meth:`Sampler.run` runs a day of rounds in the test's
own thread, in no time and in a fixed order. Real threads appear only where the behaviour IS
threads: the stop that arrives while a probe runs.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import nullcontext
from datetime import UTC, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.memory.serve import ClockedStop
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.memory.wifi import (
    JumpingStop,
    MemoryWifiStore,
    ProbeScript,
    ScriptedProber,
    StoreOpener,
)
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.domain.errors import DatabaseNewerError, SqliteTooOldError, StoreFault
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import (
    STATION_MARKER,
    Interface,
    NetworkState,
    SshOutcome,
    WifiSetEntry,
    WifiSpeaker,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import tzinfo

    from soundtouch_watchdog.application.serve import StopSignal

SAMPLER_LOGGER = "soundtouch_watchdog.application.sampler"
#: 12:00:00 UTC, a whole hour.
NOON = 1_765_022_400
MINUTE = 60
HOUR = 3600
DAY = 86_400
RETENTION_S = 14 * DAY


def _speaker(number: int) -> WifiSpeaker:
    return WifiSpeaker(
        device_id=f"F0F00000000{number}",
        name=f"Speaker {number}",
        address=SpeakerAddress(f"192.0.2.{10 + number}"),
        interface=Interface("wlan0"),
    )


S1, S2, S3 = _speaker(1), _speaker(2), _speaker(3)


def _sampler(
    store: MemoryWifiStore,
    prober: ScriptedProber,
    clock: FakeClock,
    *,
    interval_s: int = MINUTE,
    exclude: frozenset[str] = frozenset(),
    max_parallel: int = 8,
    tz: tzinfo | None = UTC,
) -> Sampler:
    config = SamplerConfig(
        interval_s=interval_s, exclude=exclude, max_parallel=max_parallel, retention_s=RETENTION_S, tz=tz
    )
    return Sampler(
        config,
        SamplerPorts(open_store=lambda: nullcontext(store), prober=prober, clock=clock, monotonic=clock.monotonic),
    )


def _round_times(store: MemoryWifiStore) -> list[int]:
    return [samples[0].ts for samples in store.rounds]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == SAMPLER_LOGGER]


def _ran(sampler: Sampler, stop: StopSignal) -> BaseException | None:
    """Run the sampler to its stop; what ended it early, if anything did."""
    try:
        sampler.run(stop)
    except RuntimeError as raised:
        # Caught to be asserted on: a round's exception must never end the thread.
        return raised
    return None


def test_the_scripted_prober_follows_a_script_changed_after_it_was_built() -> None:
    clock = FakeClock(NOON)
    prober = ScriptedProber(clock)
    assert prober.probe(S1, ts=NOON).ssh_outcome is SshOutcome.OK
    prober.scripts = {S1.device_id: ProbeScript(outcome=SshOutcome.LOST)}
    prober.durations_s = [0.0, 7.0]
    prober.steps_s = [0, MINUTE]
    prober.raise_on = {2: RuntimeError("the probe broke")}
    assert prober.probe(S1, ts=NOON).ssh_outcome is SshOutcome.LOST
    assert clock.now() == NOON + 7 + MINUTE
    with pytest.raises(RuntimeError, match="the probe broke"):
        prober.probe(S1, ts=NOON)


@pytest.mark.parametrize(
    ("interval_s", "waits", "rounds"),
    [
        (MINUTE, [40.0, 60.0, 60.0], [NOON + MINUTE, NOON + 2 * MINUTE]),
        (300, [280.0, 300.0, 300.0], [NOON + 300, NOON + 600]),
    ],
)
def test_rounds_run_on_the_grid_strictly_after_the_wall_clock(
    interval_s: int, waits: list[float], rounds: list[int]
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2])
    stop = ClockedStop(clock, waits=2)
    _sampler(store, ScriptedProber(), clock, interval_s=interval_s).run(stop)
    assert stop.waited == waits
    assert _round_times(store) == rounds
    # Every sample of a round carries the round's grid minute, not the moment it was probed.
    assert [[sample.ts for sample in samples] for samples in store.rounds] == [[ts, ts] for ts in rounds]


@pytest.mark.parametrize(
    ("step_s", "rounds"),
    [
        # Back to 12:00:30: the sampler waits again for 12:01:00, the minute it was waiting for.
        (-30, [NOON + MINUTE, NOON + 2 * MINUTE]),
        # Back to 11:59:30: it waits for the grid minute that clock reads next, 12:00:00, not for
        # the old one; a step back of an hour would otherwise blind it for that hour.
        (-90, [NOON, NOON + MINUTE]),
    ],
)
def test_a_clock_stepped_back_during_the_wait_runs_no_round_before_the_grid_minute(
    step_s: int, rounds: list[int]
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The first wait reaches 12:01:00, then the clock steps back: the sampler waits again.
    stop = JumpingStop(clock, waits=3, jumps={0: step_s})
    _sampler(store, ScriptedProber(), clock).run(stop)
    # Both times 30 s to the next grid minute; the last wait is the one the stop ends.
    assert stop.waited == [40.0, 30.0, 60.0, 60.0]
    assert _round_times(store) == rounds


def test_a_forward_jump_runs_the_minute_now_current_and_no_catch_up_rounds() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The first wait reaches 12:01:00, then the clock jumps five minutes ahead to 12:06:00.
    stop = JumpingStop(clock, waits=2, jumps={0: 5 * MINUTE})
    _sampler(store, ScriptedProber(), clock).run(stop)
    assert _round_times(store) == [NOON + 6 * MINUTE, NOON + 7 * MINUTE]


def test_excluded_speakers_by_name_or_device_id_are_not_probed() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2, S3])
    prober = ScriptedProber()
    sampler = _sampler(store, prober, clock, exclude=frozenset({S2.name, S3.device_id}))
    sampler.run(ClockedStop(clock, waits=1))
    assert prober.started == [S1.device_id]
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id]]


def test_an_excluded_device_id_is_not_probed_in_any_case() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2])
    prober = ScriptedProber()
    sampler = _sampler(store, prober, clock, exclude=frozenset({S2.device_id.lower()}))
    sampler.run(ClockedStop(clock, waits=1))
    assert prober.started == [S1.device_id]


def test_a_refused_set_read_skips_its_round_with_one_warning(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    store.fail("wifi_speakers", StoreFault.BUSY, times=3)
    prober = ScriptedProber()
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock).run(ClockedStop(clock, waits=4))
    assert _round_times(store) == [NOON + 4 * MINUTE]
    assert prober.started == [S1.device_id]
    busy = [message for message in _warnings(caplog) if "busy" in message]
    assert len(busy) == 1
    assert "reading the Wi-Fi set" in busy[0]


def test_rows_of_the_set_that_do_not_parse_are_warned_about_once(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1], skipped=2)
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=3))
    assert len(store.rounds) == 3
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "2 rows" in warnings[0]


def test_an_overrun_episode_warns_once_at_its_start_and_once_naming_the_minutes_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # Five rounds take 70 s each, so each runs into the next minute; the sixth fits.
    prober = ScriptedProber(clock, durations_s=[70.0] * 5 + [0.0])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock, max_parallel=1).run(ClockedStop(clock, waits=6))
    # Each overrun skips the minute it ran into: a gap, never a catch-up row.
    assert _round_times(store) == [NOON + minute * MINUTE for minute in (1, 3, 5, 7, 9, 11)]
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert "ran past its minute" in warnings[0]
    assert "5 sampling times were skipped" in warnings[1]


def test_a_forward_clock_step_during_a_round_is_no_overrun_and_leaves_its_gap_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The second round's probe takes no time, but the wall clock steps ten minutes forward under it
    # (an NTP step, a resumed host): no round ran past its minute.
    prober = ScriptedProber(clock, steps_s=[0, 10 * MINUTE])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock).run(ClockedStop(clock, waits=3))
    # The minutes the step jumped over are gaps, as a step during the wait leaves them (design 12).
    assert _round_times(store) == [NOON + MINUTE, NOON + 2 * MINUTE, NOON + 13 * MINUTE]
    assert _warnings(caplog) == []


def test_a_round_that_overran_while_the_clock_also_stepped_counts_only_the_minutes_it_ran_into(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The first round takes 70 s (it runs into 12:02) and the wall clock steps ten minutes under it.
    prober = ScriptedProber(clock, durations_s=[70.0], steps_s=[10 * MINUTE])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock).run(ClockedStop(clock, waits=2))
    assert _round_times(store) == [NOON + MINUTE, NOON + 13 * MINUTE]
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert "ran past its minute" in warnings[0]
    assert "; 1 sampling times were skipped" in warnings[1]


def test_a_run_of_colliding_rounds_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    # 12:01 to 12:03 and 12:05 are stored already (a clock stepped back): those rounds collide.
    stored = [(S1.device_id, NOON + minute * MINUTE) for minute in (1, 2, 3, 5)]
    store = MemoryWifiStore([S1], stored=stored)
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=5))
    assert len(store.rounds) == 5
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert all("stored already" in message for message in warnings)


def test_store_faults_warn_at_most_once_an_hour_each_fault_counted_apart(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON - 10 * MINUTE + 20)
    store = MemoryWifiStore([S1])
    for fault in [StoreFault.FULL, StoreFault.DAMAGED] * 3:
        store.fail("write_round", fault)
    prober = ScriptedProber()
    # Every 15 minutes from 12:00 to 13:15: the faults alternate across two wall-clock hours.
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock, interval_s=15 * MINUTE).run(ClockedStop(clock, waits=6))
    # Every round was dropped, and sampling went on: six rounds probed.
    assert (store.rounds, len(prober.started)) == ([], 6)
    warnings = _warnings(caplog)
    full = [message for message in warnings if "the disk is full" in message]
    damaged = [message for message in warnings if "the database is damaged" in message]
    assert (len(full), len(damaged), len(warnings)) == (2, 2, 4)
    assert "until serve restarts" in damaged[0]


def test_a_changed_host_key_warns_once_per_speaker_and_local_day_naming_the_fix(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fixes = {
        speaker.device_id: (
            "the speaker's ssh host key changed; if it was reset, run: "
            f"ssh-keygen -R {speaker.address.text} -f /var/lib/soundtouch-watchdog/known_hosts"
        )
        for speaker in (S1, S2)
    }
    scripts = {device_id: ProbeScript(outcome=SshOutcome.HOSTKEY, error=fix) for device_id, fix in fixes.items()}
    # UTC+5, no daylight saving: rounds at 17:00 to 20:00 UTC are 22:00 and 23:00 on one local day
    # and 00:00 and 01:00 on the next, all on one UTC day.
    zone = timezone(timedelta(hours=5))
    clock = FakeClock(NOON + 4 * HOUR + 30 * MINUTE + 20)
    store = MemoryWifiStore([S1, S2])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        sampler = _sampler(store, ScriptedProber(scripts=scripts), clock, interval_s=HOUR, tz=zone)
        sampler.run(ClockedStop(clock, waits=4))
    assert _round_times(store) == [NOON + hours * HOUR for hours in (5, 6, 7, 8)]
    warnings = _warnings(caplog)
    assert len(warnings) == 4
    for speaker in (S1, S2):
        named = [message for message in warnings if fixes[speaker.device_id] in message]
        assert len(named) == 2
        assert all(speaker.name in message and speaker.address.text in message for message in named)


def test_a_refused_ssh_warns_once_per_speaker_and_local_day_naming_the_speaker_and_the_remedy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    said = {
        S1.device_id: f"ssh: connect to host {S1.address.text} port 22: Connection refused",
        S2.device_id: f"root@{S2.address.text}: Permission denied (publickey).",
    }
    scripts = {device_id: ProbeScript(outcome=SshOutcome.REFUSED, error=line) for device_id, line in said.items()}
    # UTC+5 as above: four hourly rounds over two local days.
    zone = timezone(timedelta(hours=5))
    clock = FakeClock(NOON + 4 * HOUR + 30 * MINUTE + 20)
    store = MemoryWifiStore([S1, S2])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        sampler = _sampler(store, ScriptedProber(scripts=scripts), clock, interval_s=HOUR, tz=zone)
        sampler.run(ClockedStop(clock, waits=4))
    assert _round_times(store) == [NOON + hours * HOUR for hours in (5, 6, 7, 8)]
    warnings = _warnings(caplog)
    assert len(warnings) == 4
    for speaker in (S1, S2):
        named = [message for message in warnings if said[speaker.device_id] in message]
        assert len(named) == 2
        assert all(f"{speaker.name} at {speaker.address.text}" in message for message in named)
        assert all("ssh refused: enable ssh on it or add it to [watchdog.wifi] exclude" in message for message in named)


def test_a_round_that_raises_is_logged_and_the_next_round_runs(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    prober = ScriptedProber(raise_on={0: RuntimeError("the probe broke")})
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        ended_by = _ran(_sampler(store, prober, clock), ClockedStop(clock, waits=2))
    assert ended_by is None
    assert _round_times(store) == [NOON + 2 * MINUTE]
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0]
    assert "the probe broke" in warnings[0]


def test_a_round_s_error_line_cuts_every_url_to_its_host(caplog: pytest.LogCaptureFixture) -> None:
    # The same treatment as the thread's and the run's error lines: an exception's text can quote a
    # URL carrying credentials, a token in its path or a key in its query.
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    error = RuntimeError("could not reach https://user:SECRET-PW@hc.example:8443/ping/SECRET-TOKEN?k=SECRET-KEY")
    prober = ScriptedProber(raise_on={0: error})
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _ran(_sampler(store, prober, clock), ClockedStop(clock, waits=2))
    [line] = _warnings(caplog)
    assert "RuntimeError: could not reach https://hc.example:8443/..." in line
    assert "SECRET" not in line


@pytest.mark.os_linux
def test_a_stop_during_a_probe_lets_it_finish_and_starts_no_queued_probe() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2, S3])
    gate = threading.Event()
    prober = ScriptedProber(gate=gate)
    stop = ClockedStop(clock, waits=5)
    sampler = _sampler(store, prober, clock, max_parallel=1)
    sampler.start(stop)
    try:
        assert prober.entered.wait(5.0)
        assert "wifi-sampler" in {thread.name for thread in threading.enumerate()}
        with pytest.raises(RuntimeError, match="already runs"):
            sampler.start(stop)
        stop.set()
        released = time.monotonic()
        gate.set()
        sampler.join(5.0)
        elapsed = time.monotonic() - released
    finally:
        gate.set()
        stop.set()
        sampler.join(5.0)
    assert not sampler.alive
    # The running probe ended, neither queued probe started, and the one sample was written.
    assert (prober.started, prober.ended) == ([S1.device_id], [S1.device_id])
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id]]
    assert elapsed < 1.0


def _until(done: Callable[[], bool], *, within_s: float) -> float | None:
    """Seconds until ``done`` holds, polled every 10 ms; ``None`` when it did not within ``within_s``."""
    started = time.monotonic()
    while time.monotonic() - started < within_s:
        if done():
            return time.monotonic() - started
        time.sleep(0.01)
    return None


@pytest.mark.os_linux
def test_two_stalled_probes_among_more_than_the_cap_do_not_hold_the_others_back() -> None:
    # Six speakers, three probes at a time, the first two stalled: the other four are each probed as
    # a worker frees, long before the stalled two end, and the round keeps the set's order (D-31).
    clock = FakeClock(NOON + 20)
    speakers = [_speaker(number) for number in range(1, 7)]
    store = MemoryWifiStore(speakers)
    stalled = threading.Event()
    held = ProbeScript(hold=stalled)
    prober = ScriptedProber(scripts={speakers[0].device_id: held, speakers[1].device_id: held})
    stop = ClockedStop(clock, waits=1)
    sampler = _sampler(store, prober, clock, max_parallel=3)
    rest = {speaker.device_id for speaker in speakers[2:]}
    sampler.start(stop)
    try:
        elapsed = _until(lambda: rest <= set(prober.ended), within_s=5.0)
        stalled_still = not stalled.is_set() and len(prober.ended) == len(rest)
    finally:
        stalled.set()
        sampler.join(10.0)
        stop.set()
        sampler.join(5.0)
    assert elapsed is not None
    assert elapsed < 1.0
    assert stalled_still
    assert [sample.device_id for sample in store.rounds[0]] == [speaker.device_id for speaker in speakers]


@pytest.mark.os_linux
def test_a_stop_while_probes_stall_waits_only_for_the_running_ones_and_starts_none_queued() -> None:
    # Five speakers, two probes at a time, every probe stalled: the stop lets the two running ones
    # end, the three queued never start, and the stop costs no more than the running probes' end.
    clock = FakeClock(NOON + 20)
    speakers = [_speaker(number) for number in range(1, 6)]
    store = MemoryWifiStore(speakers)
    gate = threading.Event()
    prober = ScriptedProber(gate=gate)
    stop = ClockedStop(clock, waits=5)
    sampler = _sampler(store, prober, clock, max_parallel=2)
    sampler.start(stop)
    try:
        assert _until(lambda: len(prober.started) == 2, within_s=5.0) is not None
        stop.set()
        released = time.monotonic()
        gate.set()
        sampler.join(5.0)
        elapsed = time.monotonic() - released
    finally:
        gate.set()
        stop.set()
        sampler.join(5.0)
    assert not sampler.alive
    assert sorted(prober.started) == sorted(prober.ended) == [speakers[0].device_id, speakers[1].device_id]
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [
        [speakers[0].device_id, speakers[1].device_id]
    ]
    assert elapsed < 1.0


def test_retention_prunes_every_stored_speaker_once_an_hour_then_vacuums() -> None:
    clock = FakeClock(NOON + HOUR - 2 * MINUTE + 20)
    # Another speaker with a recent minute: retention prunes every stored id, not only the set's.
    other = "F0F000000009"
    store = MemoryWifiStore([S1], stored=[(other, NOON)])
    _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=3))
    first, second = NOON + HOUR - MINUTE, NOON + HOUR
    assert _round_times(store) == [first, second, NOON + HOUR + MINUTE]
    assert store.prunes == [
        (S1.device_id, first - RETENTION_S),
        (other, first - RETENTION_S),
        (S1.device_id, second - RETENTION_S),
        (other, second - RETENTION_S),
    ]
    assert store.vacuums == 2


# --- the store, opened on the sampler's own thread (31 Task 13) -------------------------------------


def _opened_sampler(opener: StoreOpener, clock: FakeClock, prober: ScriptedProber | None = None) -> Sampler:
    config = SamplerConfig(interval_s=MINUTE, exclude=frozenset(), max_parallel=8, retention_s=RETENTION_S, tz=UTC)
    return Sampler(
        config,
        SamplerPorts(open_store=opener, prober=prober or ScriptedProber(), clock=clock, monotonic=clock.monotonic),
    )


@pytest.mark.os_linux
def test_the_store_is_opened_on_the_samplers_own_thread_and_closed_when_its_run_ends() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    opener = StoreOpener(store)
    sampler = _opened_sampler(opener, clock)
    sampler.start(ClockedStop(clock, waits=2))
    sampler.join(5.0)
    assert not sampler.alive
    # An sqlite3 connection may only be used by the thread that opened it.
    assert (opener.opened, opener.closed) == (["wifi-sampler"], ["wifi-sampler"])
    assert _round_times(store) == [NOON + MINUTE, NOON + 2 * MINUTE]
    assert (sampler.refused, sampler.ended_by) == (None, None)


@pytest.mark.parametrize(
    ("refusal", "names"),
    [
        (
            DatabaseNewerError(Path("/srv/state/watchdog.sqlite"), stored=2, known=1),
            ("/srv/state/watchdog.sqlite", "schema version 2, newer than 1"),
        ),
        (SqliteTooOldError((3, 29, 9), floor=(3, 30, 0)), ("SQLite 3.29.9", "3.30.0")),
    ],
    ids=["newer-schema", "sqlite-too-old"],
)
def test_a_store_the_sampler_may_not_use_ends_its_run_on_purpose_with_one_error(
    caplog: pytest.LogCaptureFixture, refusal: Exception, names: tuple[str, str]
) -> None:
    clock = FakeClock(NOON + 20)
    opener = StoreOpener(MemoryWifiStore([S1]), fails_with=refusal)
    sampler = _opened_sampler(opener, clock)
    with caplog.at_level(logging.INFO, logger=SAMPLER_LOGGER):
        sampler.run(ClockedStop(clock, waits=5))
    [line] = _warnings(caplog)
    assert line.startswith("Wi-Fi sampling is off until serve restarts: ")
    assert all(name in line for name in names)
    assert sampler.refused is not None
    assert all(name in sampler.refused for name in names)
    assert opener.opened == [threading.current_thread().name]


@pytest.mark.os_linux
def test_an_exception_that_ends_the_thread_is_kept_for_the_loops_error_line() -> None:
    clock = FakeClock(NOON + 20)
    sampler = _opened_sampler(StoreOpener(MemoryWifiStore([S1]), fails_with=RuntimeError("the open broke")), clock)
    sampler.start(ClockedStop(clock, waits=2))
    sampler.join(5.0)
    assert not sampler.alive
    assert (sampler.ended_by, sampler.refused) == ("RuntimeError: the open broke", None)


@pytest.mark.os_linux
def test_a_stopped_round_writes_what_it_gathered_and_leaves_retention_to_the_next_run() -> None:
    # 12:00:20: the round of 12:01 is the hour's first, which would prune and vacuum.
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2], stored=[("F0F000000009", NOON)])
    gate = threading.Event()
    prober = ScriptedProber(gate=gate)
    stop = ClockedStop(clock, waits=5)
    sampler = _opened_sampler(StoreOpener(store), clock, prober)
    sampler.start(stop)
    try:
        # Both probes running: a probe a worker has not yet started when the stop comes never runs.
        assert _until(lambda: len(prober.started) == 2, within_s=5.0) is not None
        stop.set()
    finally:
        gate.set()
        stop.set()
        sampler.join(5.0)
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id, S2.device_id]]
    assert (store.prunes, store.vacuums) == ([], 0)


# --- a reading the real database cannot hold ------------------------------------------------------


def _station_output(*, tx_packets: str) -> str:
    link = "Connected to f0:f0:00:00:00:5f (on wlan0)\n\tSSID: Example-SSID\n\tfreq: 5300\n"
    station = f"Station f0:f0:00:00:00:5f (on wlan0)\n\ttx packets:\t{tx_packets}\n\trx packets:\t2000\n"
    return f"{link}{STATION_MARKER}\n{station}"


def _set_entry(speaker: WifiSpeaker) -> WifiSetEntry:
    return WifiSetEntry(
        device_id=speaker.device_id,
        name=speaker.name,
        address=speaker.address,
        state=NetworkState.WIFI,
        interface=speaker.interface,
    )


@pytest.mark.os_linux
def test_a_reading_the_database_cannot_hold_is_stored_absent_and_warned_once_a_day_per_speaker_and_field(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "watchdog.sqlite"
    with WatchdogDb.open(path) as db:
        db.record_wifi_set([_set_entry(S1), _set_entry(S2)], read_at=NOON)
    # Speaker 2 prints a counter past SQLite's signed 64-bit INTEGER (a buggy or hostile speaker).
    scripts = {
        S1.device_id: ProbeScript(stdout=_station_output(tx_packets="1000")),
        S2.device_id: ProbeScript(stdout=_station_output(tx_packets="99999999999999999999")),
    }
    # Hourly rounds at 23:00, 00:00 and 01:00 UTC: two local days.
    clock = FakeClock(NOON + 10 * HOUR + 30 * MINUTE + 20)
    config = SamplerConfig(interval_s=HOUR, exclude=frozenset(), max_parallel=8, retention_s=RETENTION_S, tz=UTC)
    ports = SamplerPorts(
        open_store=lambda: WatchdogDb.open(path),
        prober=ScriptedProber(scripts=scripts),
        clock=clock,
        monotonic=clock.monotonic,
    )
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        Sampler(config, ports).run(ClockedStop(clock, waits=3))
    with sqlite3.connect(path) as connection:
        rows = connection.execute("SELECT device_id, ts, tx_packets, rx_packets FROM sample ORDER BY ts, device_id")
        stored = rows.fetchall()
    connection.close()
    minutes = [NOON + hours * HOUR for hours in (11, 12, 13)]
    # Only the one field is absent: the speaker's other readings and the other speaker's row stay.
    assert stored == [row for ts in minutes for row in ((S1.device_id, ts, 1000, 2000), (S2.device_id, ts, None, 2000))]
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert all(S2.name in message and S2.address.text in message and "tx_packets" in message for message in warnings)
