"""One look: which speakers it asks, under which id it names them, and what it tells the deadline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.adapters.memory.account_fixtures import PEER, TARGET, account_site
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.application.wedge_look import read_wedged
from soundtouch_watchdog.domain.readings import DeviceRef

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.memory.site import FakeSite


@dataclass
class _Progress:
    """What the look told its deadline."""

    planned: list[int] = field(default_factory=list[int])

    def speakers_planned(self, waves: int) -> None:
        self.planned.append(waves)

    def streams_planned(self, waves: int) -> None:
        raise AssertionError(f"a look probes no stream, yet planned {waves} waves")


def _site() -> FakeSite:
    site = account_site()
    for device in (TARGET, PEER):
        site.speakers[device.ip].now_playing = f'<nowPlaying deviceID="{device.device_id}" source="SETUP"/>'.encode()
    return site


def _look(site: FakeSite, *devices: DeviceRef, max_parallel: int = 8) -> tuple[dict[str, str], _Progress]:
    progress = _Progress()
    reader = HttpSpeakerReader(httpx2.Client(transport=site.transport()), budget_s=30.0)
    return read_wedged(reader, devices, max_parallel=max_parallel, progress=progress), progress


def test_the_deadline_is_told_how_many_waves_the_look_takes() -> None:
    _, one = _look(_site(), TARGET, PEER)
    _, two = _look(_site(), TARGET, PEER, max_parallel=1)
    assert (one.planned, two.planned) == ([1], [2])


def test_two_speakers_listed_at_one_address_are_read_once() -> None:
    site = _site()
    _look(site, TARGET, DeviceRef(ip=TARGET.ip, device_id="F0F0000000AA", name="Ghost"))
    assert len(site.requests) == len(set(site.requests))


def test_the_second_speaker_listed_at_an_address_is_found_when_it_is_the_box_there() -> None:
    ghost = DeviceRef(ip=TARGET.ip, device_id="F0F0000000AA", name="Ghost")
    wedged, _ = _look(_site(), ghost, TARGET)
    assert wedged == {TARGET.device_id: TARGET.name}


def test_a_speaker_listed_by_its_address_is_named_by_the_id_it_gives_itself() -> None:
    wedged, _ = _look(_site(), DeviceRef(ip=TARGET.ip, device_id=TARGET.ip, name=TARGET.ip))
    assert set(wedged) == {TARGET.device_id}


def test_another_box_at_the_address_of_a_known_speaker_is_not_taken_for_it() -> None:
    wedged, _ = _look(_site(), DeviceRef(ip=TARGET.ip, device_id="F0F0000000AA", name="Ghost"))
    assert wedged == {}


def test_a_speaker_that_gives_no_answer_is_not_wedged() -> None:
    site = _site()
    site.speakers[PEER.ip].reachable = False
    wedged, _ = _look(site, TARGET, PEER)
    assert set(wedged) == {TARGET.device_id}
