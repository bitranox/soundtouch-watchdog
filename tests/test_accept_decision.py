"""What ``accept`` decides from one reading, and how the command words it, without any I/O.

The end-to-end cases (a real site, the real state file, the lock) are in ``test_accept.py`` and
``test_cli_accept.py``; these pin the edges a captured site does not produce: a speaker read
twice, a reading without its own id, a wedged speaker, and every kind of change the owner sees.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.cli.render_accept import changes, render_accept_text
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.application.accept import AcceptOutcome
from soundtouch_watchdog.domain.accept import AcceptedSpeaker, accept_site
from soundtouch_watchdog.domain.baseline import Incomplete, incomplete
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.readings import (
    RADIO_SOURCE,
    DeviceRef,
    Preset,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
)
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState

TOLERANCE_S = WatchdogSettings().clock_tolerance_s
ENDING = WatchdogSettings().alerts.account_ending_chars

K = FindingKind
UP = ServiceReading(ServiceStatus.UP, version="v0.137.1")
ONE = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
STALE = DeviceRef("192.0.2.99", "F0F000000001", "Speaker 1")
ACCOUNT = "1000001"
NOW = 1_790_519_117


def _preset(slot: int, stream: str = "") -> Preset:
    return Preset(slot, f"Radio {slot}", RADIO_SOURCE, "", stream or f"http://radio.example/{slot}")


def _complete(device: DeviceRef = ONE, *, slots: tuple[int, ...] = (1, 2), name: str = "Speaker 1") -> SpeakerReading:
    return SpeakerReading(
        device=device,
        reachable=True,
        info=SpeakerInfo(device.device_id, name, ACCOUNT, "http://192.0.2.10:8000"),
        presets=tuple(_preset(s) for s in slots),
        radio_ready=True,
        stored_rows=(),
    )


def _key(kind: FindingKind, *, may_fix: bool) -> KeyState:
    return KeyState(
        streak=1, first_seen_at=NOW, last_seen_at=NOW, subject_name="Speaker 1", detail="x", accept_may_fix=may_fix
    )


def _site(*readings: SpeakerReading) -> SiteReading:
    return SiteReading(UP, readings, listed=(ONE,))


def test_a_speaker_read_twice_is_accepted_when_one_of_its_readings_is_complete() -> None:
    gone = SpeakerReading(STALE, reachable=False)
    acceptance = accept_site(WatchState.empty(), _site(gone, _complete()), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [a.device_id for a in acceptance.accepted] == [ONE.device_id]
    assert acceptance.not_accepted == ()


def test_a_speaker_listed_by_its_address_is_taken_under_the_id_it_gives_itself() -> None:
    by_address = DeviceRef("192.0.2.11", "192.0.2.11", "192.0.2.11")
    reading = replace(_complete(by_address), info=SpeakerInfo(ONE.device_id, "Speaker 1", ACCOUNT, ""))
    acceptance = accept_site(
        WatchState.empty(), SiteReading(UP, (reading,), listed=(by_address,)), now=NOW, clock_tolerance_s=TOLERANCE_S
    )
    assert list(acceptance.watch.baselines) == [ONE.device_id]
    assert acceptance.accepted[0].after.device == ONE


def test_another_box_answering_at_a_speakers_address_is_not_taken_for_it() -> None:
    other = replace(_complete(), info=SpeakerInfo("F0F000000099", "Speaker 9", "1000099", ""))
    acceptance = accept_site(WatchState.empty(), _site(other), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert acceptance.accepted == ()
    assert [(n.device.device_id, n.reason) for n in acceptance.not_accepted] == [
        (ONE.device_id, Incomplete.DID_NOT_ANSWER)
    ]
    assert acceptance.watch.baselines == {}


def test_only_the_keys_accept_may_settle_are_cleared_for_an_accepted_speaker() -> None:
    short, clock = AlertKey(K.SHORT, ONE.device_id), AlertKey(K.CLOCK_RESET, ONE.device_id)
    other = AlertKey(K.SHORT, "F0F000000002")
    watch = replace(
        WatchState.empty(),
        keys={
            short: _key(K.SHORT, may_fix=True),
            clock: _key(K.CLOCK_RESET, may_fix=False),
            other: _key(K.SHORT, may_fix=True),
        },
    )
    acceptance = accept_site(watch, _site(_complete()), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert acceptance.cleared == (short,)
    assert set(acceptance.watch.keys) == {clock, other}


@pytest.mark.parametrize(
    ("reading", "reason"),
    [
        (SpeakerReading(ONE, reachable=False), Incomplete.DID_NOT_ANSWER),
        (replace(_complete(), radio_ready=False), Incomplete.RADIO_NOT_READY),
        (replace(_complete(), wedged=True), Incomplete.WEDGED),
        (replace(_complete(), stored_rows=None), Incomplete.NO_STORED_COPY),
        (
            # Listed by its address, and its /info names no id: it cannot be keyed by one.
            replace(
                _complete(DeviceRef("192.0.2.11", "192.0.2.11", "192.0.2.11")),
                info=SpeakerInfo("", "Speaker 1", ACCOUNT, ""),
            ),
            Incomplete.NO_OWN_ID,
        ),
    ],
    ids=["no-answer", "radio", "wedged", "no-stored-copy", "no-own-id"],
)
def test_every_reason_a_reading_is_not_complete_is_named(reading: SpeakerReading, reason: Incomplete) -> None:
    assert incomplete(reading) is reason
    acceptance = accept_site(WatchState.empty(), _site(reading), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [n.reason for n in acceptance.not_accepted] == [reason]
    assert not acceptance.decided


# --- how the command words a change --------------------------------------------------------------


def _baseline(*, slots: tuple[int, ...] = (1, 2), account: str = ACCOUNT, name: str = "Speaker 1") -> Baseline:
    return Baseline(replace(ONE, name=name), account, tuple(_preset(s) for s in slots), NOW)


def test_a_first_last_known_good_names_its_buttons() -> None:
    assert changes(AcceptedSpeaker(ONE.device_id, None, _baseline()), account_ending_chars=ENDING) == [
        "first last-known-good, buttons 1, 2"
    ]


def test_an_unchanged_speaker_has_no_changes() -> None:
    assert changes(AcceptedSpeaker(ONE.device_id, _baseline(), _baseline()), account_ending_chars=ENDING) == []


def test_every_kind_of_change_is_named_before_and_after() -> None:
    after = replace(
        _baseline(slots=(), account="", name="Kitchen\x1b[31m"),
        presets=(_preset(1, "http://radio.example/other"),),
    )
    assert changes(AcceptedSpeaker(ONE.device_id, _baseline(), after), account_ending_chars=ENDING) == [
        "buttons 1, 2 -> 1",
        "button(s) 1 hold another station",
        "account ...0001 -> none",
        "name Speaker 1 -> Kitchen[31m",
    ]


def test_an_account_change_ending_alike_shows_enough_to_tell_them_apart() -> None:
    after = _baseline(account="2000001")
    assert changes(AcceptedSpeaker(ONE.device_id, _baseline(), after), account_ending_chars=ENDING) == [
        "account ...1000001 -> ...2000001"
    ]


def test_an_account_change_shows_the_configured_number_of_last_characters() -> None:
    after = _baseline(account="2000002")
    assert changes(AcceptedSpeaker(ONE.device_id, _baseline(), after), account_ending_chars=6) == [
        "account ...000001 -> ...000002"
    ]


def test_a_run_stopped_while_it_read_says_it_saved_nothing() -> None:
    acceptance = accept_site(WatchState.empty(), _site(_complete()), now=NOW, clock_tolerance_s=TOLERANCE_S)
    outcome = AcceptOutcome(
        state_path=Path("state.json"), site=_site(), acceptance=acceptance, dry_run=False, stopped=True, saved=False
    )
    assert render_accept_text(outcome, account_ending_chars=ENDING).splitlines()[-1] == "stopped: nothing saved"
