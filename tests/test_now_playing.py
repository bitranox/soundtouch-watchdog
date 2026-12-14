"""What a speaker's /now_playing names: its source and whose stream it plays.

The wedge repair reads this after its POWER press: standby, still wedged, its own station, or the
house zone (another speaker's device id under ``LOCAL_INTERNET_RADIO``). The parser and the full
read are driven over HTTP with the captured bodies; nothing of ours is patched.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import Timeouts
from soundtouch_watchdog.adapters.speaker.parse import MAX_BODY_BYTES, SpeakerBodyError, parse_now_playing
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.domain.readings import RADIO_SOURCE, DeviceRef, NowPlaying

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
MASTER = "F0F000000009"
WEDGED_500 = b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>"


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _playing(device_id: str, source: str) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8" ?><nowPlaying deviceID="{device_id}" source="{source}">'
        f'<ContentItem source="{source}" type="stationurl" location="/station?data=x" isPresetable="true">'
        "<itemName>Radio</itemName></ContentItem><playStatus>PLAY_STATE</playStatus></nowPlaying>"
    ).encode()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(_body("now_playing_standby.xml"), NowPlaying("STANDBY", "F0F000000003"), id="standby"),
        pytest.param(_body("now_playing_setup.xml"), NowPlaying("SETUP", "F0F000000001"), id="setup"),
        pytest.param(_playing(DEVICE.device_id, RADIO_SOURCE), NowPlaying(RADIO_SOURCE, DEVICE.device_id), id="own"),
        pytest.param(_playing(MASTER, RADIO_SOURCE), NowPlaying(RADIO_SOURCE, MASTER), id="zone"),
        pytest.param(b'<nowPlaying source="AUX"/>', NowPlaying("AUX", ""), id="no-device-id"),
        pytest.param(WEDGED_500, None, id="event-in-wrong-state"),
    ],
)
def test_now_playing_names_the_source_and_the_device(body: bytes, expected: NowPlaying | None) -> None:
    assert parse_now_playing(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"<info/>", id="another-document"),
        pytest.param(b"not xml", id="not-xml"),
        pytest.param(b"<nowPlaying/>" + b" " * MAX_BODY_BYTES, id="oversized"),
        pytest.param(b"EVENT_IN_WRONG_STATE" + b" " * MAX_BODY_BYTES, id="oversized-wedge"),
    ],
)
def test_a_body_that_is_not_a_now_playing_document_is_refused(body: bytes) -> None:
    with pytest.raises(SpeakerBodyError):
        parse_now_playing(body)


def _reader(now_playing: tuple[int, bytes]) -> HttpSpeakerReader:
    routes = {
        "/info": (200, _body("info_st30.xml")),
        "/presets": (200, _body("presets_orion.xml")),
        "/sources": (200, _body("sources_ready.xml")),
        "/now_playing": now_playing,
        "/clockTime": (200, _body("clock_time_ok.xml")),
    }

    def handle(request: httpx2.Request) -> httpx2.Response:
        status, body = routes.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    return HttpSpeakerReader(client, budget_s=Timeouts().speaker_budget_s)


def test_a_full_read_keeps_what_now_playing_named() -> None:
    reading = _reader((200, _playing(MASTER, RADIO_SOURCE))).read(DEVICE)
    assert reading.reachable
    assert reading.playing == NowPlaying(RADIO_SOURCE, MASTER)
    assert not reading.wedged


def test_a_wedged_read_names_no_source() -> None:
    reading = _reader((500, WEDGED_500)).read(DEVICE)
    assert (reading.reachable, reading.wedged, reading.playing) == (True, True, None)


def test_a_setup_read_is_wedged_and_names_setup() -> None:
    reading = _reader((200, _body("now_playing_setup.xml"))).read(DEVICE)
    assert (reading.wedged, reading.playing) == (True, NowPlaying("SETUP", "F0F000000001"))
