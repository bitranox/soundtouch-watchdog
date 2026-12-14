"""Every read a pass makes is bounded by an overall deadline, not only by httpx's per-read timeout.

httpx's timeout restarts on every byte, so a peer that trickles one byte just inside it holds a
pass for as long as it likes. These tests drive a trickling peer against a manual monotonic clock:
each chunk the peer sends moves the clock on, and each generator is bounded by a chunk count the
code under test does not control, so a missing deadline fails with a count instead of hanging.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.aftertouch.client import AfterTouchClient, ServiceCallLimits
from soundtouch_watchdog.adapters.config.watchdog import Timeouts, WatchdogSettings
from soundtouch_watchdog.adapters.http_body import BodyDeadlineError, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.adapters.memory.site import FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.adapters.stream.prober import HttpStreamProber
from soundtouch_watchdog.application.site import SERVICE_CALLS_BEFORE_SPEAKERS, SERVICE_CALLS_PER_ADDRESS, read_site
from soundtouch_watchdog.domain.errors import ServiceUnavailableError
from soundtouch_watchdog.domain.readings import DeviceRef, StreamVerdict

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import ServiceReader
    from soundtouch_watchdog.domain.readings import BmxService, DeviceListing, StoredRow

LIMITS = Timeouts()

SPEAKER_FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
SERVICE = "http://192.0.2.10:8000"
STREAM = "http://192.0.2.50/live"
# Far more chunks than any budget below allows; reaching the end means no deadline fired.
TRICKLE_CHUNKS = 200


def _trickle(clock: ManualMonotonic, sent: list[int], *, seconds_per_chunk: float = 1.0) -> Iterator[bytes]:
    for _ in range(TRICKLE_CHUNKS):
        clock.advance(seconds_per_chunk)
        sent.append(1)
        yield b"x"


def _client(handle: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handle))


def _speaker_body(path: str) -> bytes:
    names = {
        "/info": "info_st30.xml",
        "/presets": "presets_orion.xml",
        "/sources": "sources_ready.xml",
        "/now_playing": "now_playing_standby.xml",
        "/clockTime": "clock_time_ok.xml",
    }
    return (SPEAKER_FIXTURES / names[path]).read_bytes()


# --- read_capped ------------------------------------------------------------------------------


def test_a_trickling_body_is_refused_at_its_deadline() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []
    client = _client(lambda r: httpx2.Response(200, content=_trickle(clock, sent)))
    deadline = Deadline.after(5.0, clock=clock)
    with client.stream("GET", "http://192.0.2.11:8090/info") as response, pytest.raises(BodyDeadlineError, match="5"):
        read_capped(response, limit=10_000, deadline=deadline)
    assert len(sent) <= 6


def test_an_expired_deadline_refuses_before_the_first_chunk() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []
    deadline = Deadline.after(5.0, clock=clock)
    clock.advance(6.0)
    client = _client(lambda r: httpx2.Response(200, content=_trickle(clock, sent)))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response, pytest.raises(BodyDeadlineError):
        read_capped(response, limit=10_000, deadline=deadline)
    assert sent == []


def test_a_body_inside_its_deadline_is_returned_whole() -> None:
    clock = ManualMonotonic()
    client = _client(lambda r: httpx2.Response(200, content=b"<info/>"))
    with client.stream("GET", "http://192.0.2.11:8090/info") as response:
        assert read_capped(response, limit=100, deadline=Deadline.after(5.0, clock=clock)) == b"<info/>"


# --- one speaker ------------------------------------------------------------------------------


def test_a_trickling_speaker_reads_as_unreachable_at_its_budget() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/presets":
            return httpx2.Response(200, content=_trickle(clock, sent))
        return httpx2.Response(200, content=_speaker_body(request.url.path))

    reading = HttpSpeakerReader(_client(handle), budget_s=5.0, clock=clock).read(DEVICE)
    assert not reading.reachable
    assert "deadline" in reading.error
    assert len(sent) <= 6


def test_the_speaker_budget_spans_all_its_requests_not_each_one() -> None:
    # Every request answers in 2 s, well inside a 5 s budget on its own; the speaker as a whole
    # takes 10 s. A budget per request would call this speaker healthy.
    clock = ManualMonotonic()

    def handle(request: httpx2.Request) -> httpx2.Response:
        clock.advance(2.0)
        return httpx2.Response(200, content=_speaker_body(request.url.path))

    reading = HttpSpeakerReader(_client(handle), budget_s=5.0, clock=clock).read(DEVICE)
    assert not reading.reachable
    assert "deadline" in reading.error


def test_no_request_is_started_once_the_speaker_budget_is_spent() -> None:
    # A request started after the deadline can spend a whole connect timeout on a speaker the
    # pass has already given up on; the read must stop asking, not only stop reading.
    # The time passes AFTER /info's last chunk was checked (when the body ends), so /info reads
    # fine and only a check before the next request can notice the budget is gone.
    clock = ManualMonotonic()
    asked: list[str] = []

    def body_then_stall(path: str) -> Iterator[bytes]:
        yield _speaker_body(path)
        clock.advance(6.0)

    def handle(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        return httpx2.Response(200, content=body_then_stall(request.url.path))

    reading = HttpSpeakerReader(_client(handle), budget_s=5.0, clock=clock).read(DEVICE)
    assert not reading.reachable
    assert asked == ["/info"]
    # Named as the request it stopped BEFORE: /presets was never sent, /info spent the time.
    assert "5 s spent before GET /presets" in reading.error


def test_a_speaker_whose_budget_runs_out_on_its_clock_is_unreachable() -> None:
    # The clock is the last request and the only one allowed to fail quietly (clock_epoch None);
    # a spent budget is not that kind of failure, and the reading must not pass as healthy.
    clock = ManualMonotonic()

    def handle(request: httpx2.Request) -> httpx2.Response:
        clock.advance(10.0 if request.url.path == "/clockTime" else 1.0)
        return httpx2.Response(200, content=_speaker_body(request.url.path))

    reading = HttpSpeakerReader(_client(handle), budget_s=5.0, clock=clock).read(DEVICE)
    assert not reading.reachable
    assert "deadline" in reading.error


def test_a_speaker_inside_its_budget_reads_completely() -> None:
    clock = ManualMonotonic()

    def handle(request: httpx2.Request) -> httpx2.Response:
        clock.advance(1.0)
        return httpx2.Response(200, content=_speaker_body(request.url.path))

    reading = HttpSpeakerReader(_client(handle), budget_s=30.0, clock=clock).read(DEVICE)
    assert reading.reachable
    assert reading.clock_epoch is not None


# --- one service call -------------------------------------------------------------------------


def test_a_trickling_service_call_is_unavailable_at_its_budget() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []
    client = AfterTouchClient(
        _client(lambda r: httpx2.Response(200, content=_trickle(clock, sent))),
        base_url=SERVICE,
        limits=ServiceCallLimits(budget_s=5.0, max_body_bytes=LIMITS.service_max_bytes),
        clock=clock,
    )
    with pytest.raises(ServiceUnavailableError, match="deadline"):
        client.liveness()
    assert len(sent) <= 6


def test_the_service_budget_is_per_call_not_per_client() -> None:
    # Two calls of 3 s each, under a 5 s budget: a budget shared by the client's lifetime would
    # refuse the second.
    clock = ManualMonotonic()

    def handle(request: httpx2.Request) -> httpx2.Response:
        clock.advance(3.0)
        return httpx2.Response(200, content=b'{"status":"up","version":"0.0.1"}')

    client = AfterTouchClient(
        _client(handle),
        base_url=SERVICE,
        limits=ServiceCallLimits(budget_s=5.0, max_body_bytes=LIMITS.service_max_bytes),
        clock=clock,
    )
    client.liveness()
    client.liveness()


# --- one stream probe -------------------------------------------------------------------------


def test_the_stream_probe_stops_at_its_budget() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=_trickle(clock, sent))

    prober = HttpStreamProber(
        _client(handle), max_bytes=1_000_000, budget_s=5.0, clock=clock, max_redirects=LIMITS.stream_max_redirects
    )
    assert prober.probe(STREAM).verdict is StreamVerdict.AUDIO
    assert len(sent) <= 6


def test_one_budget_spans_the_whole_probe_including_its_playlist() -> None:
    # The playlist answer costs 4 s of a 5 s budget; the stream it names gets what is left, not
    # a fresh budget of its own.
    clock = ManualMonotonic()
    sent: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/list.m3u":
            clock.advance(4.0)
            return httpx2.Response(200, headers={"content-type": "audio/x-mpegurl"}, content=f"{STREAM}\n".encode())
        return httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=_trickle(clock, sent))

    probe = HttpStreamProber(
        _client(handle), max_bytes=1_000_000, budget_s=5.0, clock=clock, max_redirects=LIMITS.stream_max_redirects
    ).probe("http://192.0.2.50/list.m3u")
    assert probe.resolved_to == STREAM
    assert len(sent) <= 2


def test_a_redirect_is_followed_without_reading_its_body() -> None:
    # httpx's own redirect following reads every 3xx body whole, with no deadline and no cap.
    clock = ManualMonotonic()
    sent: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/moved":
            return httpx2.Response(302, headers={"location": "/live"}, content=_trickle(clock, sent))
        return httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=b"\xff\xfb" * 100)

    probe = HttpStreamProber(
        _client(handle),
        max_bytes=LIMITS.stream_max_bytes,
        budget_s=5.0,
        clock=clock,
        max_redirects=LIMITS.stream_max_redirects,
    ).probe("http://192.0.2.50/moved")
    assert probe.verdict is StreamVerdict.AUDIO
    assert sent == []


def test_a_redirect_loop_is_dead_after_a_few_hops() -> None:
    asked: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        return httpx2.Response(302, headers={"location": "/loop"})

    probe = HttpStreamProber(
        _client(handle),
        max_bytes=LIMITS.stream_max_bytes,
        budget_s=5.0,
        clock=ManualMonotonic(),
        max_redirects=LIMITS.stream_max_redirects,
    ).probe("http://192.0.2.50/loop")
    assert probe.verdict is StreamVerdict.DEAD
    assert 1 < len(asked) <= 6


@pytest.mark.parametrize("max_redirects", [0, 2])
def test_a_redirect_chain_follows_exactly_the_configured_number_of_hops(max_redirects: int) -> None:
    asked: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        return httpx2.Response(302, headers={"location": "/loop"})

    probe = HttpStreamProber(
        _client(handle),
        max_bytes=LIMITS.stream_max_bytes,
        max_redirects=max_redirects,
        budget_s=5.0,
        clock=ManualMonotonic(),
    ).probe("http://192.0.2.50/loop")
    assert probe.verdict is StreamVerdict.DEAD
    assert len(asked) == max_redirects + 1


def test_the_site_reads_with_the_configured_redirect_and_body_limits() -> None:
    # Through the production open_site: the settings, not the adapters' own numbers, decide.
    streamed: list[str] = []
    devices = (Path(__file__).parent / "fixtures" / "service" / "control_devices_home.json").read_bytes()

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "192.0.2.50":
            streamed.append(request.url.path)
            return httpx2.Response(302, headers={"location": "/loop"})
        return httpx2.Response(200, content=devices + b" " * 70_000)

    timeouts = {"stream_max_redirects": 1, "service_max_bytes": 65_536}
    settings = WatchdogSettings.model_validate({"service_url": SERVICE, "timeouts": timeouts})
    with site_opener(transport=httpx2.MockTransport(handle), clock=FixedClock(0))(settings) as access:
        assert access.prober.probe("http://192.0.2.50/loop").verdict is StreamVerdict.DEAD
        with pytest.raises(ServiceUnavailableError, match="bytes"):
            access.service.devices()
    assert len(streamed) == 2


def test_a_redirect_chain_stops_when_the_budget_is_spent() -> None:
    clock = ManualMonotonic()
    asked: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.path)
        clock.advance(3.0)
        return httpx2.Response(302, headers={"location": f"/hop{len(asked)}"})

    probe = HttpStreamProber(
        _client(handle),
        max_bytes=LIMITS.stream_max_bytes,
        budget_s=5.0,
        clock=clock,
        max_redirects=LIMITS.stream_max_redirects,
    ).probe("http://192.0.2.50/hop0")
    assert probe.verdict is StreamVerdict.DEAD
    assert len(asked) == 2


# --- a body the watchdog cannot bound is never decoded ----------------------------------------


def _gzip_idle_flushes(sent: list[int]) -> Iterator[bytes]:
    # A gzip header, then empty non-final stored blocks: what zlib's Z_SYNC_FLUSH emits. Each
    # decodes to nothing, so a loop over DECODED chunks never runs its body, deadline or cap.
    yield b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03"
    for _ in range(TRICKLE_CHUNKS):
        sent.append(1)
        yield b"\x00\x00\x00\xff\xff"


def test_an_encoded_body_is_refused_before_it_is_read() -> None:
    sent: list[int] = []
    client = _client(
        lambda r: httpx2.Response(200, headers={"content-encoding": "gzip"}, content=_gzip_idle_flushes(sent))
    )
    with client.stream("GET", "http://192.0.2.11:8090/info") as response, pytest.raises(BodyRefusedError, match="gzip"):
        read_capped(response, limit=10_000, deadline=Deadline.after(5.0, clock=ManualMonotonic()))
    assert sent == []


def test_a_speaker_answering_encoded_reads_as_unreachable() -> None:
    sent: list[int] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-encoding": "gzip"}, content=_gzip_idle_flushes(sent))

    reading = HttpSpeakerReader(_client(handle), budget_s=5.0, clock=ManualMonotonic()).read(DEVICE)
    assert not reading.reachable
    assert "gzip" in reading.error
    assert sent == []


def test_every_adapter_asks_for_an_unencoded_body() -> None:
    encodings: dict[int | None, set[str]] = {}

    def handle(request: httpx2.Request) -> httpx2.Response:
        encodings.setdefault(request.url.port, set()).add(request.headers.get("accept-encoding", ""))
        return httpx2.Response(503)

    opener = site_opener(transport=httpx2.MockTransport(handle), monotonic=ManualMonotonic())
    with opener(_settings()) as site:
        site.speakers.read(DEVICE)
        with pytest.raises(ServiceUnavailableError):
            site.service.liveness()
        site.prober.probe(STREAM)
    assert encodings == {8090: {"identity"}, 8000: {"identity"}, None: {"identity"}}


# --- the budgets come from settings -----------------------------------------------------------


def _settings(**budgets: float) -> WatchdogSettings:
    return WatchdogSettings(service_url=SERVICE, timeouts=Timeouts.model_validate(budgets))


def test_the_budgets_default_to_bounded_values() -> None:
    timeouts = Timeouts()
    assert timeouts.speaker_budget_s == 30.0
    assert timeouts.service_call_budget_s == 30.0
    assert timeouts.stream_budget_s == 15.0


@pytest.mark.parametrize("field", ["speaker_budget_s", "service_call_budget_s", "stream_budget_s"])
@pytest.mark.parametrize("value", [0.0, -1.0, 100_000.0])
def test_a_budget_outside_its_range_is_refused(field: str, value: float) -> None:
    # Assert the BOUND was violated: extra="forbid" also refuses an unknown field by name, so a
    # match on the name alone passes before the field exists.
    with pytest.raises(ValidationError) as caught:
        Timeouts.model_validate({field: value})
    assert [(e["loc"], e["type"]) for e in caught.value.errors()] in (
        [((field,), "greater_than")],
        [((field,), "less_than_equal")],
    )


def test_site_opener_gives_each_adapter_its_budget_from_settings() -> None:
    clock = ManualMonotonic()
    sent: dict[str, list[int]] = {"speaker": [], "service": [], "stream": []}

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.port == 8090:
            return httpx2.Response(200, content=_trickle(clock, sent["speaker"]))
        if request.url.port == 8000:
            return httpx2.Response(200, content=_trickle(clock, sent["service"]))
        return httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=_trickle(clock, sent["stream"]))

    opener = site_opener(transport=httpx2.MockTransport(handle), monotonic=clock)
    settings = _settings(speaker_budget_s=3.0, service_call_budget_s=5.0, stream_budget_s=7.0)
    with opener(settings) as site:
        assert not site.speakers.read(DEVICE).reachable
        with pytest.raises(ServiceUnavailableError):
            site.service.liveness()
        site.prober.probe(STREAM)
    # Each adapter stopped at its OWN budget, one chunk past it at most: 3, 5 and 7 seconds.
    assert [len(sent[k]) for k in ("speaker", "service", "stream")] == [4, 6, 8]


def test_a_speaker_read_at_its_last_known_address_has_the_same_budget() -> None:
    # Decision 1: a speaker the list no longer names is read at its last-known-good's address,
    # through the same reader, so a trickling box there cannot hold the pass either.
    clock = ManualMonotonic()
    sent: list[int] = []
    service = Path(__file__).parent / "fixtures" / "service"

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.port == 8090:
            return httpx2.Response(200, content=_trickle(clock, sent))
        if request.url.path == "/health":
            return httpx2.Response(200, content=(service / "health.json").read_bytes())
        if request.url.path == "/api/setup/version":
            return httpx2.Response(200, content=(service / "version.json").read_bytes())
        return httpx2.Response(200, content=b'{"success":true,"data":{}}')

    opener = site_opener(transport=httpx2.MockTransport(handle), monotonic=clock)
    with opener(_settings(speaker_budget_s=3.0)) as access:
        site = read_site(access, max_parallel=2, probe_stations=False, fallback_devices=(DEVICE,))
    assert site.read_at_last_known_address == (DEVICE.device_id,)
    assert [(r.device, r.reachable) for r in site.speakers] == [(DEVICE, False)]
    assert "deadline" in site.speakers[0].error
    assert len(sent) == 4


class _CountingService:
    """A ServiceReader that names every call it passes on, in order."""

    def __init__(self, inner: ServiceReader) -> None:
        self._inner = inner
        self.calls: list[str] = []

    @property
    def base_url(self) -> str:
        return self._inner.base_url

    def liveness(self) -> None:
        self.calls.append("liveness")
        self._inner.liveness()

    def version(self) -> str:
        self.calls.append("version")
        return self._inner.version()

    def registry(self) -> tuple[BmxService, ...] | None:
        self.calls.append("registry")
        return self._inner.registry()

    def devices(self) -> DeviceListing:
        self.calls.append("devices")
        return self._inner.devices()

    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None:
        self.calls.append("stored_rows")
        return self._inner.stored_rows(ip)


def test_the_service_calls_the_pass_deadline_is_sized_from_are_the_calls_a_read_makes(home_site: FakeSite) -> None:
    # The settings refuse a deadline one slow pass can outlast, counting these calls; a read that
    # grew a call the count does not know would be ended by the deadline it was meant to fit.
    opener = site_opener(transport=home_site.transport(), clock=FixedClock(1_790_519_120))
    with opener(WatchdogSettings(service_url=SERVICE)) as access:
        counting = _CountingService(access.service)
        read_site(replace(access, service=counting), max_parallel=8, probe_stations=True)
    addresses = len(home_site.speakers)
    assert addresses == 2
    before = counting.calls[:SERVICE_CALLS_BEFORE_SPEAKERS]
    assert "stored_rows" not in before
    assert counting.calls[SERVICE_CALLS_BEFORE_SPEAKERS:] == ["stored_rows"] * (SERVICE_CALLS_PER_ADDRESS * addresses)
