"""The Wi-Fi link of the speakers as a status page asks for it."""

from __future__ import annotations

import threading
import tracemalloc
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from wifi_samples import ATTIC_5, HALL_2, HALL_5, SPEAKER, StoredSamples, check_failed, lost, off_wifi, reading, silent

from soundtouch_watchdog.application.wifi_view import (
    HistoryBusyError,
    NameBook,
    UnknownSpeakerError,
    WifiView,
    WifiViewConfig,
)
from soundtouch_watchdog.domain.errors import DatabaseMissingError, StoreFault, WifiStoreError
from soundtouch_watchdog.domain.wifi_history import HistoryRange
from soundtouch_watchdog.domain.wifi_report import HourState, Link, SignalLevel, SignalLimits

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

    from soundtouch_watchdog.application.ports import OpenSamples
    from soundtouch_watchdog.domain.wifi_report import Reading

NOW = 1_796_400_000 + 17
OTHER = "F0F000000002"


@dataclass
class _Clock:
    at: int = NOW

    def now(self) -> int:
        return self.at


@dataclass
class _Names:
    """A name service that knows ``known`` and answers once ``gate`` is open."""

    known: Mapping[str, str] = field(default_factory=dict[str, str])
    budget_s: float = 5.0
    asked: list[tuple[list[str], list[str]]] = field(default_factory=list[tuple[list[str], list[str]]])
    gate: threading.Event = field(default_factory=threading.Event)

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        self.asked.append((list(radios), list(near)))
        assert self.gate.wait(10)
        return {radio: self.known[radio] for radio in radios if radio in self.known}


def _view(
    samples: OpenSamples,
    *,
    names: _Names | None = None,
    by_hand: Mapping[str, str] | None = None,
    clock: _Clock | None = None,
) -> WifiView:
    config = WifiViewConfig(interval_s=60, limits=SignalLimits(), access_points=by_hand or {})
    return WifiView(config, open_samples=samples, names=names, clock=clock or _Clock())


def _stored(*readings: Reading) -> StoredSamples:
    return StoredSamples({SPEAKER: readings})


# --- now ----------------------------------------------------------------------------------------


def test_the_newest_sample_says_how_the_link_is_now() -> None:
    samples = _stored(reading(NOW - 90, signal_dbm=-50), reading(NOW - 30, signal_dbm=-72, link=ATTIC_5))
    (link,) = _view(samples).now().speakers
    assert (link.device_id, link.name, link.sampled_at) == (SPEAKER, "Speaker A", NOW - 30)
    assert (link.state, link.signal_dbm, link.level, link.link) == (HourState.OK, -72, SignalLevel.WEAK, ATTIC_5)


@pytest.mark.parametrize(("age_s", "now"), [(120, True), (121, False)])
def test_a_sample_speaks_for_now_until_two_intervals_have_passed(age_s: int, now: bool) -> None:
    (link,) = _view(_stored(reading(NOW - age_s))).now().speakers
    assert link.sampled_at == NOW - age_s
    assert link.name == "Speaker A"
    assert (link.state is HourState.OK, link.signal_dbm is not None, link.link is not None) == (now, now, now)
    assert link.state in (HourState.OK, HourState.NO_SAMPLES)


@pytest.mark.parametrize(("age_s", "found"), [(12 * 3600, True), (12 * 3600 + 1, False)])
def test_the_last_sample_is_looked_for_twelve_hours_back(age_s: int, found: bool) -> None:
    (link,) = _view(_stored(reading(NOW - age_s))).now().speakers
    assert (link.sampled_at is not None) is found
    assert link.state is HourState.NO_SAMPLES


def test_a_measured_speaker_without_any_sample_is_shown_without_a_reading() -> None:
    (link,) = _view(StoredSamples({SPEAKER: ()})).now().speakers
    assert (link.name, link.sampled_at, link.state) == ("", None, HourState.NO_SAMPLES)
    assert (link.signal_dbm, link.level, link.link) == (None, None, None)


def test_a_speaker_no_longer_measured_is_not_shown() -> None:
    samples = StoredSamples({SPEAKER: (reading(NOW),), OTHER: (reading(NOW),)}, in_set=(OTHER,))
    assert [each.device_id for each in _view(samples).now().speakers] == [OTHER]


def test_a_speaker_off_the_network_shows_no_signal_of_the_link_it_lost() -> None:
    for sample, state in ((lost(NOW), HourState.LOST), (off_wifi(NOW), HourState.OFF_WIFI)):
        (link,) = _view(_stored(sample)).now().speakers
        assert (link.state, link.signal_dbm, link.level, link.link) == (state, None, None, None)
    stale = reading(NOW, connected=False)
    (link,) = _view(_stored(stale)).now().speakers
    assert stale.signal_dbm is not None
    assert (link.state, link.signal_dbm, link.link) == (HourState.OFF_WIFI, None, None)


def test_a_check_that_failed_and_a_silent_speaker_say_so() -> None:
    (failed,) = _view(_stored(check_failed(NOW))).now().speakers
    assert (failed.state, failed.signal_dbm) == (HourState.CHECK_FAILED, None)
    (quiet,) = _view(_stored(silent(NOW))).now().speakers
    assert quiet.state is silent(NOW).state


def test_before_the_first_sample_nobody_is_shown() -> None:
    now = _view(StoredSamples(refuses=DatabaseMissingError(Path("/s/w.sqlite")))).now()
    assert (now.speakers, now.access_points) == ((), {})


def test_a_refused_read_is_the_callers_to_answer() -> None:
    busy = WifiStoreError("database is locked", fault=StoreFault.BUSY)
    view = _view(StoredSamples(refuses=busy))
    with pytest.raises(WifiStoreError):
        view.now()
    for _ in range(2):  # and the refusal does not keep the one place for a history
        with pytest.raises(WifiStoreError):
            view.history(SPEAKER, HistoryRange.DAY)


# --- the names of the access points -------------------------------------------------------------


def test_a_name_never_holds_up_an_answer_and_is_there_in_the_next() -> None:
    names = _Names({HALL_5.bssid: "hall"})
    view = _view(_stored(reading(NOW)), names=names)
    assert view.now().access_points == {}  # the name service has not answered yet
    assert view.now().access_points == {}  # and is not asked twice meanwhile
    names.gate.set()
    view.names.join(10)
    assert view.now().access_points == {HALL_5.bssid: "hall"}
    assert names.asked == [([HALL_5.bssid], ["192.0.2.21"])]


def test_a_name_given_by_hand_wins_and_is_not_asked_for() -> None:
    names = _Names({HALL_5.bssid: "from-dns"})
    names.gate.set()
    view = _view(_stored(reading(NOW)), names=names, by_hand={HALL_5.bssid: "stairs"})
    assert view.now().access_points == {HALL_5.bssid: "stairs"}
    assert names.asked == []


def test_a_lookup_that_could_not_start_is_tried_again_by_the_next_question(monkeypatch: pytest.MonkeyPatch) -> None:
    names = _Names({HALL_5.bssid: "hall"})
    names.gate.set()
    book = NameBook(names, by_hand={}, clock=_Clock())

    def no_thread_left(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", no_thread_left)
        assert book.known({HALL_5.bssid}, near=()) == {}
    book.known({HALL_5.bssid}, near=())
    book.join(10)
    assert book.known({HALL_5.bssid}, near=()) == {HALL_5.bssid: "hall"}


def test_only_one_lookup_runs_at_a_time() -> None:
    names = _Names()
    book = NameBook(names, by_hand={}, clock=_Clock())
    book.known({HALL_5.bssid}, near=())
    book.known({HALL_5.bssid, HALL_2.bssid}, near=())  # the first is still under way
    names.gate.set()
    book.join(10)
    assert [radios for radios, _ in names.asked] == [[HALL_5.bssid]]
    book.known({HALL_5.bssid, HALL_2.bssid}, near=())
    book.join(10)
    assert [radios for radios, _ in names.asked] == [[HALL_5.bssid], [HALL_2.bssid]]


@pytest.mark.parametrize(("later_s", "times"), [(3599, 1), (3600, 2), (-1, 2)])
def test_a_radio_without_a_name_is_asked_for_again_after_an_hour(later_s: int, times: int) -> None:
    clock, names = _Clock(), _Names()
    names.gate.set()
    book = NameBook(names, by_hand={}, clock=clock)
    book.known({HALL_5.bssid}, near=())
    book.join(10)
    clock.at += later_s
    book.known({HALL_5.bssid}, near=())
    book.join(10)
    assert len(names.asked) == times


def test_the_names_kept_are_bounded_and_the_oldest_go_first() -> None:
    every = [f"00:00:5e:00:{high:02x}:{low:02x}" for high in range(3) for low in range(256)]
    names = _Names(dict.fromkeys(every, "ap"))
    names.gate.set()
    clock = _Clock()
    book = NameBook(names, by_hand={}, clock=clock)
    for radio in every:
        book.known({radio}, near=())
        book.join(10)
    clock.at += 1
    assert len(book.known(every[-512:], near=())) == 512
    assert book.known({every[-513]}, near=()) == {}
    book.join(10)
    assert book.known(every[:-513], near=()) == {}
    book.join(10)


# --- the history --------------------------------------------------------------------------------


def test_a_history_covers_its_range_and_names_its_radios() -> None:
    moved = NOW - 3600
    readings = [reading(ts, link=HALL_2 if ts < moved else ATTIC_5) for ts in range(NOW - 90_000, NOW, 60)]
    names = {HALL_2.bssid: "hall", ATTIC_5.bssid: "attic", HALL_5.bssid: "not in it"}
    answer = _view(_stored(*readings), by_hand=names).history(SPEAKER, HistoryRange.DAY)
    assert answer.history.link == ATTIC_5
    assert [(change.before, change.after) for change in answer.history.changes] == [(HALL_2, ATTIC_5)]
    assert answer.access_points == {HALL_2.bssid: "hall", ATTIC_5.bssid: "attic"}
    assert answer.oldest_kept == NOW - 90_000
    assert answer.history.window.end == NOW


def test_the_sample_just_before_the_range_says_how_it_began() -> None:
    begins = NOW - 86_400
    answer = _view(_stored(reading(begins - 30, link=HALL_2))).history(SPEAKER, HistoryRange.DAY)
    assert answer.history.first_link == HALL_2
    assert sum(bucket.samples for bucket in answer.history.buckets) == 0


def test_an_hourly_sample_before_the_range_says_how_it_began_too() -> None:
    """Samples can stand an hour apart, so the last one before the range is looked for further back."""
    begins = NOW - 86_400
    answer = _view(_stored(reading(begins - 1800, link=HALL_2))).history(SPEAKER, HistoryRange.DAY)
    assert answer.history.first_link == HALL_2


def test_a_radio_left_in_the_oldest_change_still_told_is_named() -> None:
    between = Link("00:00:5e:00:53:1d", 2437)
    # 101 changes, one more than are told: only the oldest told one still mentions ``between``.
    links = [HALL_5, between, *([HALL_2, ATTIC_5] * 50)]
    readings = [reading(NOW - 7200 + 60 * n, link=link) for n, link in enumerate(links)]
    answer = _view(_stored(*readings), by_hand={between.bssid: "landing"}).history(SPEAKER, HistoryRange.DAY)
    assert answer.history.change_count == 101
    assert answer.access_points == {between.bssid: "landing"}


def test_the_oldest_kept_sample_may_be_far_before_the_range() -> None:
    old = NOW - 20 * 86_400
    answer = _view(_stored(reading(old), reading(NOW - 60))).history(SPEAKER, HistoryRange.DAY)
    assert answer.oldest_kept == old
    assert sum(bucket.samples for bucket in answer.history.buckets) == 1


def test_the_oldest_kept_sample_is_the_asked_speakers_own() -> None:
    samples = StoredSamples({SPEAKER: (reading(NOW - 7200),), OTHER: (reading(NOW - 20 * 86_400),)})
    assert _view(samples).history(SPEAKER, HistoryRange.DAY).oldest_kept == NOW - 7200


def test_a_measured_speaker_without_a_sample_has_an_empty_history_and_a_stranger_none() -> None:
    samples = StoredSamples({SPEAKER: (), OTHER: ()}, in_set=(SPEAKER,))
    answer = _view(samples).history(SPEAKER, HistoryRange.WEEK)
    assert (answer.oldest_kept, answer.history.link) == (None, None)
    with pytest.raises(UnknownSpeakerError):
        _view(samples).history(OTHER, HistoryRange.WEEK)
    missing = StoredSamples(refuses=DatabaseMissingError(Path("/s/w.sqlite")))
    with pytest.raises(UnknownSpeakerError):
        _view(missing).history(SPEAKER, HistoryRange.WEEK)


def test_a_speaker_no_longer_measured_keeps_its_history() -> None:
    samples = StoredSamples({SPEAKER: (reading(NOW - 60),)}, in_set=())
    assert _view(samples).history(SPEAKER, HistoryRange.DAY).oldest_kept == NOW - 60


def test_a_second_history_is_refused_while_one_is_read_and_the_present_is_not() -> None:
    inside, leave = threading.Event(), threading.Event()
    samples = _stored(reading(NOW))
    view = _view(samples)

    def held() -> None:
        if threading.current_thread() is reader:
            inside.set()
            assert leave.wait(10)

    samples.on_open = held
    reader = threading.Thread(target=view.history, args=(SPEAKER, HistoryRange.DAY))
    reader.start()
    try:
        assert inside.wait(10)
        with pytest.raises(HistoryBusyError):
            view.history(SPEAKER, HistoryRange.DAY)
        assert view.now().speakers
    finally:
        leave.set()
        reader.join(10)
    assert view.history(SPEAKER, HistoryRange.DAY).oldest_kept == NOW


@dataclass
class _Endless(StoredSamples):
    """Samples made as they are read, one each ``every_s`` seconds."""

    every_s: int = 60

    def readings(self, device_id: str, *, since: int, until: int) -> Iterator[Reading]:
        return (reading(ts) for ts in range(max(since, NOW - 31 * 86_400), until, self.every_s))


def test_a_history_holds_no_more_for_more_samples() -> None:
    def peak(every_s: int) -> int:
        view = _view(_Endless({SPEAKER: ()}, every_s=every_s))
        view.history(SPEAKER, HistoryRange.WEEK)
        tracemalloc.start()
        try:
            view.history(SPEAKER, HistoryRange.WEEK)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    few, many = peak(600), peak(60)
    assert many < 1.3 * few + 50_000, (few, many)
