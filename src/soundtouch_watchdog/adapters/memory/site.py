"""An in-process AfterTouch service and speakers, served over httpx2.MockTransport.

Test support that lives in ``src`` by ADR 0001. It serves the captured bodies through the real
HTTP adapters, so an end-to-end test exercises parsing, error mapping and the use case together.
Every request is recorded in ``requests`` as ``"GET http://host:port/path"``.

A speaker takes a POWER key at ``POST /key`` (recorded in ``FakeSite.keys``) and can be scripted
to answer ``/now_playing`` differently read after read, and once a press and its release were both
taken. It takes a preset at ``POST /storePreset`` (recorded in ``FakeSite.stored_presets``), and a
script says what every speaker and the service's copies hold once it did.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx2

from ..speaker.parse import SpeakerBodyError, parse_info
from ..speaker.reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "FakeClock",
    "FakeSite",
    "FakeSpeaker",
    "FakeStream",
    "FixedClock",
    "ManualMonotonic",
    "RequestClock",
    "TickingClock",
]

_SPEAKER_PATHS = {
    "/info": "info",
    "/presets": "presets",
    "/sources": "sources",
    "/clockTime": "clock_time",
    "/networkInfo": "network_info",
}


class FakeSpeaker:
    """One speaker's bodies. Set ``reachable = False`` to make every request to it refuse.

    ``network_info`` is the ``/networkInfo`` body; ``None`` (the default) answers that path 404.

    ``now_playing_next`` holds ``(status, body)`` answers ``/now_playing`` gives first, one per
    read, before it falls back to ``now_playing``; ``after_press`` is the answer it gives from then
    on once a POWER press and its release were both taken (``None`` leaves it unchanged).
    """

    def __init__(
        self,
        *,
        device_id: str,
        name: str,
        info: bytes,
        presets: bytes,
        sources: bytes,
        now_playing: bytes,
        clock_time: bytes,
        now_playing_status: int = 200,
        reachable: bool = True,
    ) -> None:
        """Hold the bodies each endpoint answers with."""
        self.device_id = device_id
        self.name = name
        self.info = info
        self.presets = presets
        self.sources = sources
        self.now_playing = now_playing
        self.clock_time = clock_time
        self.now_playing_status = now_playing_status
        self.reachable = reachable
        self.now_playing_next: list[tuple[int, bytes]] = []
        self.after_press: tuple[int, bytes] | None = None
        self.network_info: bytes | None = None


class FakeStream:
    """What one stream URL answers."""

    def __init__(self, status: int, content_type: str, body: bytes) -> None:
        """Hold the answer."""
        self.status = status
        self.content_type = content_type
        self.body = body


class FixedClock:
    """A clock that says one time."""

    def __init__(self, now: int) -> None:
        """Keep the time."""
        self._now = now

    def now(self) -> int:
        """The fixed time."""
        return self._now


class FakeClock:
    """A wall clock that moves only when a test (or a test double waiting on it) moves it.

    It also keeps the time that passed: :meth:`advance` moves both readings, :meth:`step` the wall
    clock alone, as an NTP step or a resumed host does.
    """

    def __init__(self, now: int) -> None:
        """Start at ``now`` epoch seconds, no time passed yet."""
        self._now = now
        self._passed = 0

    def now(self) -> int:
        """The current time."""
        return self._now

    def monotonic(self) -> float:
        """The seconds that passed since the start: every :meth:`advance`, no :meth:`step`."""
        return float(self._passed)

    def advance(self, seconds: float) -> None:
        """Let whole seconds pass (a fraction is dropped, as the Clock port does)."""
        self._now += int(seconds)
        self._passed += int(seconds)

    def step(self, seconds: int) -> None:
        """Step the wall clock by ``seconds`` (back for a negative value) while no time passes."""
        self._now += seconds


class RequestClock:
    """A wall clock one second further for every request ``site`` has answered.

    A time read before a call to the site and one read after it differ, so a test can tell
    which side of a read or a write a time was taken on.
    """

    def __init__(self, site: FakeSite, start: int) -> None:
        """Start at ``start`` epoch seconds, before the site's first request."""
        self._site = site
        self._start = start
        self._moved = 0

    def now(self) -> int:
        """``start`` plus the requests answered so far, plus every :meth:`advance`."""
        return self._start + len(self._site.requests) + self._moved

    def advance(self, seconds: float) -> None:
        """Move the clock forward by whole seconds besides the requests, as :meth:`FakeClock.advance` does."""
        self._moved += int(seconds)


class TickingClock:
    """A wall clock one second further every time it is read.

    Two readings never agree, so a test can tell how often, and in which order, a time was taken.
    """

    def __init__(self, start: int) -> None:
        """The first reading is ``start`` epoch seconds."""
        self._next = start
        self.readings: list[int] = []

    def now(self) -> int:
        """The next second, recorded in ``readings``."""
        reading = self._next
        self._next += 1
        self.readings.append(reading)
        return reading


class ManualMonotonic:
    """A monotonic clock that moves only when a test moves it; stands in for ``time.monotonic``."""

    def __init__(self, start: float = 0.0) -> None:
        """Start at ``start`` seconds."""
        self._now = start

    def __call__(self) -> float:
        """The current reading."""
        return self._now

    def advance(self, seconds: float) -> None:
        """Move the clock forward."""
        self._now += seconds


@dataclass(slots=True)
class _KeyScript:
    """What a speaker answers a key press and its release; ``None`` refuses the connection."""

    press: int | None = 200
    release: int | None = 200


_KEY_BODY = re.compile(r'<key state="(press|release)" sender="[^"]*">([A-Z_]+)</key>')
_PRESET_ID = re.compile(r'<preset id="([0-9]+)">')


@dataclass(frozen=True, slots=True)
class _StoreScript:
    """What a store on one speaker does: the status it answers, and what every speaker and copy then holds."""

    status: int | None
    presets: dict[str, bytes] = field(default_factory=dict[str, bytes])
    stored: dict[str, bytes] = field(default_factory=dict[str, bytes])
    body: bytes = b""


@dataclass(frozen=True, slots=True)
class _AdoptScript:
    """What an adopt for one speaker does: the status it answers, and the copies the service then keeps."""

    status: int
    then: dict[str, bytes] = field(default_factory=dict[str, bytes])


class FakeSite:
    """The service at ``service_base`` plus speakers on port 8090 of their own IPs."""

    def __init__(self, service_base: str = "http://192.0.2.10:8000") -> None:
        """Start with a healthy, empty service.

        ``request_auth`` records the ``Authorization`` header (or None) alongside the path of
        every request, so a test can assert which endpoints actually carried admin credentials.
        ``devices_body`` overrides the computed device list when set, for a test that needs a
        raw ``/api/control/devices`` body ``add_speaker`` cannot express (a malformed key, a
        ``success: false`` answer). ``registry`` is the BMX registry body, one advertising the
        service's own host by default; ``None`` makes that endpoint answer 404.
        """
        self.service_base = service_base.rstrip("/")
        self.service_up = True
        self.health = b'{"status":"up","version":"0.0.1"}'
        self.version = b'{"version":"v0.137.1"}'
        self.version_status = 200
        self.stored: dict[str, bytes] = {}
        self.speakers: dict[str, FakeSpeaker] = {}
        self.streams: dict[str, FakeStream] = {}
        self.requests: list[str] = []
        self.request_auth: list[tuple[str, str | None]] = []
        self.devices_body: bytes | None = None
        self.registry: bytes | None = _registry_body(self.service_base)
        self.adopted: list[tuple[str, int]] = []
        self._adopts: dict[str, _AdoptScript] = {}
        self.keys: list[tuple[str, str, str]] = []
        self._keys: dict[str, _KeyScript] = {}
        self.stored_presets: list[tuple[str, int]] = []
        self.store_bodies: list[bytes] = []
        self._stores: dict[str, _StoreScript] = {}

    def adopt(self, ip: str, *, then: Mapping[str, bytes] | None = None, status: int = 200) -> None:
        """Script what an adopt for the speaker at ``ip`` does; one never scripted answers 404.

        Every adopt is recorded in ``adopted`` as ``(ip, slot)``, beside the request in ``requests``.

        Args:
            ip: The speaker whose preset the adopt names.
            then: The stored copies (by speaker IP) the service keeps once it answered 200; the
                adopt is taken and ignored when ``None``.
            status: What the service answers; nothing is kept unless it is 200.
        """
        self._adopts[ip] = _AdoptScript(status=status, then=dict(then or {}))

    def key_answers(self, ip: str, *, press: int | None = 200, release: int | None = 200) -> None:
        """Script what the speaker at ``ip`` answers a key press and its release.

        Every key request that reaches a speaker is recorded in ``keys`` as ``(ip, state, key)``;
        one refused (``None``) is not, since nothing reached the speaker. Unscripted, both are
        answered 200.

        Args:
            ip: The speaker.
            press: The status a press is answered with; ``None`` refuses the connection.
            release: The status a release is answered with; ``None`` refuses the connection.
        """
        self._keys[ip] = _KeyScript(press=press, release=release)

    def store_answers(
        self,
        ip: str,
        *,
        status: int | None = 200,
        presets: Mapping[str, bytes] | None = None,
        stored: Mapping[str, bytes] | None = None,
        body: bytes = b"",
    ) -> None:
        """Script what the speaker at ``ip`` does with a ``storePreset``; unscripted, it answers 200 and keeps nothing.

        Every store that reaches a speaker is recorded in ``stored_presets`` as ``(ip, slot)`` and
        its body in ``store_bodies``; one refused (``None``) is not, since nothing reached it.

        Args:
            ip: The speaker the store is sent to.
            status: What the speaker answers; ``None`` refuses the connection.
            presets: The ``/presets`` bodies (by speaker IP) the speakers hold once it answered 200:
                the account's share, which carries the preset to every speaker.
            stored: The stored copies (by speaker IP) the service keeps once it answered 200.
            body: The body the speaker answers with, an ``<errors>`` document included.
        """
        self._stores[ip] = _StoreScript(
            status=status, presets=dict(presets or {}), stored=dict(stored or {}), body=body
        )

    def add_speaker(self, ip: str, speaker: FakeSpeaker) -> None:
        """Register a speaker; it appears in the player's device list under its IP.

        Raises:
            ValueError: The speaker's ``/info`` body names another device id than it is listed
                under. A real speaker's listing and its own ``/info`` agree; a fake that does not
                reads as another box answering at that address. A body that does not parse is
                accepted, for a test that serves a broken ``/info`` on purpose.
        """
        try:
            own_id = parse_info(speaker.info).device_id
        except SpeakerBodyError:
            own_id = ""
        if own_id and own_id != speaker.device_id:
            raise ValueError(f"fake speaker {speaker.device_id} serves an /info naming {own_id}")
        self.speakers[ip] = speaker

    def list_devices(self, entries: dict[str, dict[str, object]]) -> None:
        """Serve ``entries`` as the device list's ``data`` (IP to entry), exactly as given.

        For a list ``add_speaker`` cannot express, such as an entry named only by its address
        (``{}``) or one naming another speaker than the box at that address.
        """
        self.devices_body = json.dumps({"success": True, "data": entries}).encode()

    def list_only(self, *ips: str) -> None:
        """List only the speakers at ``ips``, as the service would once it dropped the others.

        The speakers not listed still answer at their addresses.
        """
        self.devices_body = self._device_list(ips)

    def another_box_at(self, ip: str, *, device_id: str, name: str, account: str, presets: bytes | None = None) -> None:
        """Let another box answer at ``ip`` (the address passed to it by DHCP).

        It reports ``device_id``, ``name`` and ``account`` from ``/info`` and otherwise serves the
        replaced speaker's bodies, its presets too unless ``presets`` is given.
        """
        replaced = self.speakers[ip]
        info = (
            f'<?xml version="1.0"?><info deviceID="{device_id}"><name>{name}</name>'
            f"<margeAccountUUID>{account}</margeAccountUUID><margeURL>{self.service_base}</margeURL></info>"
        )
        self.add_speaker(
            ip,
            FakeSpeaker(
                device_id=device_id,
                name=name,
                info=info.encode(),
                presets=replaced.presets if presets is None else presets,
                sources=replaced.sources,
                now_playing=replaced.now_playing,
                clock_time=replaced.clock_time,
            ),
        )

    def transport(self) -> httpx2.MockTransport:
        """The transport to give every httpx2 client of a pass."""
        return httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.requests.append(f"{request.method} {url}")
        self.request_auth.append((request.url.path, request.headers.get("authorization")))
        if url.startswith(self.service_base + "/"):
            return self._service(request)
        if request.url.port == SPEAKER_PORT:
            return self._speaker(request)
        stream = self.streams.get(url)
        if stream is None:
            raise httpx2.ConnectError("no such stream", request=request)
        return httpx2.Response(stream.status, headers={"content-type": stream.content_type}, content=stream.body)

    def _service(self, request: httpx2.Request) -> httpx2.Response:
        if not self.service_up:
            raise httpx2.ConnectError("connection refused", request=request)
        path = request.url.path
        if path == "/health":
            return httpx2.Response(200, content=self.health)
        if path == "/api/setup/version":
            return httpx2.Response(self.version_status, content=self.version)
        if path == "/bmx/registry/v1/services":
            return self._registry_answer()
        if path.rstrip("/") == "/api/control/devices":
            body = self.devices_body if self.devices_body is not None else self._device_list()
            return httpx2.Response(200, content=body)
        return self._device(request, path)

    def _device(self, request: httpx2.Request, path: str) -> httpx2.Response:
        if request.method == "POST" and path.endswith("/stored-presets/adopt"):
            return self._adopt(
                request, path.removeprefix("/api/control/devices/").removesuffix("/stored-presets/adopt")
            )
        ip = path.removeprefix("/api/control/devices/").removesuffix("/stored-presets/")
        if path.endswith("/stored-presets/") and ip in self.stored:
            return httpx2.Response(200, content=self.stored[ip])
        return httpx2.Response(404, content=b'{"success":false,"error":"Device not found"}')

    def _adopt(self, request: httpx2.Request, ip: str) -> httpx2.Response:
        self.adopted.append((ip, int(json.loads(request.content)["slot"])))
        script = self._adopts.get(ip)
        if script is None:
            return httpx2.Response(404, content=b'{"success":false,"error":"Device not found"}')
        if script.status != 200:  # noqa: PLR2004 - HTTP OK, the one answer that keeps anything
            return httpx2.Response(script.status, content=b'{"success":false,"error":"not adopted"}')
        self.stored.update(script.then)
        return httpx2.Response(200, content=self.stored.get(ip, b'{"success":true,"data":{"available":false}}'))

    def _registry_answer(self) -> httpx2.Response:
        if self.registry is None:
            return httpx2.Response(404, content=b"404 page not found")
        return httpx2.Response(200, content=self.registry)

    def _speaker(self, request: httpx2.Request) -> httpx2.Response:
        speaker = self.speakers.get(request.url.host)
        if speaker is None or not speaker.reachable:
            raise httpx2.ConnectError("connection refused", request=request)
        if request.url.path == "/now_playing":
            if speaker.now_playing_next:
                status, body = speaker.now_playing_next.pop(0)
                return httpx2.Response(status, content=body)
            return httpx2.Response(speaker.now_playing_status, content=speaker.now_playing)
        if request.method == "POST" and request.url.path == "/key":
            return self._key(request, speaker)
        if request.method == "POST" and request.url.path == "/storePreset":
            return self._store(request)
        return _get(speaker, request.url.path)

    def _key(self, request: httpx2.Request, speaker: FakeSpeaker) -> httpx2.Response:
        ip = request.url.host
        matched = _KEY_BODY.fullmatch(request.content.decode())
        if matched is None:
            return httpx2.Response(400)
        state, key = matched.groups()
        script = self._keys.get(ip, _KeyScript())
        status = script.press if state == "press" else script.release
        if status is None:
            raise httpx2.ConnectError("connection refused", request=request)
        self.keys.append((ip, state, key))
        # The firmware acts on the pair: a release wakes the box only after a press it took.
        taken = script.press == 200 and status == 200  # noqa: PLR2004 - HTTP OK
        if state == "release" and taken and speaker.after_press is not None:
            speaker.now_playing_status, speaker.now_playing = speaker.after_press
        return httpx2.Response(status)

    def _store(self, request: httpx2.Request) -> httpx2.Response:
        ip = request.url.host
        matched = _PRESET_ID.match(request.content.decode())
        if matched is None:
            return httpx2.Response(400)
        script = self._stores.get(ip, _StoreScript(status=200))
        if script.status is None:
            raise httpx2.ConnectError("connection refused", request=request)
        self.stored_presets.append((ip, int(matched.group(1))))
        self.store_bodies.append(request.content)
        if script.status == 200:  # noqa: PLR2004 - HTTP OK, the one answer that keeps anything
            for at, body in script.presets.items():
                self.speakers[at].presets = body
            self.stored.update(script.stored)
        return httpx2.Response(script.status, content=script.body)

    def _device_list(self, ips: tuple[str, ...] | None = None) -> bytes:
        listed = self.speakers.items() if ips is None else ((ip, self.speakers[ip]) for ip in ips)
        data = {ip: {"info": {"device_id": s.device_id, "name": s.name}} for ip, s in listed}
        return json.dumps({"success": True, "data": data}).encode()


def _get(speaker: FakeSpeaker, path: str) -> httpx2.Response:
    # A path the speaker holds no body for answers 404, as a real speaker's unknown path does.
    attribute = _SPEAKER_PATHS.get(path)
    body: bytes | None = None if attribute is None else getattr(speaker, attribute)
    return httpx2.Response(404) if body is None else httpx2.Response(200, content=body)


def _registry_body(service_base: str) -> bytes:
    """A BMX registry advertising the service's own host, as a correctly configured one does."""
    services = [
        {"id": {"name": "TUNEIN"}, "baseUrl": f"{service_base}/bmx/tunein"},
        {"id": {"name": "LOCAL_INTERNET_RADIO"}, "baseUrl": f"{service_base}/core02/svc-bmx-adapter-orion/prod/orion"},
    ]
    return json.dumps({"bmx_services": services}).encode()
