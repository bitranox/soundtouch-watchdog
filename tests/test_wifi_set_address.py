"""The Wi-Fi set's speaker address: parsed once, where a pass builds the entry, so one address is one spelling.

The service lists a speaker under whatever text its key holds; ``ipaddress`` accepts an IPv6 address
in any case and with a scope id. The set keeps the canonical form ``known_hosts`` keys an address
by, so the sampler can use the row and a speaker answering at an address takes it from the row of
another speaker there, whichever spelling each was listed under. Both stores answer alike: the
real database in ``tmp_path`` and the in-memory double.
"""

from __future__ import annotations

import logging
from datetime import UTC
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.memory.wifi_set import RecordingWifiSet
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.wifi_set import UnusableAddress, WifiSetRecorder, wifi_set_entries
from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import NetworkInfo, NetworkInterface

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from soundtouch_watchdog.application.ports import WifiSetStore

pytestmark = pytest.mark.os_agnostic

NOW = 1_790_519_120
SITE_S = 600
SET_LOGGER = "soundtouch_watchdog.application.wifi_set"
WIFI = NetworkInfo(
    interfaces=(NetworkInterface(kind="WIFI_INTERFACE", name="wlan0", state="NETWORK_WIFI_CONNECTED", ip=""),)
)


def _answered(device: DeviceRef) -> SpeakerReading:
    return SpeakerReading(device=device, reachable=True, network=WIFI)


def _record(store: WifiSetStore, device: DeviceRef, *, read_at: int) -> None:
    WifiSetRecorder(store, tz=UTC).record([_answered(device)], listed=frozenset(), exclude=(), read_at=read_at)


@pytest.fixture(params=["sqlite", "memory"])
def set_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[WifiSetStore]:
    """The real store in ``tmp_path`` and the in-memory double."""
    if request.param == "memory":
        yield RecordingWifiSet()
        return
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        yield db


def test_an_address_listed_in_upper_case_is_kept_canonical_and_sampled(set_store: WifiSetStore) -> None:
    _record(set_store, DeviceRef(ip="2001:DB8::5", device_id="F0F000000005", name="Speaker 5"), read_at=NOW)
    stored = set_store.wifi_speakers()
    assert [speaker.address for speaker in stored.speakers] == [SpeakerAddress("2001:db8::5")]
    assert stored.skipped == 0


def test_one_address_in_two_spellings_is_one_address_to_the_retire_rule(set_store: WifiSetStore) -> None:
    # The speaker answering at the address takes it from the row another speaker left there.
    _record(set_store, DeviceRef(ip="2001:db8::7", device_id="F0F0000000A0", name="Speaker A"), read_at=NOW)
    _record(set_store, DeviceRef(ip="2001:DB8::7", device_id="F0F0000000B0", name="Speaker B"), read_at=NOW + SITE_S)
    assert [speaker.device_id for speaker in set_store.wifi_speakers().speakers] == ["F0F0000000B0"]


def test_a_scoped_address_gives_no_entry_and_a_note_naming_the_speaker() -> None:
    scoped = DeviceRef(ip="fe80::1%eth0", device_id="F0F0000000C0", name="Speaker 9")
    judged = wifi_set_entries([_answered(scoped)], listed=frozenset(), exclude=())
    assert judged.entries == ()
    assert judged.notes == (UnusableAddress(device_id="F0F0000000C0", name="Speaker 9"),)


def test_a_scoped_address_is_warned_about_naming_the_speaker(caplog: pytest.LogCaptureFixture) -> None:
    scoped = DeviceRef(ip="fe80::1%eth0", device_id="F0F0000000C0", name="Speaker 9")
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        _record(RecordingWifiSet(), scoped, read_at=NOW)
    warned = [record.getMessage() for record in caplog.records if record.name == SET_LOGGER]
    assert len(warned) == 1
    assert "Speaker 9 (F0F0000000C0)" in warned[0]
    assert "left out of the set" in warned[0]
