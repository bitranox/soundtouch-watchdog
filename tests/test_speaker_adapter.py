"""Speaker adapter: parse the real captured bodies, refuse hostile XML, read over HTTP."""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import Timeouts, WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.parse import (
    MAX_BODY_BYTES,
    SpeakerBodyError,
    parse_clock,
    parse_info,
    parse_presets,
    parse_radio_ready,
    parse_wedged,
)
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.domain.locations import PLAYBACK_PATH, orion_location
from soundtouch_watchdog.domain.readings import DeviceRef

if TYPE_CHECKING:
    from collections.abc import Iterator

LIMITS = Timeouts()

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_info_of_a_registered_speaker() -> None:
    info = parse_info(_body("info_st30.xml"))
    assert info.device_id.startswith("F0F0")
    assert info.name.startswith("Speaker ")
    assert info.account
    assert info.marge_url.startswith("http://192.0.2.")


def test_info_of_the_firmware_20_adapter_has_no_account() -> None:
    assert parse_info(_body("info_fw20.xml")).account == ""


@pytest.mark.parametrize("fixture", ["presets_orion.xml", "presets_fw20.xml", "presets_relative.xml"])
def test_six_presets_with_decoded_streams(fixture: str) -> None:
    presets = parse_presets(_body(fixture))
    assert [p.slot for p in presets] == [1, 2, 3, 4, 5, 6]
    assert all(p.stream.startswith(("http://", "https://")) for p in presets)
    assert all(p.source == "LOCAL_INTERNET_RADIO" for p in presets)


def test_an_escaped_ampersand_in_a_stream_survives() -> None:
    slot4 = parse_presets(_body("presets_orion.xml"))[3]
    assert slot4.stream.endswith("skey:1565865957&context=fHA6LTE=")


def test_the_relative_form_decodes_to_the_same_streams_as_the_absolute_form() -> None:
    relative = parse_presets(_body("presets_relative.xml"))
    absolute = parse_presets(_body("presets_orion.xml"))
    assert all(p.location.startswith("/station?data=") for p in relative)
    assert [p.stream for p in relative] == [p.stream for p in absolute]


def test_the_legacy_form_decodes_to_the_same_stream() -> None:
    legacy = parse_presets(_body("presets_legacy.xml"))[5]
    assert legacy.stream == "http://dfm.hostingradio.ru/montecarlo96.aacp"
    assert "/custom/v1/playback/" in legacy.location


def test_a_preset_s_stream_is_the_one_its_location_makes_the_service_serve() -> None:
    # The stream field is what the station probe checks: an Orion location whose query also carries
    # playback-path text is served from its data parameter, so that is the stream to probe.
    served, decoy = "https://other.example.com/live", "https://radio.example.com/live"
    decoy_blob = base64.urlsafe_b64encode(decoy.encode()).decode()
    location = orion_location(served, "Crafted") + "&z=" + PLAYBACK_PATH + decoy_blob
    body = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets><preset id="1" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="'
        + html.escape(location, quote=True).encode()
        + b'"><itemName>Crafted</itemName></ContentItem></preset></presets>'
    )
    (preset,) = parse_presets(body)
    assert (preset.location, preset.stream) == (location, served)


def test_a_missing_button_is_simply_absent() -> None:
    assert [p.slot for p in parse_presets(_body("presets_five.xml"))] == [1, 2, 4, 5, 6]


@pytest.mark.parametrize(
    ("fixture", "ready"),
    [("sources_ready.xml", True), ("sources_fw20.xml", True), ("sources_radio_unavailable.xml", False)],
)
def test_radio_readiness_is_read_from_the_attribute(fixture: str, ready: bool) -> None:
    assert parse_radio_ready(_body(fixture)) is ready


@pytest.mark.parametrize(
    ("body", "wedged"),
    [
        (_body("now_playing_standby.xml"), False),
        (_body("now_playing_setup.xml"), True),
        (b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>", True),
    ],
)
def test_wedge_detection(body: bytes, wedged: bool) -> None:
    assert parse_wedged(body) is wedged


@pytest.mark.parametrize(
    ("fixture", "epoch"), [("clock_time_ok.xml", 1_790_519_117), ("clock_time_2015.xml", 1_436_214_410)]
)
def test_clock_is_the_utc_epoch(fixture: str, epoch: int) -> None:
    assert parse_clock(_body(fixture)) == epoch


def test_an_external_entity_is_never_resolved() -> None:
    hostile = (
        b'<?xml version="1.0"?><!DOCTYPE info [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<info deviceID="F0F000000001"><name>&xxe;</name><margeAccountUUID></margeAccountUUID>'
        b"<margeURL>http://192.0.2.10:8000</margeURL></info>"
    )
    assert "root:" not in parse_info(hostile).name


def test_an_oversized_body_is_refused_before_parsing() -> None:
    with pytest.raises(SpeakerBodyError, match="bytes"):
        parse_info(b"<info>" + b" " * MAX_BODY_BYTES + b"</info>")


def test_the_wrong_document_is_refused() -> None:
    with pytest.raises(SpeakerBodyError, match="expected <presets>"):
        parse_presets(_body("info_st30.xml"))


def test_a_unicode_digit_preset_id_is_skipped_not_a_crash() -> None:
    """`str.isdigit()` accepts Unicode digits ('2' superscript) that `int()` then refuses."""
    body = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets>'
        b'<preset id="\xc2\xb2" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="x">'
        b"<itemName>Bad</itemName></ContentItem></preset>"
        b'<preset id="1" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="y">'
        b"<itemName>Good</itemName></ContentItem></preset></presets>"
    )
    assert [p.slot for p in parse_presets(body)] == [1]


def test_a_five_thousand_digit_preset_id_is_skipped_not_a_crash() -> None:
    """A decimal string of thousands of digits makes `int()` refuse (integer string limit)."""
    huge = b"9" * 5000
    body = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets><preset id="' + huge + b'" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="x">'
        b"<itemName>Bad</itemName></ContentItem></preset></presets>"
    )
    assert parse_presets(body) == ()


def test_a_unicode_digit_clock_time_reads_as_no_clock() -> None:
    body = '<?xml version="1.0" encoding="UTF-8" ?><clockTime utcTime="²" />'.encode()
    assert parse_clock(body) is None


def test_a_five_thousand_digit_clock_time_reads_as_no_clock() -> None:
    huge = b"9" * 5000
    body = b'<?xml version="1.0" encoding="UTF-8" ?><clockTime utcTime="' + huge + b'" />'
    assert parse_clock(body) is None


def _reader(routes: dict[str, tuple[int, bytes]], *, refuse: bool = False) -> HttpSpeakerReader:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if refuse:
            raise httpx2.ConnectError("connection refused", request=request)
        status, body = routes.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    return HttpSpeakerReader(httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s)


HEALTHY_ROUTES = {
    "/info": (200, _body("info_st30.xml")),
    "/presets": (200, _body("presets_orion.xml")),
    "/sources": (200, _body("sources_ready.xml")),
    "/now_playing": (200, _body("now_playing_standby.xml")),
    "/clockTime": (200, _body("clock_time_ok.xml")),
}


def test_a_healthy_speaker_reads_completely() -> None:
    reading = _reader(HEALTHY_ROUTES).read(DEVICE)
    assert reading.reachable
    assert len(reading.presets) == 6
    assert reading.radio_ready
    assert not reading.wedged
    assert reading.clock_epoch == 1_790_519_117
    assert reading.stored_rows is None


def test_a_500_on_now_playing_keeps_the_wedge_document() -> None:
    routes = {**HEALTHY_ROUTES, "/now_playing": (500, b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>")}
    reading = _reader(routes).read(DEVICE)
    assert reading.reachable
    assert reading.wedged


def test_a_missing_clock_endpoint_leaves_the_clock_unread() -> None:
    routes = {k: v for k, v in HEALTHY_ROUTES.items() if k != "/clockTime"}
    reading = _reader(routes).read(DEVICE)
    assert reading.reachable
    assert reading.clock_epoch is None


def test_a_refused_connection_is_unreachable_with_the_reason() -> None:
    reading = _reader({}, refuse=True).read(DEVICE)
    assert not reading.reachable
    assert "refused" in reading.error


def test_an_error_status_on_presets_is_unreachable_not_short() -> None:
    reading = _reader({**HEALTHY_ROUTES, "/presets": (503, b"")}).read(DEVICE)
    assert not reading.reachable
    assert reading.presets == ()


def _chunks_that_forbid_reading_past_the_cap(chunk_size: int, needed: int) -> Iterator[bytes]:
    """Yield exactly `needed` chunks, then raise if anything asks for one more.

    `needed` chunks push the running total just over MAX_BODY_BYTES. A reader that bounds the
    network read itself stops after the `needed`th chunk; a reader that buffers the whole reply
    first (`response.content`) keeps pulling and hits the trailing `raise`.
    """

    def generate() -> Iterator[bytes]:
        for _ in range(needed):
            yield b"x" * chunk_size
        raise AssertionError("read past the point the cap should have stopped it")

    return generate()


def test_a_streamed_oversized_info_body_reads_as_unreachable_with_the_limit_named() -> None:
    chunk_size = 1000
    needed = MAX_BODY_BYTES // chunk_size + 1  # cumulative total lands just over the limit

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/info":
            return httpx2.Response(200, content=_chunks_that_forbid_reading_past_the_cap(chunk_size, needed))
        status, body = HEALTHY_ROUTES.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    reader = HttpSpeakerReader(httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s)
    reading = reader.read(DEVICE)
    assert not reading.reachable
    assert str(MAX_BODY_BYTES) in reading.error


def test_a_wedged_500_body_over_the_limit_is_refused_not_matched() -> None:
    with pytest.raises(SpeakerBodyError, match="bytes"):
        parse_wedged(b"EVENT_IN_WRONG_STATE " + b" " * MAX_BODY_BYTES)


def test_a_button_reported_twice_is_refused() -> None:
    """Keying presets by button would keep one and hide the other from the stored-copy
    comparison; a speaker that reports one button twice answered something untrustworthy."""
    body = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets>'
        b'<preset id="2" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="x">'
        b"<itemName>B</itemName></ContentItem></preset>"
        b'<preset id="2" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="y">'
        b"<itemName>A</itemName></ContentItem></preset></presets>"
    )
    with pytest.raises(SpeakerBodyError, match="button 2 twice"):
        parse_presets(body)


def test_the_clock_reading_carries_the_wall_time_of_its_own_read() -> None:
    # A pass reads many speakers one after another, so the pass's own start time can be minutes
    # older than this request. The reading carries the time it was taken, judged against later.
    wall = [1_000]

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/clockTime":
            wall[0] = 1_790_519_117
        status, body = HEALTHY_ROUTES.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    reader = HttpSpeakerReader(
        httpx2.Client(transport=httpx2.MockTransport(handle)), budget_s=LIMITS.speaker_budget_s, now=lambda: wall[0]
    )
    reading = reader.read(DEVICE)
    assert reading.clock_epoch == 1_790_519_117
    assert reading.clock_read_at == 1_790_519_117


def test_an_unread_clock_carries_no_read_time() -> None:
    routes = {k: v for k, v in HEALTHY_ROUTES.items() if k != "/clockTime"}
    reading = _reader(routes).read(DEVICE)
    assert reading.clock_epoch is None
    assert reading.clock_read_at is None


def test_the_site_stamps_a_clock_reading_with_the_watchdogs_own_clock() -> None:
    # The wiring: the wall clock a pass runs on is the one the reader stamps with.
    def handle(request: httpx2.Request) -> httpx2.Response:
        status, body = HEALTHY_ROUTES.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    opener = site_opener(transport=httpx2.MockTransport(handle), clock=FixedClock(1_790_519_200))
    with opener(WatchdogSettings(service_url="http://192.0.2.10:8000")) as access:
        reading = access.speakers.read(DEVICE)
    assert reading.clock_read_at == 1_790_519_200


def test_a_clock_body_without_a_time_carries_no_read_time() -> None:
    routes = {**HEALTHY_ROUTES, "/clockTime": (200, b'<?xml version="1.0"?><clockTime/>')}
    reading = _reader(routes).read(DEVICE)
    assert reading.clock_epoch is None
    assert reading.clock_read_at is None
