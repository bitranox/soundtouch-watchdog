"""What ``serve`` puts on the status board, driven through the real loop on a fake site."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

import httpx2
import pytest
from api_world import SPEAKER_A, SPEAKER_B, STATUS, Board, answers
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    MessagesSettings,
    StateSettings,
    Thresholds,
    WatchdogSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeStream, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.live_status import (
    FINDINGS_SHOWN,
    NAME_CHARS,
    PRESETS_SHOWN,
    TEXT_CHARS,
    LiveStatus,
    LiveView,
    Standing,
    StatusBoard,
    WhoKnows,
)
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses, StoredState
from soundtouch_watchdog.application.watch_pass import PassKind
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, LatchReason, RepairLatch, RepairResult
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.digest import VersionChange
from soundtouch_watchdog.domain.findings import FindingKind, station_subject
from soundtouch_watchdog.domain.locations import orion_location
from soundtouch_watchdog.domain.readings import ServiceStatus
from soundtouch_watchdog.domain.text import cut_at_url
from soundtouch_watchdog.domain.wedge_repair import WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from soundtouch_watchdog.application.site import SiteAccess

NOW = 1_790_519_120
SITE_S = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"
FIXTURES = Path(__file__).parent / "fixtures"
NO_START = every_message({"email": {"start": False}, "ntfy": {"start": False}})


@dataclass
class Rig:
    """One serve loop's world, and the board it writes on."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore
    board: StatusBoard = field(default_factory=StatusBoard)

    def loop(
        self, *notifiers: SpyNotifier, open_site: Callable[[], AbstractContextManager[SiteAccess]] | None = None
    ) -> ServeLoop:
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=open_site if open_site is not None else lambda: opener(self.settings),
            store=self.store,
            notifiers=notifiers,
            clock=self.clock,
            board=self.board,
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        config = serve_config(self.settings, notifiers=[notifier.name for notifier in notifiers])
        return ServeLoop(ports, config, seams=ServeSeams(deadline=deadline))

    def run(self, *notifiers: SpyNotifier, passes: int = 1) -> LiveStatus:
        self.loop(*notifiers).run(ClockedStop(self.clock, waits=passes - 1))
        return self.shown()

    def shown(self) -> LiveStatus:
        status = self.board.view.status
        assert status is not None
        return status

    def heard_through(self, act: Callable[[], None]) -> Callable[[], AbstractContextManager[SiteAccess]]:
        """The same site, with ``act`` before the answer to every request."""
        inner = self.site.transport()

        def handle(request: httpx2.Request) -> httpx2.Response:
            act()
            return inner.handle_request(request)

        opener = site_opener(transport=httpx2.MockTransport(handle), clock=self.clock)
        return lambda: opener(self.settings)

    def save(self, change: Callable[[StoredState], StoredState]) -> None:
        with self.store.lock():
            self.store.save(change(self.store.load()))


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _rig(site: FakeSite, tmp_path: Path, *, hold_s: int = 0, messages: MessagesSettings = NO_START) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        # The fixtures' clocks are one captured instant.
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=300),
        thresholds=Thresholds(service_down=2),
        alerts=AlertSettings(site="home", confirm_hold_s=hold_s, min_interval_s=0),
        messages=messages,
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    clock = FakeClock(NOW)
    for stream in _streams(site, settings):
        site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    return Rig(site=site, settings=settings, clock=clock, store=store)


def _streams(site: FakeSite, settings: WatchdogSettings) -> set[str]:
    with site_opener(transport=site.transport(), clock=FakeClock(NOW))(settings) as access:
        return {
            preset.stream
            for device in access.service.devices().devices
            for preset in access.speakers.read(device).presets
            if preset.stream
        }


def _standing(status: LiveStatus, kind: FindingKind) -> Standing | None:
    return next((each.standing for each in status.findings if each.kind is kind), None)


def test_there_is_nothing_to_show_before_the_first_pass() -> None:
    view = StatusBoard().view
    assert view.status is None
    assert view.failing == FailingPasses()


def test_a_completed_pass_shows_the_site_and_every_speaker(home_site: FakeSite, tmp_path: Path) -> None:
    status = _rig(home_site, tmp_path).run(SpyNotifier("ntfy"))
    assert (status.site, status.pass_kind, status.pass_at, status.site_pass_s) == ("home", PassKind.STATION, NOW, 600)
    assert (status.service.status, status.service.version) == (ServiceStatus.UP, "v0.137.1")
    assert [(each.name, each.device_id, each.reachable) for each in status.speakers] == [
        ("Speaker 1", ONE, True),
        ("Speaker 2", TWO, True),
    ]
    first = status.speakers[0]
    assert first.known_by is WhoKnows.BOTH
    assert first.presets_read
    assert first.presets is not None
    assert [preset.slot for preset in first.presets] == [1, 2, 3, 4, 5, 6]
    assert all(preset.name for preset in first.presets)
    assert first.read_at == NOW
    # The recorded clock reads 1790519117, three seconds before this pass.
    assert first.clock_offset_s == -3
    assert first.repairs == ()


def test_a_reported_fault_reads_reported_on_the_pass_that_reported_it(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    home_site.service_up = False
    first = rig.run(SpyNotifier("ntfy"))
    assert _standing(first, FindingKind.SERVICE_DOWN) is Standing.WATCHED
    ntfy = SpyNotifier("ntfy")
    second = rig.run(ntfy)
    assert [message.urgent for message in ntfy.sent] == [True]
    fault = next(each for each in second.findings if each.kind is FindingKind.SERVICE_DOWN)
    assert fault.standing is Standing.REPORTED
    assert fault.since == NOW
    assert fault.fix == FindingKind.SERVICE_DOWN.fix
    assert second.service.status is ServiceStatus.DOWN


def test_an_alert_no_notifier_took_is_owed(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    home_site.service_up = False
    status = rig.run(SpyNotifier("ntfy", fails_with="refused"), passes=2)
    assert _standing(status, FindingKind.SERVICE_DOWN) is Standing.OWED


def test_an_alert_held_for_a_second_look_is_being_confirmed(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, hold_s=300)
    home_site.service_up = False
    status = rig.run(SpyNotifier("ntfy"), passes=2)
    assert _standing(status, FindingKind.SERVICE_DOWN) is Standing.CONFIRMING


def test_a_kind_nobody_is_sent_is_named_and_its_fault_still_shows(home_site: FakeSite, tmp_path: Path) -> None:
    muted = every_message(
        {"email": {"muted_kinds": ["service-down"]}, "ntfy": {"start": False, "muted_kinds": ["service-down"]}}
    )
    rig = _rig(home_site, tmp_path, messages=muted)
    home_site.service_up = False
    status = rig.run(SpyNotifier("ntfy"), passes=3)
    assert _standing(status, FindingKind.SERVICE_DOWN) is Standing.NOT_SENT
    assert status.messages.not_sent == (FindingKind.SERVICE_DOWN,)
    assert not status.messages.silent


@pytest.mark.parametrize(
    ("part", "off"),
    [
        ("alerts", (True, False, False)),
        ("failing_passes", (False, True, False)),
        ("corrupt_state", (False, False, True)),
        ("repairs", (False, False, False)),
    ],
)
def test_what_nobody_is_told_is_said_for_alerts_own_trouble_and_damaged_data_each(
    home_site: FakeSite, tmp_path: Path, part: str, off: tuple[bool, bool, bool]
) -> None:
    nobody = every_message({"email": {part: False}, "ntfy": {part: False}})
    messages = _rig(home_site, tmp_path, messages=nobody).run(SpyNotifier("email"), SpyNotifier("ntfy")).messages
    assert (messages.alerts_off, messages.failing_passes_off, messages.damaged_data_off) == off


def test_alerts_are_off_when_every_kind_is_muted_for_everyone(home_site: FakeSite, tmp_path: Path) -> None:
    muted = {"muted_kinds": [kind.value for kind in FindingKind if kind.alerts]}
    nobody = every_message({"email": muted, "ntfy": muted})
    messages = _rig(home_site, tmp_path, messages=nobody).run(SpyNotifier("email"), SpyNotifier("ntfy")).messages
    assert messages.alerts_off
    assert not messages.silent


@pytest.mark.parametrize("part", ["alerts", "failing_passes", "corrupt_state"])
def test_what_one_notifier_is_still_told_is_not_off(home_site: FakeSite, tmp_path: Path, part: str) -> None:
    one = every_message({"email": {part: False}})
    messages = _rig(home_site, tmp_path, messages=one).run(SpyNotifier("email"), SpyNotifier("ntfy")).messages
    assert not (messages.alerts_off or messages.failing_passes_off or messages.damaged_data_off)


def test_a_fault_that_went_is_no_longer_shown(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    home_site.service_up = False
    rig.run(SpyNotifier("ntfy"), passes=2)
    home_site.service_up = True
    assert _standing(rig.run(SpyNotifier("ntfy")), FindingKind.SERVICE_DOWN) is None


def test_a_later_pass_with_nothing_to_send_shows_its_own_state(home_site: FakeSite, tmp_path: Path) -> None:
    ntfy = SpyNotifier("ntfy")
    status = _rig(home_site, tmp_path).run(ntfy, passes=2)
    assert len(ntfy.sent) == 1
    assert [each.last_good_at for each in status.speakers] == [NOW + SITE_S, NOW + SITE_S]


def test_a_fault_that_never_alerts_is_shown_once_as_information(home_site: FakeSite, tmp_path: Path) -> None:
    status = _rig(home_site, tmp_path).run(SpyNotifier("ntfy"), passes=2)
    assert [(each.kind, each.subject, each.standing, each.since) for each in status.findings] == [
        (FindingKind.ABSOLUTE_LOCATION, ONE, Standing.INFORMATION, NOW),
        (FindingKind.ABSOLUTE_LOCATION, TWO, Standing.INFORMATION, NOW),
        (FindingKind.UNREGISTERED, TWO, Standing.INFORMATION, NOW),
    ]


def test_a_url_in_a_faults_detail_is_cut_to_its_host(home_site: FakeSite, tmp_path: Path) -> None:
    foreign = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    home_site.registry = foreign
    status = _rig(home_site, tmp_path).run(SpyNotifier("ntfy"))
    detail = next(each.detail for each in status.findings if each.kind is FindingKind.REGISTRY_FOREIGN)
    assert "://" in detail
    assert not [url for url in re.findall(r"https?://[^/\s\"']+/[^\s\"']*", detail) if not url.endswith("/...")]


def test_the_speakers_stand_in_the_order_of_their_names(home_site: FakeSite, tmp_path: Path) -> None:
    # Against the order they are listed in and that of their ids.
    home_site.list_devices(
        {
            "192.0.2.11": {"info": {"device_id": ONE, "name": "Speaker B"}},
            "192.0.2.12": {"info": {"device_id": TWO, "name": "Speaker A"}},
        }
    )
    speakers = _rig(home_site, tmp_path).run(SpyNotifier("ntfy")).speakers
    assert [(each.name, each.device_id) for each in speakers] == [("Speaker A", TWO), ("Speaker B", ONE)]


def test_a_dead_station_stands_on_through_a_pass_that_probes_none_and_its_url_is_cut(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    for stream in home_site.streams:
        home_site.streams[stream] = FakeStream(404, "text/html", b"gone")
    status = rig.run(SpyNotifier("ntfy"), passes=2)
    dead = [each for each in status.findings if each.kind is FindingKind.STATION_DEAD]
    assert status.pass_kind is PassKind.SITE
    assert dead
    assert all(each.subject.startswith("station:http") and each.subject.endswith("/...") for each in dead)
    assert not [stream for stream in home_site.streams if stream in repr(status)]


def test_a_name_that_is_a_url_shows_no_more_than_its_host(home_site: FakeSite, tmp_path: Path) -> None:
    # A station no button holds any more is named by its stream, and a button or a speaker can be
    # given a URL as its name. The blank and the quote end no URL here.
    secret = 'http://radio.example/a "b c?token=SECRET'
    named = b"http://radio.example/a &quot;b c?token=SECRET"
    speaker = home_site.speakers["192.0.2.11"]
    speaker.presets = re.sub(rb"<itemName>[^<]*</itemName>", b"<itemName>" + named + b"</itemName>", speaker.presets)
    home_site.list_devices(
        {
            "192.0.2.11": {"info": {"device_id": ONE, "name": secret}},
            "192.0.2.12": {"info": {"device_id": TWO, "name": "Speaker 2"}},
        }
    )
    rig = _rig(home_site, tmp_path)
    for stream in home_site.streams:
        home_site.streams[stream] = FakeStream(404, "text/html", b"gone")
    status = rig.run(SpyNotifier("ntfy"), passes=2)
    shown = next(each for each in status.speakers if each.device_id == ONE)
    assert shown.name == "http://radio.example/..."
    assert shown.presets is not None
    assert {each.name for each in shown.presets} == {"http://radio.example/..."}
    dead = [each for each in status.findings if each.kind is FindingKind.STATION_DEAD]
    assert "http://radio.example/..." in {each.name for each in dead}
    # The fault's own text names the speakers that hold the station.
    assert any(each.detail.endswith("held by http://radio.example/...") for each in dead)
    assert "SECRET" not in repr(status)


def test_a_url_in_an_error_is_cut_to_its_host(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.run(SpyNotifier("ntfy"))

    def refuse() -> None:
        raise httpx2.ConnectError("refused by http://user:SECRET@proxy.example/x?token=SECRET today")

    rig.loop(SpyNotifier("ntfy"), open_site=rig.heard_through(refuse)).run(ClockedStop(rig.clock, waits=0))
    status = rig.shown()
    assert status.service.status is ServiceStatus.DOWN
    told = [status.service.error, *(each.error for each in status.speakers)]
    assert len(told) == 3
    assert all(each.endswith("refused by http://proxy.example/... today") for each in told)
    assert "SECRET" not in repr(status)


def test_a_wedged_speaker_reads_wedged_and_names_no_source(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers["192.0.2.11"].now_playing_status = 500
    home_site.speakers["192.0.2.11"].now_playing = b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>"
    speakers = _rig(home_site, tmp_path).run(SpyNotifier("ntfy")).speakers
    assert {each.device_id: (each.wedged, each.source) for each in speakers} == {
        ONE: (True, None),
        TWO: (False, "STANDBY"),
    }


def test_a_speaker_is_read_later_than_the_pass_began(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    slow = rig.heard_through(lambda: rig.clock.step(1))
    rig.loop(SpyNotifier("ntfy"), open_site=slow).run(ClockedStop(rig.clock, waits=0))
    status = rig.shown()
    assert status.pass_at == NOW
    assert status.pass_duration_s > 0
    assert all(NOW < each.read_at <= rig.clock.now() for each in status.speakers)


def test_a_device_entry_that_is_a_url_shows_no_more_than_its_host(home_site: FakeSite, tmp_path: Path) -> None:
    entry = "http://radio.example/a b?token=SECRET"
    home_site.list_devices({entry: {"info": {"device_id": ONE, "name": "Speaker 1"}}})
    status = _rig(home_site, tmp_path).run(SpyNotifier("ntfy"))
    (unreadable,) = [each for each in status.findings if each.kind is FindingKind.DEVICE_ENTRY_UNREADABLE]
    assert status.service.unreadable_entries == 1
    assert unreadable.detail == "device list entry 'http://radio.example/..."
    assert "SECRET" not in repr(status)


def test_no_text_of_a_peer_is_shown_past_its_bound(home_site: FakeSite, tmp_path: Path) -> None:
    speaker = home_site.speakers["192.0.2.11"]
    long = b"&quot;" * 5000
    buttons = b"".join(
        b'<preset id="%d"><ContentItem source="%s" location="/a"><itemName>%s</itemName></ContentItem></preset>'
        % (slot, long[:12000], long[:3000])
        for slot in range(1, 15)
    )
    speaker.presets = b"<presets>" + buttons + b"</presets>"
    home_site.list_devices(
        {
            "192.0.2.11": {"info": {"device_id": ONE, "name": '"' * 100_000}},
            "192.0.2.12": {"info": {"device_id": TWO, "name": "Speaker 2"}},
        }
    )
    rig = _rig(home_site, tmp_path)
    rig.save(lambda state: replace(state, version_change=VersionChange("1" * 5000, "2" * 5000, NOW)))
    status = rig.run(SpyNotifier("ntfy"))
    shown = next(each for each in status.speakers if each.device_id == ONE)
    assert len(shown.name) == NAME_CHARS
    assert shown.presets is not None
    assert len(shown.presets) == PRESETS_SHOWN
    assert {(len(each.name), len(each.source)) for each in shown.presets} == {(NAME_CHARS, NAME_CHARS)}
    changed = status.service.changed
    assert changed is not None
    assert (len(changed.old), len(changed.new)) == (NAME_CHARS, NAME_CHARS)
    assert max(len(each.detail) for each in status.findings) <= TEXT_CHARS
    line = answers(board=Board(LiveView(status))).answer(b'{"version":1,"command":"status"}\n')
    assert json.loads(line)["ok"] is True


def test_one_speaker_full_of_dead_stations_hides_no_other_fault(home_site: FakeSite, tmp_path: Path) -> None:
    """A speaker may name any number of buttons, those of its neighbour among them."""
    streams = [f"http://a.example/{n}" for n in range(200)]
    crowd = b"".join(
        b'<preset id="%d"><ContentItem source="LOCAL_INTERNET_RADIO" location="%s"><itemName>%s</itemName>'
        b"</ContentItem></preset>"
        % (slot, escape(orion_location(stream, name="x")).encode(), chr(0x1F600).encode() * 200)
        for slot, stream in enumerate(streams, start=100)
    )
    other = home_site.speakers["192.0.2.12"].presets
    shared = re.findall(rb"<preset .*?</preset>", other, re.DOTALL)
    assert shared
    home_site.speakers["192.0.2.11"].presets = b"<presets>" + crowd + b"".join(shared) + b"</presets>"
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    rig = _rig(home_site, tmp_path)
    for stream in home_site.streams:
        home_site.streams[stream] = FakeStream(404, "text/html", b"gone")
    status = rig.run(SpyNotifier("ntfy"))
    assert len(status.findings) == FINDINGS_SHOWN
    assert status.finding_count > len(streams) + len(shared)
    assert FindingKind.REGISTRY_FOREIGN in {each.kind for each in status.findings}
    assert TWO in {each.subject for each in status.findings}
    dead = [each for each in status.findings if each.kind is FindingKind.STATION_DEAD]
    assert len([each for each in dead if "a.example" not in each.subject]) == len(shared)
    assert list(status.findings) == sorted(status.findings, key=lambda each: (each.kind, each.subject))
    told = json.loads(answers(board=Board(LiveView(status))).answer(b'{"version":1,"command":"status"}\n'))
    assert (len(told["data"]["findings"]), told["data"]["finding_count"]) == (FINDINGS_SHOWN, status.finding_count)


def test_a_stations_subject_is_cut_though_its_stream_holds_a_blank_and_a_quote() -> None:
    subject = station_subject('http://user:pw@radio.example:8000/a "b c?token=SECRET')
    assert cut_at_url(subject) == "station:http://radio.example:8000/..."


def test_a_speaker_that_went_quiet_keeps_the_buttons_it_was_last_seen_with(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    seen = rig.run(SpyNotifier("ntfy")).speakers[0].presets
    home_site.speakers["192.0.2.11"].reachable = False
    quiet = rig.run(SpyNotifier("ntfy")).speakers[0]
    assert (quiet.reachable, quiet.presets_read, quiet.clock_offset_s) == (False, False, None)
    assert (quiet.radio_ready, quiet.wedged) == (None, None)
    assert quiet.error
    assert seen
    assert quiet.presets == seen
    assert quiet.last_good_at == NOW
    assert quiet.known_by is WhoKnows.BOTH


def test_a_speaker_the_service_dropped_is_known_to_the_watchdog_only(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.run(SpyNotifier("ntfy"))
    home_site.list_only("192.0.2.11")
    known = {each.device_id: each.known_by for each in rig.run(SpyNotifier("ntfy")).speakers}
    assert known == {ONE: WhoKnows.BOTH, TWO: WhoKnows.WATCHDOG_ONLY}


def test_the_buttons_of_a_silent_speaker_are_unknown_until_it_was_read_ready_to_play(
    home_site: FakeSite, tmp_path: Path
) -> None:
    speaker, rig = home_site.speakers["192.0.2.11"], _rig(home_site, tmp_path)
    ready, speaker.sources = speaker.sources, (FIXTURES / "speaker" / "sources_radio_unavailable.xml").read_bytes()
    rig.run(SpyNotifier("ntfy"))
    speaker.reachable = False
    unknown = rig.run(SpyNotifier("ntfy")).speakers[0]
    assert (unknown.device_id, unknown.presets_read, unknown.presets) == (ONE, False, None)
    speaker.reachable, speaker.sources, speaker.presets = True, ready, b"<presets/>"
    rig.run(SpyNotifier("ntfy"))
    speaker.reachable = False
    none_held = rig.run(SpyNotifier("ntfy")).speakers[0]
    assert (none_held.presets_read, none_held.presets) == (False, ())


def test_a_listed_speaker_that_never_answered_is_known_to_the_service_only(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers["192.0.2.12"].reachable = False
    known = {each.device_id: each.known_by for each in _rig(home_site, tmp_path).run(SpyNotifier("ntfy")).speakers}
    assert known == {ONE: WhoKnows.BOTH, TWO: WhoKnows.SERVICE_ONLY}


def test_the_example_site_shows_what_the_loop_shows_of_such_a_site(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers["192.0.2.12"].reachable = False
    muted = every_message({"email": {"start": False}, "ntfy": {"start": False, "muted_kinds": ["unreachable"]}})
    status = _rig(home_site, tmp_path, messages=muted).run(SpyNotifier("ntfy"))
    for shown, example in zip(status.speakers, (SPEAKER_A, SPEAKER_B), strict=True):
        assert (shown.presets is None) is (example.presets is None)
        assert (shown.known_by, shown.reachable, shown.presets_read) == (
            example.known_by,
            example.reachable,
            example.presets_read,
        )
        assert (shown.radio_ready, shown.wedged, shown.source) == (example.radio_ready, example.wedged, example.source)
        assert (shown.last_good_at is None) is (example.last_good_at is None)
    (told,) = (each for each in status.findings if each.kind.alerts)
    (example_fault,) = STATUS.findings
    assert (told.kind, told.standing, told.fix) == (example_fault.kind, example_fault.standing, example_fault.fix)
    assert told.detail == status.speakers[1].error
    assert (example_fault.subject, example_fault.detail) == (SPEAKER_B.device_id, SPEAKER_B.error)
    assert status.messages.not_sent == STATUS.messages.not_sent


def test_a_speaker_that_answers_but_was_never_healthy_is_known_to_both(home_site: FakeSite, tmp_path: Path) -> None:
    speaker = home_site.speakers["192.0.2.11"]
    speaker.sources = (FIXTURES / "speaker" / "sources_radio_unavailable.xml").read_bytes()
    first = _rig(home_site, tmp_path).run(SpyNotifier("ntfy")).speakers[0]
    assert (first.radio_ready, first.last_good_at, first.known_by) == (False, None, WhoKnows.BOTH)


def test_who_knows_a_speaker_is_unknown_while_the_service_lists_none(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    rig.run(SpyNotifier("ntfy"))
    home_site.service_up = False
    status = rig.run(SpyNotifier("ntfy"))
    # The version it last told stays, while it tells none.
    assert status.service.version == "v0.137.1"
    assert status.service.unreadable_entries is None
    assert [each.known_by for each in status.speakers] == [WhoKnows.UNKNOWN, WhoKnows.UNKNOWN]


def test_a_speaker_listed_at_two_addresses_is_shown_once_where_it_answers(home_site: FakeSite, tmp_path: Path) -> None:
    named: dict[str, object] = {"info": {"device_id": ONE, "name": "Speaker 1"}}
    for listed in (("192.0.2.11", "192.0.2.99"), ("192.0.2.99", "192.0.2.11")):
        home_site.list_devices(dict.fromkeys(listed, named))
        speakers = _rig(home_site, tmp_path / listed[0]).run(SpyNotifier("ntfy")).speakers
        assert [(each.device_id, each.ip, each.reachable) for each in speakers] == [(ONE, "192.0.2.11", True)]


def test_the_repairs_of_a_speaker_come_newest_first(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    clock = ClockRepairRecord(
        at=NOW - 900,
        result=ClockRepairResult.HELD,
        clock_before=0,
        source=None,
        clock_after=NOW - 890,
        detail="",
        reported=True,
    )
    press = WedgeRecord(at=NOW - 800, name="Speaker 1", account=None, result=WedgeResult.DRY_RUN, reported=True)
    store = AccountRepairRecord(
        at=NOW - 700,
        result=RepairResult.DRY_RUN,
        target=TWO,
        writes=(),
        before={},
        after={},
        pending_verify=(),
        detail="",
        kind=FindingKind.SHORT,
    )
    rig.save(
        lambda state: replace(
            state,
            clock_repairs={ONE: clock},
            account_repairs=replace(state.account_repairs, wedges={ONE: press}, records={"1000001": store}),
        )
    )
    first, second = rig.run(SpyNotifier("ntfy")).speakers
    assert [(each.kind, each.at, each.result) for each in second.repairs] == [
        (FindingKind.SHORT, NOW - 700, "dry-run"),
    ]
    assert [(each.kind, each.at, each.result) for each in first.repairs] == [
        (FindingKind.WEDGED, NOW - 800, "dry-run"),
        (FindingKind.CLOCK_RESET, NOW - 900, "held"),
    ]


def test_a_failing_notifier_is_counted_and_its_servers_answer_is_kept_out(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    home_site.service_up = False
    refused = SpyNotifier("email", fails_with="550 owner@example.com is unknown")
    status = rig.run(refused, SpyNotifier("ntfy", fails_with="refused"), passes=6)
    assert dict(status.messages.failing)["email"] >= 3
    failing = [each for each in status.findings if each.kind is FindingKind.NOTIFIER_FAILING]
    assert failing
    assert "owner@example.com" not in repr(status)


def test_a_watchdog_without_a_notifier_says_that_nobody_is_told(home_site: FakeSite, tmp_path: Path) -> None:
    messages = _rig(home_site, tmp_path).run().messages
    assert messages.silent
    assert (messages.alerts_off, messages.failing_passes_off, messages.damaged_data_off) == (True, True, True)


def test_stopped_repairs_and_damaged_data_are_shown(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path)
    latch = RepairLatch(since=NOW - 50, reason=LatchReason.SPREAD, detail="")

    def damaged(state: StoredState) -> StoredState:
        return replace(
            state,
            corrupt_notice=CorruptNotice(moved_to=tmp_path / "state.bad", found_at=NOW - 30),
            db_corrupt_notice=CorruptNotice(moved_to=tmp_path / "db.bad", found_at=NOW - 20),
            settings_corrupt_notice=CorruptNotice(moved_to=tmp_path / "settings.bad", found_at=NOW - 10),
            account_repairs=replace(state.account_repairs, latch=latch),
        )

    # Found while serve runs: a start would report them, or end with nobody to tell.
    rig.loop(SpyNotifier("ntfy", fails_with="refused")).run(_BetweenPasses(rig.clock, lambda: rig.save(damaged)))
    status = rig.shown()
    assert status.repairs_stopped == (LatchReason.SPREAD, NOW - 50)
    assert (status.state_replaced_at, status.samples_replaced_at) == (NOW - 30, NOW - 20)
    assert status.settings_replaced_at == NOW - 10


def test_failed_passes_stand_beside_the_last_completed_one_until_one_completes(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    opener = site_opener(transport=home_site.transport(), clock=rig.clock)
    script = [True, True, False]

    def open_site() -> AbstractContextManager[SiteAccess]:
        if script and script.pop():
            raise RuntimeError("the site could not be opened")
        return opener(rig.settings)

    loop = rig.loop(SpyNotifier("ntfy"), open_site=open_site)
    loop.run(ClockedStop(rig.clock, waits=2))
    assert rig.shown().pass_at == NOW
    assert rig.board.view.failing == FailingPasses(consecutive=2, since=NOW + SITE_S)
    loop.run(ClockedStop(rig.clock, waits=1))
    assert rig.shown().pass_at == NOW + 3 * SITE_S
    assert rig.board.view.failing == FailingPasses()


class _BetweenPasses(ClockedStop):
    """Two passes, and one act in the wait between them."""

    def __init__(self, clock: FakeClock, act: Callable[[], None]) -> None:
        super().__init__(clock, waits=1)
        self._act = act

    def wait(self, timeout: float | None = None) -> bool:
        if not self.waited:
            self._act()
        return super().wait(timeout)


class _BrokenBoard(StatusBoard):
    """A board that takes nothing."""

    def completed(self, status: LiveStatus) -> None:
        raise RuntimeError(f"no room for {status.site}")


def test_a_board_that_fails_is_logged_and_the_loop_goes_on(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    rig.board = _BrokenBoard()
    with caplog.at_level(logging.ERROR):
        rig.loop(SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=1))
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert (
        errors
        == [
            "what the pass left could not be put on the status board: RuntimeError: no room for home",
        ]
        * 2
    )
