"""``/networkInfo``: the parser on the two fixtures and on garbage, and the reader's sixth GET.

The sixth GET is advisory to the Wi-Fi sampler: while it is off nothing asks for it, and when it
fails, however it fails, the reading is exactly the one the five reads make (compared with a reader
that never makes it). The reader runs over ``httpx2.MockTransport`` and the manual monotonic clock,
as the reader's other tests do.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, WifiSettings
from soundtouch_watchdog.adapters.memory.site import FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.parse import MAX_BODY_BYTES, SpeakerBodyError, parse_network_info
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader, NetworkSpeakerReader
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.wifi import NetworkInfo, NetworkInterface

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.domain.readings import SpeakerReading

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
BUDGET_S = 5.0
WALL = 1_790_519_200

_BODIES = {
    "/info": "info_st30.xml",
    "/presets": "presets_orion.xml",
    "/sources": "sources_ready.xml",
    "/now_playing": "now_playing_standby.xml",
    "/clockTime": "clock_time_ok.xml",
    "/networkInfo": "network_info_wifi.xml",
}


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# --- the parser --------------------------------------------------------------------------------


def test_a_wifi_speaker_s_answer_lists_every_interface_in_order() -> None:
    info = parse_network_info(_body("network_info_wifi.xml"))
    assert info == NetworkInfo(
        interfaces=(
            NetworkInterface(kind="ETHERNET_INTERFACE", name="eth0", state="NETWORK_ETHERNET_DISCONNECTED", ip=""),
            NetworkInterface(kind="WIFI_INTERFACE", name="wlan0", state="NETWORK_WIFI_CONNECTED", ip="192.0.2.21"),
            NetworkInterface(kind="WIFI_INTERFACE", name="wlan1", state="NETWORK_WIFI_DISCONNECTED", ip=""),
        )
    )


def test_a_wired_speaker_s_answer_names_its_connected_ethernet() -> None:
    info = parse_network_info(_body("network_info_wired.xml"))
    assert [(item.name, item.state, item.ip) for item in info.interfaces] == [
        ("eth0", "NETWORK_ETHERNET_CONNECTED", "192.0.2.22"),
        ("wlan0", "NETWORK_WIFI_DISCONNECTED", ""),
    ]


def test_a_missing_attribute_reads_as_empty() -> None:
    info = parse_network_info(b"<networkInfo><interfaces><interface/></interfaces></networkInfo>")
    assert info.interfaces == (NetworkInterface(kind="", name="", state="", ip=""),)


def test_an_interface_outside_the_interfaces_element_is_not_read() -> None:
    body = b'<networkInfo><interface name="wlan9" state="NETWORK_WIFI_CONNECTED"/><interfaces/></networkInfo>'
    assert parse_network_info(body).interfaces == ()


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (b"not xml at all", "not XML"),
        (b"<info/>", "expected <networkInfo>"),
        (b"<networkInfo>" + b" " * MAX_BODY_BYTES + b"</networkInfo>", "bytes"),
    ],
    ids=["garbage", "another-document", "oversized"],
)
def test_a_body_that_is_not_the_document_is_refused(body: bytes, named: str) -> None:
    with pytest.raises(SpeakerBodyError, match=named):
        parse_network_info(body)


# --- the reader's sixth GET ---------------------------------------------------------------------


def _reader(
    handle: Callable[[httpx2.Request], httpx2.Response], *, network: bool, clock: ManualMonotonic
) -> HttpSpeakerReader:
    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    reader = NetworkSpeakerReader if network else HttpSpeakerReader
    return reader(client, budget_s=BUDGET_S, clock=clock, now=lambda: WALL)


def _serving(asked: list[str], *, network_info: tuple[int, bytes] | None = None) -> Callable[..., httpx2.Response]:
    def handle(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        asked.append(path)
        if path == "/networkInfo" and network_info is not None:
            return httpx2.Response(network_info[0], content=network_info[1])
        return httpx2.Response(200, content=_body(_BODIES[path]))

    return handle


def _without_the_sixth_get(handle: Callable[[httpx2.Request], httpx2.Response]) -> SpeakerReading:
    return _reader(handle, network=False, clock=ManualMonotonic()).read(DEVICE)


def test_with_network_off_nothing_asks_for_network_info() -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked), network=False, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert reading.network is None
    assert asked == ["/info", "/presets", "/sources", "/now_playing", "/clockTime"]


def test_with_network_on_the_sixth_get_comes_last_and_is_read() -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked), network=True, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert asked[-1] == "/networkInfo"
    assert len(asked) == 6
    assert reading.network == parse_network_info(_body("network_info_wifi.xml"))


@pytest.mark.parametrize(
    "answer",
    [(500, b"<errors/>"), (200, b"garbage, not XML"), (200, b"<info/>"), (404, b"")],
    ids=["server-error", "garbage", "another-document", "not-found"],
)
def test_a_failed_sixth_get_leaves_the_reading_as_the_five_reads_made_it(answer: tuple[int, bytes]) -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked, network_info=answer), network=True, clock=ManualMonotonic()).read(DEVICE)
    assert asked[-1] == "/networkInfo"
    assert reading.reachable
    assert reading.error == ""
    assert reading.network is None
    assert reading == _without_the_sixth_get(_serving([], network_info=answer))


def test_a_refused_connection_on_the_sixth_get_leaves_the_reading_reachable() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/networkInfo":
            raise httpx2.ConnectError("connection refused", request=request)
        return httpx2.Response(200, content=_body(_BODIES[request.url.path]))

    reading = _reader(handle, network=True, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert reading.network is None
    assert reading == _without_the_sixth_get(handle)


def _slow_then_spent(clock: ManualMonotonic, asked: list[str]) -> Callable[[httpx2.Request], httpx2.Response]:
    """Each of the first four answers takes 1 s; the clock's time passes AFTER its body was read.

    The five reads therefore all finish inside the 5 s budget, and the budget is spent only by the
    time the sixth GET would start.
    """

    def body_then_stall(path: str) -> Iterator[bytes]:
        yield _body(_BODIES[path])
        clock.advance(2.0)

    def handle(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        asked.append(path)
        if path == "/clockTime":
            return httpx2.Response(200, content=body_then_stall(path))
        clock.advance(1.0)
        return httpx2.Response(200, content=_body(_BODIES[path]))

    return handle


def test_a_budget_spent_by_slow_earlier_answers_skips_the_sixth_get_and_keeps_the_reading() -> None:
    clock = ManualMonotonic()
    asked: list[str] = []
    reading = _reader(_slow_then_spent(clock, asked), network=True, clock=clock).read(DEVICE)
    assert "/networkInfo" not in asked
    assert clock() >= BUDGET_S
    assert reading.reachable
    assert reading.network is None
    without = _reader(_slow_then_spent(ManualMonotonic(), []), network=False, clock=ManualMonotonic()).read(DEVICE)
    assert reading == without


def test_the_site_reads_network_info_only_while_sampling_is_on() -> None:
    def run(*, enabled: bool) -> list[str]:
        asked: list[str] = []
        opener = site_opener(transport=httpx2.MockTransport(_serving(asked)), clock=FixedClock(WALL))
        settings = WatchdogSettings(service_url="http://192.0.2.10:8000", wifi=WifiSettings(enabled=enabled))
        with opener(settings) as access:
            access.speakers.read(DEVICE)
        return asked

    assert "/networkInfo" not in run(enabled=False)
    assert "/networkInfo" in run(enabled=True)


#: The speaker the fixture's ``/info`` names, listed under its own id and name.
SPEAKER_2 = DeviceRef(ip="192.0.2.11", device_id="F0F000000003", name="Speaker 2")
#: The same speaker as the service lists one it holds no info for: by its address alone.
BY_ADDRESS = DeviceRef(ip="192.0.2.11", device_id="192.0.2.11", name="192.0.2.11")


def _asked_by_site(device: DeviceRef, *, exclude: tuple[str, ...]) -> list[str]:
    asked: list[str] = []
    opener = site_opener(transport=httpx2.MockTransport(_serving(asked)), clock=FixedClock(WALL))
    settings = WatchdogSettings(service_url="http://192.0.2.10:8000", wifi=WifiSettings(enabled=True, exclude=exclude))
    with opener(settings) as access:
        assert access.speakers.read(device).reachable
    return asked


@pytest.mark.parametrize(
    ("device", "excluded"),
    [
        (SPEAKER_2, "Speaker 2"),
        (SPEAKER_2, "F0F000000003"),
        (SPEAKER_2, "f0f000000003"),
        (BY_ADDRESS, "Speaker 2"),
    ],
    ids=["by-name", "by-device-id", "by-device-id-in-lower-case", "listed-by-address-named-by-its-info"],
)
def test_an_excluded_speaker_is_not_asked_for_network_info(device: DeviceRef, excluded: str) -> None:
    # Design 6: the sixth GET skips the speakers on the exclude list, judged on the identity the
    # reading resolves to after /info, by the rule the set itself excludes by.
    assert _asked_by_site(device, exclude=(excluded,)) == [
        "/info",
        "/presets",
        "/sources",
        "/now_playing",
        "/clockTime",
    ]


def test_a_speaker_the_exclude_list_does_not_name_is_asked_for_network_info() -> None:
    assert _asked_by_site(SPEAKER_2, exclude=("Speaker 1", "F0F000000001"))[-1] == "/networkInfo"
