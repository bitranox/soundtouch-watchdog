"""Read a whole site end to end: real adapters, real use case, in-process service and speakers."""

from __future__ import annotations

import base64
import json
import urllib.parse
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeSpeaker, FakeStream, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.application.check import CheckResult, CheckVerdict, run_check
from soundtouch_watchdog.application.site import read_site
from soundtouch_watchdog.domain.errors import ServiceUnavailableError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.locations import ORION_PATH, orion_location
from soundtouch_watchdog.domain.readings import DeviceRef, SiteReading, StreamVerdict

if TYPE_CHECKING:
    from soundtouch_watchdog.application.ports import ServiceReader
    from soundtouch_watchdog.domain.readings import BmxService, DeviceListing, StoredRow

NOW = 1_790_519_120
SETTINGS = WatchdogSettings(service_url="http://192.0.2.10:8000")
SERVICE_FIXTURES = Path(__file__).parent / "fixtures" / "service"
SPEAKER_FIXTURES = Path(__file__).parent / "fixtures" / "speaker"


def _check(site: FakeSite, *, stations: bool = False) -> CheckResult:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return run_check(access, max_parallel=4, probe_stations=stations, clock_tolerance_s=3600)


def test_the_captured_site_is_healthy(home_site: FakeSite) -> None:
    """Both real speakers read clean. Neither silent kind alerts: the firmware-20 box is
    unregistered, and both hold their presets in the absolute Orion form v0.137.1 wrote."""
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINE
    assert [(f.subject, f.kind) for f in result.findings] == [
        ("F0F000000003", FindingKind.ABSOLUTE_LOCATION),
        ("F0F00000000D", FindingKind.ABSOLUTE_LOCATION),
        ("F0F00000000D", FindingKind.UNREGISTERED),
    ]
    assert result.site.service.version == "v0.137.1"
    assert result.site.service.registry is not None


def test_a_registry_advertising_another_host_is_registry_foreign(home_site: FakeSite) -> None:
    """The cloned-container case: every speaker still looks migrated, the registry does not."""
    home_site.registry = (SERVICE_FIXTURES / "registry_foreign.json").read_bytes()
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINDINGS
    foreign = [f for f in result.findings if f.kind is FindingKind.REGISTRY_FOREIGN]
    assert [f.subject for f in foreign] == ["service"]
    assert "198.51.100.20:8000" in foreign[0].detail


def test_the_fixture_registry_on_the_service_host_is_not_foreign(home_site: FakeSite) -> None:
    home_site.registry = (SERVICE_FIXTURES / "registry_ok.json").read_bytes()
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINE


def test_a_dns_mode_registry_is_not_judged(home_site: FakeSite) -> None:
    home_site.registry = (SERVICE_FIXTURES / "registry_dns_mode.json").read_bytes()
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINE
    assert all(f.kind is not FindingKind.REGISTRY_FOREIGN for f in result.findings)


def test_an_unreadable_registry_does_not_stop_the_pass_and_is_a_finding_with_its_reason(home_site: FakeSite) -> None:
    # Before, an unreadable registry was only logged and the check read FINE: nothing ever told
    # the owner that what the service sends the speakers could no longer be judged.
    home_site.registry = None
    result = _check(home_site)
    assert result.site.service.registry is None
    assert len(result.site.speakers) == 2
    assert result.verdict is CheckVerdict.FINDINGS
    unreadable = [f for f in result.findings if f.kind is FindingKind.REGISTRY_UNREADABLE]
    assert [f.subject for f in unreadable] == ["service"]
    assert "404" in unreadable[0].detail


@pytest.mark.parametrize("body", [b"{}", b'{"error": "starting"}'])
def test_a_json_body_without_the_services_list_is_unreadable_not_entries_missing(
    home_site: FakeSite, body: bytes
) -> None:
    # Not the registry: the alert names the parse reason and waits for the unreadable threshold,
    # instead of telling the owner the entries are gone.
    home_site.registry = body
    kinds = {f.kind: f.detail for f in _check(home_site).findings}
    assert FindingKind.REGISTRY_ENTRY_MISSING not in kinds
    assert "bmx_services" in kinds[FindingKind.REGISTRY_UNREADABLE]


def test_an_empty_services_list_is_both_entries_missing_not_unreadable(home_site: FakeSite) -> None:
    home_site.registry = b'{"bmx_services": []}'
    kinds = {f.kind: f.detail for f in _check(home_site).findings}
    assert FindingKind.REGISTRY_UNREADABLE not in kinds
    assert "LOCAL_INTERNET_RADIO, TUNEIN" in kinds[FindingKind.REGISTRY_ENTRY_MISSING]


class _SilentRegistry:
    """A ServiceReader whose registry fails with an exception that carries no text."""

    def __init__(self, inner: ServiceReader) -> None:
        self._inner = inner

    @property
    def base_url(self) -> str:
        return self._inner.base_url

    def liveness(self) -> None:
        self._inner.liveness()

    def version(self) -> str:
        return self._inner.version()

    def registry(self) -> tuple[BmxService, ...]:
        raise ServiceUnavailableError

    def devices(self) -> DeviceListing:
        return self._inner.devices()

    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None:
        return self._inner.stored_rows(ip)


def test_a_registry_failure_without_text_is_still_unreadable_naming_the_error_type(home_site: FakeSite) -> None:
    # An empty reason would read as "not asked": no finding, and both registry streaks held for
    # good. The error's type stands in for the text it does not have.
    opener = site_opener(transport=home_site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        result = run_check(
            replace(access, service=_SilentRegistry(access.service)),
            max_parallel=4,
            probe_stations=False,
            clock_tolerance_s=3600,
        )
    unreadable = [f for f in result.findings if f.kind is FindingKind.REGISTRY_UNREADABLE]
    assert [f.detail for f in unreadable] == ["the BMX registry could not be read: ServiceUnavailableError"]


def test_a_down_service_reports_no_unreadable_registry(home_site: FakeSite) -> None:
    home_site.service_up = False
    result = _check(home_site)
    assert all(f.kind is not FindingKind.REGISTRY_UNREADABLE for f in result.findings)
    assert result.site.service.registry_error == ""


def test_the_registry_is_read_once_next_to_the_version_and_devices(home_site: FakeSite) -> None:
    _check(home_site)
    service = [r.split(" ", 1)[1].removeprefix("http://192.0.2.10:8000") for r in home_site.requests]
    service = [path for path in service if not path.startswith("http")]
    assert service.count("/bmx/registry/v1/services") == 1
    assert service.index("/bmx/registry/v1/services") < service.index("/api/control/devices/192.0.2.11/stored-presets/")


def test_a_lost_service_copy_is_account_short_for_the_registered_speaker_only(home_site: FakeSite) -> None:
    home_site.stored["192.0.2.11"] = (SERVICE_FIXTURES / "stored_rows_empty.json").read_bytes()
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINDINGS
    assert {(f.subject, f.kind) for f in result.findings} == {
        ("F0F000000003", FindingKind.ABSOLUTE_LOCATION),
        ("F0F000000003", FindingKind.ACCOUNT_SHORT),
        ("F0F00000000D", FindingKind.ABSOLUTE_LOCATION),
        ("F0F00000000D", FindingKind.UNREGISTERED),
    }


def test_an_unreadable_stored_body_leaves_the_rows_unknown(home_site: FakeSite) -> None:
    """A body the service's own model rejects must not read as an empty account."""
    home_site.stored["192.0.2.11"] = b"not json"
    result = _check(home_site)
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert reading.stored_rows is None
    assert all(f.kind is not FindingKind.ACCOUNT_SHORT for f in result.findings)


def test_no_stored_entry_at_all_leaves_the_rows_unknown(home_site: FakeSite) -> None:
    """The service's own 404 for stored rows must also read as unknown, not empty."""
    del home_site.stored["192.0.2.11"]
    result = _check(home_site)
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert reading.stored_rows is None
    assert all(f.kind is not FindingKind.ACCOUNT_SHORT for f in result.findings)


def test_relative_presets_are_decoded_compared_and_probed(home_site: FakeSite) -> None:
    """The form AfterTouch writes from v0.138.0 on, against the service's absolute stored rows."""
    home_site.speakers["192.0.2.11"].presets = (SPEAKER_FIXTURES / "presets_relative.xml").read_bytes()
    streams = _all_streams(home_site)
    for stream in streams:
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    result = _check(home_site, stations=True)
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert all(p.stream for p in reading.presets)
    assert not [f for f in result.findings if f.subject == "F0F000000003"]
    probed = {s.stream for s in result.site.stations}
    assert {p.stream for p in reading.presets} <= probed
    assert result.verdict is CheckVerdict.FINE


def test_an_unreachable_speaker_is_unreachable_and_nothing_else(home_site: FakeSite) -> None:
    home_site.speakers["192.0.2.11"].reachable = False
    result = _check(home_site)
    kinds = {f.subject: f.kind for f in result.findings}
    assert kinds["F0F000000003"] is FindingKind.UNREACHABLE


def test_a_down_service_is_could_not_tell(home_site: FakeSite) -> None:
    home_site.service_up = False
    result = _check(home_site)
    assert result.verdict is CheckVerdict.UNKNOWN
    assert [f.kind for f in result.findings] == [FindingKind.SERVICE_DOWN]


def test_each_speaker_is_read_one_request_at_a_time_and_every_endpoint_once(home_site: FakeSite) -> None:
    _check(home_site)
    speaker_one = [r for r in home_site.requests if "192.0.2.11:8090" in r]
    assert [r.rsplit("/", 1)[1] for r in speaker_one] == ["info", "presets", "sources", "now_playing", "clockTime"]


def test_stations_are_probed_once_per_distinct_stream(home_site: FakeSite) -> None:
    for stream in _all_streams(home_site):
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    result = _check(home_site, stations=True)
    assert result.verdict is CheckVerdict.FINE
    assert len(result.site.stations) == len(_all_streams(home_site))
    assert all(s.probe.verdict is StreamVerdict.AUDIO for s in result.site.stations)


def test_a_dead_station_names_every_speaker_holding_it(home_site: FakeSite) -> None:
    streams = _all_streams(home_site)
    for stream in streams:
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    shared = "https://stream.radiotechnikum.at/CITYJAZZ"
    assert shared in streams
    home_site.streams[shared] = FakeStream(404, "text/html", b"gone")
    result = _check(home_site, stations=True)
    dead = [f for f in result.findings if f.kind is FindingKind.STATION_DEAD]
    assert len(dead) == 1
    assert "Speaker 1 button 2" in dead[0].detail
    assert "Speaker 2 button 6" in dead[0].detail


def test_a_unicode_digit_preset_id_does_not_abort_the_pass(home_site: FakeSite) -> None:
    """One speaker's malformed presets body must not stop the other speaker from being read."""
    home_site.speakers["192.0.2.11"].presets = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets>'
        b'<preset id="\xc2\xb2" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="x">'
        b"<itemName>Bad</itemName></ContentItem></preset></presets>"
    )
    result = _check(home_site)
    assert {r.device.ip for r in result.site.speakers} == {"192.0.2.11", "192.0.2.12"}
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert reading.reachable
    assert reading.presets == ()


def test_a_control_character_in_a_decoded_stream_does_not_abort_a_stations_pass(home_site: FakeSite) -> None:
    """A hostile preset location must read as one dead station, not crash `--stations`."""
    hostile_location = orion_location("http://a.example/\x01bad", "Bad", service="http://192.0.2.11:8000/")
    home_site.speakers["192.0.2.11"].presets = (
        b'<?xml version="1.0" encoding="UTF-8" ?><presets><preset id="1" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="'
        + hostile_location.encode()
        + b'"><itemName>Bad</itemName></ContentItem></preset></presets>'
    )
    result = _check(home_site, stations=True)
    assert {r.device.ip for r in result.site.speakers} == {"192.0.2.11", "192.0.2.12"}
    hostile = next(s for s in result.site.stations if s.stream == "http://a.example/\x01bad")
    assert hostile.probe.verdict is StreamVerdict.DEAD


def test_a_device_key_that_is_not_an_ip_address_does_not_abort_the_pass(home_site: FakeSite) -> None:
    """A malformed key in the service's own device list must be skipped, not crash the pass."""
    data = {
        "success": True,
        "data": {
            "192.0.2.11\n": {"info": {"device_id": "F0F000000009", "name": "Bad"}},
            "192.0.2.12": {"info": {"device_id": "F0F00000000D", "name": "Speaker 2"}},
        },
    }
    home_site.devices_body = json.dumps(data).encode()
    result = _check(home_site)
    assert [r.device.ip for r in result.site.speakers] == ["192.0.2.12"]


def test_a_success_false_device_list_reads_as_service_down_not_zero_speakers(home_site: FakeSite) -> None:
    home_site.devices_body = b'{"success":false,"data":{}}'
    result = _check(home_site)
    assert result.verdict is CheckVerdict.UNKNOWN
    assert [f.kind for f in result.findings] == [FindingKind.SERVICE_DOWN]


def test_a_success_false_stored_presets_leaves_the_rows_unknown(home_site: FakeSite) -> None:
    """`available: true` with `success: false` must still read as unknown, not empty."""
    home_site.stored["192.0.2.11"] = b'{"success":false,"data":{"available":true,"rows":[]}}'
    result = _check(home_site)
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert reading.stored_rows is None
    assert all(f.kind is not FindingKind.ACCOUNT_SHORT for f in result.findings)


def test_an_ipv6_speaker_is_read_not_reported_unreachable() -> None:
    """A speaker keyed by an IPv6 address must not read as unreachable from an unbracketed URL."""
    site = FakeSite()
    site.add_speaker(
        "2001:db8::1",
        FakeSpeaker(
            device_id="F0F000000099",
            name="IPv6 Speaker",
            info=b'<?xml version="1.0"?><info deviceID="F0F000000099"><name>IPv6 Speaker</name>'
            b"<margeAccountUUID>1000099</margeAccountUUID>"
            b"<margeURL>http://192.0.2.10:8000</margeURL></info>",
            presets=b'<?xml version="1.0"?><presets/>',
            sources=b'<?xml version="1.0"?><sources><sourceItem source="LOCAL_INTERNET_RADIO" '
            b'status="READY"/></sources>',
            now_playing=b'<?xml version="1.0"?><nowPlaying source="STANDBY"/>',
            clock_time=b'<?xml version="1.0"?><clockTime utcTime="1790519117"/>',
        ),
    )
    result = _check(site)
    reading = next(r for r in result.site.speakers if r.device.ip == "2001:db8::1")
    assert reading.reachable, reading.error
    assert result.findings == ()


def test_a_lone_surrogate_in_a_stream_location_does_not_abort_a_stations_pass() -> None:
    """A preset location decoding to a streamUrl holding a bare \\ud800 escape must not crash the
    prober with UnicodeEncodeError; the other speaker's stations must still be probed."""
    payload = json.dumps(
        {"name": "Bad", "imageUrl": "", "streamUrl": "https://a.example/\ud800bad"},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    encoded = base64.b64encode(payload.encode("utf-8", "surrogatepass")).decode("ascii")
    hostile_location = "http://192.0.2.11:8000" + ORION_PATH + "?data=" + urllib.parse.quote_plus(encoded, safe="")

    good_stream = "https://stream.example/live.mp3"
    good_location = orion_location(good_stream, "Good")

    site = FakeSite()
    site.add_speaker(
        "192.0.2.11",
        FakeSpeaker(
            device_id="F0F000000011",
            name="Hostile",
            info=b'<?xml version="1.0"?><info deviceID="F0F000000011"><name>Hostile</name></info>',
            presets=(
                b'<?xml version="1.0"?><presets><preset id="1" createdOn="1" updatedOn="1">'
                b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="'
                + hostile_location.encode()
                + b'"><itemName>Bad</itemName></ContentItem></preset></presets>'
            ),
            sources=b'<?xml version="1.0"?><sources><sourceItem source="LOCAL_INTERNET_RADIO" '
            b'status="READY"/></sources>',
            now_playing=b'<?xml version="1.0"?><nowPlaying source="STANDBY"/>',
            clock_time=b'<?xml version="1.0"?><clockTime utcTime="1790519117"/>',
        ),
    )
    site.add_speaker(
        "192.0.2.12",
        FakeSpeaker(
            device_id="F0F000000012",
            name="Good",
            info=b'<?xml version="1.0"?><info deviceID="F0F000000012"><name>Good</name></info>',
            presets=(
                b'<?xml version="1.0"?><presets><preset id="1" createdOn="1" updatedOn="1">'
                b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="'
                + good_location.encode()
                + b'"><itemName>Good</itemName></ContentItem></preset></presets>'
            ),
            sources=b'<?xml version="1.0"?><sources><sourceItem source="LOCAL_INTERNET_RADIO" '
            b'status="READY"/></sources>',
            now_playing=b'<?xml version="1.0"?><nowPlaying source="STANDBY"/>',
            clock_time=b'<?xml version="1.0"?><clockTime utcTime="1790519117"/>',
        ),
    )
    site.streams[good_stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)

    result = _check(site, stations=True)
    assert {r.device.ip for r in result.site.speakers} == {"192.0.2.11", "192.0.2.12"}
    assert [s.stream for s in result.site.stations] == [good_stream]
    assert result.site.stations[0].probe.verdict is StreamVerdict.AUDIO


def _all_streams(site: FakeSite) -> set[str]:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return {p.stream for d in access.service.devices().devices for p in access.speakers.read(d).presets if p.stream}


def test_a_speaker_listed_by_its_address_is_read_under_its_own_id_everywhere(home_site: FakeSite) -> None:
    # The service holds no info for 192.0.2.12, so the list names it by its address. The reading
    # every consumer sees (the table, the JSON, the station holders) carries the id it gives.
    home_site.list_devices(
        {"192.0.2.11": {"info": {"device_id": "F0F000000003", "name": "Speaker 1"}}, "192.0.2.12": {}}
    )
    result = _check(home_site)
    reading = next(r for r in result.site.speakers if r.device.ip == "192.0.2.12")
    # Both the id and the name come from the box's own /info (info_fw20.xml names it Speaker 7).
    assert (reading.device.device_id, reading.device.name) == ("F0F00000000D", "Speaker 7")
    assert {f.subject for f in result.findings} <= {r.device.device_id for r in result.site.speakers}


def test_another_box_at_a_listed_address_is_the_listed_speaker_not_answering(home_site: FakeSite) -> None:
    # The list says 192.0.2.11 is Kitchen; the box there says it is another speaker. Nothing that
    # box reported is Kitchen's: not its presets, not the stations they hold.
    home_site.list_devices(
        {
            "192.0.2.11": {"info": {"device_id": "F0F000000099", "name": "Kitchen"}},
            "192.0.2.12": {"info": {"device_id": "F0F00000000D", "name": "Speaker 2"}},
        },
    )
    for stream in _all_streams(home_site):
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    result = _check(home_site, stations=True)
    kitchen = next(r for r in result.site.speakers if r.device.ip == "192.0.2.11")
    assert (kitchen.reachable, kitchen.presets, kitchen.device.device_id) == (False, (), "F0F000000099")
    assert all(h.speaker != "Kitchen" for s in result.site.stations for h in s.holders)
    assert [f.kind for f in result.findings if f.subject == "F0F000000099"] == [FindingKind.UNREACHABLE]


# --- speakers read from their last-known-good (plan decisions 1 and 15) -----------------------

SPEAKER_ONE = DeviceRef("192.0.2.11", "F0F000000003", "Speaker 1")
SPEAKER_TWO = DeviceRef("192.0.2.12", "F0F00000000D", "Speaker 2")


def _read(site: FakeSite, *, fallback: tuple[DeviceRef, ...]) -> SiteReading:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return read_site(access, max_parallel=4, probe_stations=False, fallback_devices=fallback)


def _info_requests(site: FakeSite, ip: str) -> int:
    return sum(1 for request in site.requests if request.endswith(f"{ip}:8090/info"))


def test_a_speaker_the_list_no_longer_names_is_read_at_its_last_known_address(home_site: FakeSite) -> None:
    home_site.list_only("192.0.2.12")
    site = _read(home_site, fallback=(SPEAKER_ONE, SPEAKER_TWO))
    one = next(r for r in site.speakers if r.device.device_id == "F0F000000003")
    assert one.reachable
    assert one.device.ip == "192.0.2.11"
    assert site.read_at_last_known_address == ("F0F000000003",)
    assert [d.device_id for d in site.listed] == ["F0F00000000D"]


def test_a_listed_speaker_is_not_read_a_second_time_from_its_last_known_good(home_site: FakeSite) -> None:
    site = _read(home_site, fallback=(SPEAKER_ONE, SPEAKER_TWO))
    assert [r.device.device_id for r in site.speakers] == ["F0F000000003", "F0F00000000D"]
    assert site.read_at_last_known_address == ()
    assert _info_requests(home_site, "192.0.2.11") == 1


def test_an_address_a_listed_box_answers_at_is_read_once_and_the_unlisted_speaker_did_not_answer(
    home_site: FakeSite,
) -> None:
    # The list now names another box at Speaker 1's last address. That box is read once, under the
    # list's entry; Speaker 1 read there is a speaker that did not answer, with nothing of the box.
    home_site.another_box_at("192.0.2.11", device_id="F0F000000099", name="Speaker 9", account="1000099")
    site = _read(home_site, fallback=(SPEAKER_ONE, SPEAKER_TWO))
    assert _info_requests(home_site, "192.0.2.11") == 1
    one = next(r for r in site.speakers if r.device.device_id == "F0F000000003")
    assert (one.reachable, one.presets, one.info) == (False, (), None)
    assert "F0F000000099" in one.error
    assert next(r for r in site.speakers if r.device.device_id == "F0F000000099").reachable
    assert site.read_at_last_known_address == ("F0F000000003",)


def test_two_last_known_goods_at_one_address_read_it_once(home_site: FakeSite) -> None:
    home_site.list_only("192.0.2.12")
    moved = DeviceRef("192.0.2.11", "F0F000000077", "Speaker 7")
    site = _read(home_site, fallback=(SPEAKER_ONE, moved))
    assert _info_requests(home_site, "192.0.2.11") == 1
    readings = {r.device.device_id: r for r in site.speakers}
    assert readings["F0F000000003"].reachable
    assert not readings["F0F000000077"].reachable
    assert site.read_at_last_known_address == ("F0F000000003", "F0F000000077")


def test_with_the_service_down_every_last_known_good_is_read_at_its_address(home_site: FakeSite) -> None:
    # The device list could not be read, so nothing says who is listed; the speakers themselves
    # still answer, and a pass that reads them keeps their own streaks moving.
    home_site.service_up = False
    site = _read(home_site, fallback=(SPEAKER_ONE, SPEAKER_TWO))
    assert [(r.device.device_id, r.reachable) for r in site.speakers] == [
        ("F0F000000003", True),
        ("F0F00000000D", True),
    ]
    assert all(r.stored_rows is None for r in site.speakers)
    assert site.read_at_last_known_address == ("F0F000000003", "F0F00000000D")
    assert site.listed == ()


def test_a_check_reads_no_speaker_it_was_not_listed(home_site: FakeSite) -> None:
    home_site.list_only("192.0.2.12")
    result = _check(home_site)
    assert [r.device.device_id for r in result.site.speakers] == ["F0F00000000D"]
    assert result.site.read_at_last_known_address == ()


def test_a_speaker_the_list_names_only_by_its_address_is_read_once_under_that_entry(home_site: FakeSite) -> None:
    # The service lost its info for 192.0.2.12, so the list names it by address; the box there
    # is Speaker 2 itself, so it is listed, and its last-known-good adds no second reading.
    home_site.list_devices(
        {"192.0.2.11": {"info": {"device_id": "F0F000000003", "name": "Speaker 1"}}, "192.0.2.12": {}}
    )
    site = _read(home_site, fallback=(SPEAKER_ONE, SPEAKER_TWO))
    assert [(r.device.device_id, r.reachable) for r in site.speakers] == [
        ("F0F000000003", True),
        ("F0F00000000D", True),
    ]
    assert site.read_at_last_known_address == ()
    assert _info_requests(home_site, "192.0.2.12") == 1


def _away_and_listed_by_address(site: FakeSite, *ips: str) -> None:
    site.list_devices({ip: {} for ip in ips})
    for ip in ips:
        site.speakers[ip].reachable = False


def test_a_silent_address_is_the_one_speaker_last_known_there(home_site: FakeSite) -> None:
    _away_and_listed_by_address(home_site, "192.0.2.11")
    site = _read(home_site, fallback=(SPEAKER_ONE,))
    assert [(r.device, r.reachable) for r in site.speakers] == [(SPEAKER_ONE, False)]
    assert site.read_at_last_known_address == ()


def test_a_silent_address_two_speakers_were_last_known_at_stays_an_address(home_site: FakeSite) -> None:
    _away_and_listed_by_address(home_site, "192.0.2.11")
    moved = DeviceRef("192.0.2.11", "F0F000000077", "Speaker 7")
    site = _read(home_site, fallback=(SPEAKER_ONE, moved))
    assert [r.device.device_id for r in site.speakers] == ["192.0.2.11", "F0F000000003", "F0F000000077"]


def test_a_silent_address_is_not_the_speaker_that_answers_at_another_one(home_site: FakeSite) -> None:
    # Speaker 1 has a new address, and the list still names its old one as well.
    home_site.another_box_at("192.0.2.12", device_id="F0F000000003", name="Speaker 1", account="1000001")
    home_site.list_devices({"192.0.2.11": {}, "192.0.2.12": {}})
    home_site.speakers["192.0.2.11"].reachable = False
    site = _read(home_site, fallback=(SPEAKER_ONE,))
    assert [(r.device.device_id, r.reachable) for r in site.speakers] == [
        ("192.0.2.11", False),
        ("F0F000000003", True),
    ]
