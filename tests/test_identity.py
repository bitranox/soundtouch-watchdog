"""A speaker is who its own ``/info`` says it is, not who it was read as.

The service's device list keys speakers by IP address and names them from a cached ``info`` that
can be missing, in which case the listing falls back to the address as the id. A pass may also
read a speaker at the address it last answered on, which DHCP may since have given to another
box. Keying a speaker by either would file one speaker's faults under two names, or one box's
presets under another's.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeSpeaker
from soundtouch_watchdog.domain.classify import classify_site
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.observe import observe
from soundtouch_watchdog.domain.readings import (
    DeviceRef,
    Preset,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StoredRow,
)
from soundtouch_watchdog.domain.watch import AlertKey

TOLERANCE_S = WatchdogSettings().clock_tolerance_s

K = FindingKind
UP = ServiceReading(ServiceStatus.UP, version="v0.137.1")
ONE = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
TWO = DeviceRef("192.0.2.12", "F0F000000002", "Speaker 2")
#: How the device list names ONE when the service holds no ``info`` for it.
ONE_BY_ADDRESS = DeviceRef(ONE.ip, ONE.ip, ONE.ip)


def _answering_as(device: DeviceRef, *, read_as: DeviceRef) -> SpeakerReading:
    """A healthy box that says it is ``device``, read under the listing's ``read_as``."""
    return SpeakerReading(
        device=read_as,
        reachable=True,
        info=SpeakerInfo(device.device_id, device.name, "1234567", "http://192.0.2.10:8000"),
        presets=(Preset(1, "Radio", "LOCAL_INTERNET_RADIO", "", "http://radio.example/live"),),
        radio_ready=True,
        clock_epoch=1_790_519_117,
        stored_rows=(StoredRow(0, 1, RowVerdict.OK, "http://radio.example/live", ""),),
    )


def _subjects(reading: SpeakerReading) -> set[str]:
    return {
        f.subject for f in classify_site(SiteReading(UP, (reading,)), now=1_790_519_117, clock_tolerance_s=TOLERANCE_S)
    }


def test_a_speaker_listed_by_its_address_is_keyed_by_the_id_it_gives_for_itself() -> None:
    reading = _answering_as(ONE, read_as=ONE_BY_ADDRESS)
    assert reading.resolved().device == ONE
    assert _subjects(replace(reading, stored_rows=())) == {ONE.device_id}


def test_a_speaker_that_did_not_answer_keeps_the_name_it_was_read_as() -> None:
    gone = SpeakerReading(device=ONE_BY_ADDRESS, reachable=False)
    assert gone.resolved() is gone


def test_resolving_twice_changes_nothing_more() -> None:
    once = _answering_as(ONE, read_as=ONE_BY_ADDRESS).resolved()
    assert once.resolved() == once


def test_another_box_answering_at_a_speaker_s_address_is_that_speaker_not_answering() -> None:
    # ONE last answered on its address; DHCP has since given it to TWO. TWO's presets and stored
    # rows say nothing about ONE, and ONE did not answer.
    reading = _answering_as(TWO, read_as=ONE)
    findings = classify_site(SiteReading(UP, (reading,)), now=1_790_519_117, clock_tolerance_s=TOLERANCE_S)
    assert [(f.kind, f.subject) for f in findings] == [(K.UNREACHABLE, ONE.device_id)]
    assert TWO.device_id in findings[0].detail


def test_another_box_answering_at_a_speaker_s_address_clears_nothing_for_that_speaker() -> None:
    observed = observe(
        SiteReading(UP, (_answering_as(TWO, read_as=ONE),)),
        expected=frozenset({ONE.device_id}),
        last_seen={},
        stations_probed=False,
    )
    assert not observed.covers(AlertKey(K.SHORT, ONE.device_id))
    assert not observed.covers(AlertKey(K.SHORT, TWO.device_id))


def test_a_speaker_once_listed_by_its_address_clears_what_was_filed_under_that_address() -> None:
    # Pass 1 listed ONE without info and it did not answer: the fault was filed under its address.
    # Pass 2 lists it by its id and it is healthy; the address-keyed fault must clear (and recover),
    # not be held forever for a subject no reading will carry again.
    observed = observe(
        SiteReading(UP, (_answering_as(ONE, read_as=ONE),)),
        expected=frozenset({ONE.device_id}),
        last_seen={},
        stations_probed=False,
    )
    assert observed.covers(AlertKey(K.UNREACHABLE, ONE.ip))


def test_the_fake_site_refuses_a_speaker_whose_own_info_names_another_id() -> None:
    # A real speaker's listing and its /info name one id; a fake that serves otherwise would read
    # as another box answering at the address, and every test built on it would be about that.
    speaker = FakeSpeaker(
        device_id=ONE.device_id,
        name=ONE.name,
        info=b'<info deviceID="F0F000000003"><name>Speaker 1</name></info>',
        presets=b"<presets/>",
        sources=b"<sources/>",
        now_playing=b"<nowPlaying/>",
        clock_time=b"<clockTime/>",
    )
    with pytest.raises(ValueError, match="F0F000000003"):
        FakeSite().add_speaker(ONE.ip, speaker)
