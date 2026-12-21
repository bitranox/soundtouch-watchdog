"""The set of Wi-Fi speakers: what each reading gives the set, and the regular pass that records it.

The entries are judged from each reading's ``/networkInfo`` answer; the pass records them through
the ``WifiSetStore`` port, a refused write is logged and never fails the pass. The pass tests run
``run_pass`` over the in-process site with the real file state store, and one end-to-end test
writes the real SQLite database in ``tmp_path``.
"""

from __future__ import annotations

import logging
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    pass_config,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.memory.wifi_set import RecordingWifiSet
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.application.wifi_set import RefusedInterface, WifiSetRecorder, wifi_set_entries
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerInfo, SpeakerReading
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import (
    HOUR_S,
    SET_RETIRE_AFTER_S,
    Interface,
    NetworkInfo,
    NetworkInterface,
    NetworkState,
    Sample,
    SshOutcome,
    WifiSetEntry,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import WifiSetStore

NOW = 1_790_519_120
SITE_S = 600
SET_LOGGER = "soundtouch_watchdog.application.wifi_set"
FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
ONE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
TWO = DeviceRef(ip="192.0.2.12", device_id="F0F000000002", name="Speaker 2")
#: The device ids the service's list names in the unit tests: both speakers.
LISTED = frozenset({ONE.device_id, TWO.device_id})
#: A connected Wi-Fi interface whose name would reach a root shell on the speaker as a command.
HOSTILE = "wlan0;reboot"


def _interface(name: str, state: str, *, ip: str = "") -> NetworkInterface:
    return NetworkInterface(kind="WIFI_INTERFACE", name=name, state=state, ip=ip)


WIFI = NetworkInfo(interfaces=(_interface("wlan0", "NETWORK_WIFI_CONNECTED", ip="192.0.2.11"),))
WIRED = NetworkInfo(
    interfaces=(
        NetworkInterface(kind="ETHERNET_INTERFACE", name="eth0", state="NETWORK_ETHERNET_CONNECTED", ip="192.0.2.11"),
        _interface("wlan0", "NETWORK_WIFI_DISCONNECTED"),
    )
)
REFUSED = NetworkInfo(interfaces=(_interface(HOSTILE, "NETWORK_WIFI_CONNECTED"),))
NEITHER = NetworkInfo(interfaces=(_interface("wlan0", "NETWORK_WIFI_DISCONNECTED"),))


def _read(device: DeviceRef, network: NetworkInfo | None, *, reachable: bool = True) -> SpeakerReading:
    return SpeakerReading(device=device, reachable=reachable, network=network)


def _states(entries: tuple[WifiSetEntry, ...]) -> dict[str, NetworkState]:
    return {entry.device_id: entry.state for entry in entries}


# --- one reading, one entry ---------------------------------------------------------------------


def test_a_wifi_speaker_gives_a_wifi_entry_with_its_interface() -> None:
    (entry,) = wifi_set_entries([_read(ONE, WIFI)], listed=LISTED, exclude=()).entries
    assert entry == WifiSetEntry(
        device_id="F0F000000001",
        name="Speaker 1",
        address=SpeakerAddress("192.0.2.11"),
        state=NetworkState.WIFI,
        interface=Interface("wlan0"),
    )


def test_a_wired_speaker_gives_a_wired_entry_without_an_interface() -> None:
    (entry,) = wifi_set_entries([_read(ONE, WIRED)], listed=LISTED, exclude=()).entries
    assert entry.state is NetworkState.WIRED
    assert entry.interface is None


def test_an_unreachable_speaker_is_unanswered_whatever_its_reading_carries() -> None:
    # The reader never gives an unreachable reading a network; the rule must not depend on that.
    entries = wifi_set_entries(
        [_read(ONE, WIRED, reachable=False), _read(TWO, None, reachable=False)], listed=LISTED, exclude=()
    ).entries
    assert _states(entries) == {"F0F000000001": NetworkState.UNANSWERED, "F0F000000002": NetworkState.UNANSWERED}
    assert all(entry.interface is None for entry in entries)


def test_a_reachable_speaker_whose_sixth_get_failed_is_unanswered() -> None:
    (entry,) = wifi_set_entries([_read(ONE, None)], listed=LISTED, exclude=()).entries
    assert entry.state is NetworkState.UNANSWERED
    assert (entry.device_id, entry.name, entry.address.text) == ("F0F000000001", "Speaker 1", "192.0.2.11")


def test_an_answer_that_is_neither_gives_an_unclear_entry_that_changes_no_row() -> None:
    # The speaker answered, so the pass saw it: the entry keeps its row from retiring, nothing else.
    (entry,) = wifi_set_entries([_read(ONE, NEITHER)], listed=LISTED, exclude=()).entries
    assert entry.state is NetworkState.UNCLEAR
    assert entry.interface is None


@pytest.mark.parametrize("excluded", ["Speaker 1", "F0F000000001"], ids=["by-name", "by-device-id"])
def test_an_excluded_speaker_gives_no_entry(excluded: str) -> None:
    entries = wifi_set_entries(
        [_read(ONE, WIFI), _read(TWO, WIFI)], listed=LISTED, exclude=frozenset({excluded})
    ).entries
    assert _states(entries) == {"F0F000000002": NetworkState.WIFI}


def test_an_excluded_device_id_matches_in_any_case() -> None:
    # As the repair command takes a device id: an id is hex, and the owner types it in either case.
    entries = wifi_set_entries(
        [_read(ONE, WIFI), _read(TWO, WIFI)], listed=LISTED, exclude=frozenset({"f0f000000001"})
    ).entries
    assert _states(entries) == {"F0F000000002": NetworkState.WIFI}


def test_exclusion_is_an_exact_match() -> None:
    entries = wifi_set_entries(
        [_read(ONE, WIFI)], listed=LISTED, exclude=frozenset({"Speaker", "speaker 1", "F0F00000000"})
    ).entries
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI}


def test_the_entry_carries_the_id_and_name_the_speaker_resolved_to() -> None:
    listed = DeviceRef(ip="192.0.2.11", device_id="192.0.2.11", name="192.0.2.11")
    info = SpeakerInfo(device_id="F0F000000001", name="Speaker 1", account="", marge_url="")
    (entry,) = wifi_set_entries(
        [SpeakerReading(listed, reachable=True, info=info, network=WIFI)], listed=LISTED, exclude=()
    ).entries
    assert (entry.device_id, entry.name, entry.address.text) == ("F0F000000001", "Speaker 1", "192.0.2.11")


def test_a_refused_interface_name_gives_an_unclear_entry_and_a_note_of_its_length_only() -> None:
    judged = wifi_set_entries([_read(ONE, REFUSED)], listed=LISTED, exclude=())
    assert [(entry.state, entry.interface) for entry in judged.entries] == [(NetworkState.UNCLEAR, None)]
    assert judged.notes == (RefusedInterface(device_id="F0F000000001", name="Speaker 1", length=len(HOSTILE)),)


def test_a_refused_interface_name_is_warned_about_with_its_length_only(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        WifiSetRecorder(RecordingWifiSet(), tz=UTC).record(
            [_read(ONE, REFUSED)], listed=LISTED, exclude=(), read_at=NOW
        )
    warnings = [record for record in caplog.records if record.name == SET_LOGGER]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert "F0F000000001" in text
    assert "Speaker 1" in text
    assert f"{len(HOSTILE)} characters" in text
    assert HOSTILE not in caplog.text
    assert "reboot" not in caplog.text


def test_a_speaker_with_nothing_connected_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        WifiSetRecorder(RecordingWifiSet(), tz=UTC).record(
            [_read(ONE, NEITHER)], listed=LISTED, exclude=(), read_at=NOW
        )
    assert [record for record in caplog.records if record.name == SET_LOGGER] == []


def test_a_refused_interface_and_an_unusable_address_are_warned_about_once_a_local_day_per_speaker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scoped = DeviceRef(ip="fe80::1%eth0", device_id="F0F0000000C0", name="Speaker 9")
    recorder = WifiSetRecorder(RecordingWifiSet(), tz=UTC)
    midnight = NOW - NOW % 86_400
    # Every pass of a day meets both speakers again; the next local day warns afresh.
    passes = (midnight, midnight + SITE_S, midnight + 86_399, midnight + 86_400, midnight + 86_400 + SITE_S)
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        for read_at in passes:
            recorder.record([_read(ONE, REFUSED), _read(scoped, WIFI)], listed=LISTED, exclude=(), read_at=read_at)
    messages = [record.getMessage() for record in caplog.records if record.name == SET_LOGGER]
    refused = [message for message in messages if "not wlan0 to wlan9" in message and "Speaker 1" in message]
    unusable = [message for message in messages if "ssh cannot be given" in message and "Speaker 9" in message]
    assert (len(refused), len(unusable), len(messages)) == (2, 2, 4)


# --- which speakers the pass saw ----------------------------------------------------------------


def test_a_listed_speaker_that_did_not_answer_is_seen_and_unanswered() -> None:
    entries = wifi_set_entries(
        [_read(ONE, None, reachable=False)], listed=frozenset({ONE.device_id}), exclude=()
    ).entries
    assert _states(entries) == {"F0F000000001": NetworkState.UNANSWERED}


def test_an_unlisted_speaker_that_did_not_answer_gives_no_entry() -> None:
    # A fallback read at the last-known address of a speaker the list no longer names: not seen.
    entries = wifi_set_entries(
        [_read(ONE, WIFI), _read(TWO, None, reachable=False)], listed=frozenset(), exclude=()
    ).entries
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI}


def test_an_unlisted_speaker_that_answered_is_seen() -> None:
    entries = wifi_set_entries([_read(ONE, WIFI), _read(TWO, None)], listed=frozenset(), exclude=()).entries
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI, "F0F000000002": NetworkState.UNANSWERED}


# --- recording the set --------------------------------------------------------------------------


def test_each_store_fault_is_warned_about_once_an_hour_on_its_own(caplog: pytest.LogCaptureFixture) -> None:
    store = RecordingWifiSet(refuse=StoreFault.BUSY)
    recorder = WifiSetRecorder(store, tz=UTC)
    hour = NOW - NOW % 3600
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        recorder.record([_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=hour)
        recorder.record([_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=hour + 3599)
        store.refuse = StoreFault.FULL
        recorder.record([_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=hour + 3599)
        recorder.record([_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=hour + 3600)
    faults = [record.getMessage().split("(")[1].split(")")[0] for record in caplog.records if record.name == SET_LOGGER]
    assert faults == ["busy", "full", "full"]


def test_the_set_is_recorded_with_the_pass_s_time() -> None:
    store = RecordingWifiSet()
    WifiSetRecorder(store, tz=UTC).record([_read(ONE, WIFI), _read(TWO, WIRED)], listed=LISTED, exclude=(), read_at=NOW)
    (recorded,) = store.recorded
    assert recorded.read_at == NOW
    assert _states(recorded.entries) == {"F0F000000001": NetworkState.WIFI, "F0F000000002": NetworkState.WIRED}


def test_a_refused_write_is_logged_and_never_raised(caplog: pytest.LogCaptureFixture) -> None:
    store = RecordingWifiSet(refuse=StoreFault.BUSY)
    raised: WifiStoreError | None = None
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        try:
            WifiSetRecorder(store, tz=UTC).record([_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=NOW)
        except WifiStoreError as exc:
            raised = exc
    assert raised is None
    warnings = [record.getMessage() for record in caplog.records if record.name == SET_LOGGER]
    assert len(warnings) == 1
    assert "busy" in warnings[0]


# --- retiring rows: the real store and the test double alike ------------------------------------

A_WIFI = WifiSetEntry(
    device_id="F0F000000001",
    name="Speaker 1",
    address=SpeakerAddress("192.0.2.11"),
    state=NetworkState.WIFI,
    interface=Interface("wlan0"),
)


def _at(entry: WifiSetEntry, *, state: NetworkState, device_id: str = "F0F000000002") -> WifiSetEntry:
    interface = Interface("wlan1") if state is NetworkState.WIFI else None
    return WifiSetEntry(device_id=device_id, name="Speaker 2", address=entry.address, state=state, interface=interface)


def _wifi_ids(store: WifiSetStore) -> list[str]:
    return [speaker.device_id for speaker in store.wifi_speakers().speakers]


@pytest.fixture(params=["sqlite", "memory"])
def set_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[WifiSetStore]:
    """The real store in ``tmp_path`` and the in-memory double, so the double answers as the store does."""
    if request.param == "memory":
        yield RecordingWifiSet()
        return
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        yield db


@pytest.mark.parametrize(
    ("unseen_s", "kept"),
    [(SET_RETIRE_AFTER_S - 1, True), (SET_RETIRE_AFTER_S, True), (SET_RETIRE_AFTER_S + 1, False)],
    ids=["3599s-kept", "3600s-kept", "3601s-retired"],
)
def test_a_row_two_passes_and_over_an_hour_did_not_see_is_retired(
    set_store: WifiSetStore, unseen_s: int, kept: bool
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([], read_at=NOW + SITE_S)
    set_store.record_wifi_set([], read_at=NOW + unseen_s)
    assert _wifi_ids(set_store) == (["F0F000000001"] if kept else [])


def test_a_wall_clock_step_past_the_hour_retires_no_row_that_only_one_pass_missed(set_store: WifiSetStore) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    # The wall clock steps two hours forward before the next pass (NTP, a resumed host), and that
    # one pass misses the speaker: one missed pass is no departure, whatever the clock says.
    set_store.record_wifi_set([], read_at=NOW + 2 * HOUR_S)
    after_one = _wifi_ids(set_store)
    set_store.record_wifi_set([], read_at=NOW + 2 * HOUR_S + SITE_S)
    assert (after_one, _wifi_ids(set_store)) == (["F0F000000001"], [])


def test_a_row_seen_again_counts_its_missed_passes_afresh(set_store: WifiSetStore) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([], read_at=NOW + SITE_S)
    set_store.record_wifi_set([A_WIFI], read_at=NOW + 2 * SITE_S)
    # A step two hours forward: the row's one pass missed before it was seen again does not count.
    set_store.record_wifi_set([], read_at=NOW + 2 * SITE_S + 2 * HOUR_S)
    assert _wifi_ids(set_store) == ["F0F000000001"]


@pytest.mark.parametrize("state", [NetworkState.WIFI, NetworkState.UNANSWERED, NetworkState.UNCLEAR])
def test_an_entry_of_any_state_marks_its_row_seen(set_store: WifiSetStore, state: NetworkState) -> None:
    # Seen again at NOW + 1800: the row outlives NOW + SET_RETIRE_AFTER_S. A wired row is invisible
    # to wifi_speakers(); the store's own test reads its seen_at.
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state, device_id=A_WIFI.device_id)], read_at=NOW + 1800)
    set_store.record_wifi_set([], read_at=NOW + SET_RETIRE_AFTER_S + 600)
    assert _wifi_ids(set_store) == ["F0F000000001"]


@pytest.mark.parametrize("state", [NetworkState.WIFI, NetworkState.WIRED])
def test_a_speaker_answering_at_an_address_retires_another_row_there_at_once(
    set_store: WifiSetStore, state: NetworkState
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state)], read_at=NOW + 60)
    assert "F0F000000001" not in _wifi_ids(set_store)


@pytest.mark.parametrize("state", [NetworkState.UNANSWERED, NetworkState.UNCLEAR])
def test_an_entry_that_did_not_answer_with_a_link_takes_no_address(
    set_store: WifiSetStore, state: NetworkState
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state)], read_at=NOW + 60)
    assert _wifi_ids(set_store) == ["F0F000000001"]


def test_two_speakers_answering_at_one_address_in_one_set_both_stay(set_store: WifiSetStore) -> None:
    # A real pass reads each address once, so this never comes from a pass; a store given it keeps both.
    set_store.record_wifi_set([A_WIFI, _at(A_WIFI, state=NetworkState.WIFI)], read_at=NOW)
    assert _wifi_ids(set_store) == ["F0F000000001", "F0F000000002"]


def test_the_samples_of_a_retired_speaker_stay_for_retention(tmp_path: Path) -> None:
    unmeasured = dict.fromkeys(
        ("connected", "bssid", "ssid", "freq_mhz", "signal_dbm", "signal_avg_dbm", "tx_bitrate_mbit"), None
    ) | dict.fromkeys(("rx_bitrate_mbit", "tx_retries", "tx_failed", "tx_packets", "rx_packets", "inactive_ms"), None)
    sample = Sample(
        device_id="F0F000000001",
        ts=NOW,
        name="Speaker 1",
        ip="192.0.2.11",
        reachable=False,
        ssh_outcome=SshOutcome.LOST,
        error="timed out",
        took_ms=1,
        **unmeasured,
    )
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        db.record_wifi_set([A_WIFI], read_at=NOW)
        db.write_round([sample])
        db.record_wifi_set([], read_at=NOW + SITE_S)
        db.record_wifi_set([], read_at=NOW + SET_RETIRE_AFTER_S + 1)
        assert db.wifi_speakers().speakers == ()
        assert db.device_ids() == ("F0F000000001",)


# --- the pass records it ------------------------------------------------------------------------


def _settings(tmp_path: Path, *, exclude: tuple[str, ...] = (), sampling: bool = True) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        intervals=Intervals(site_pass_s=SITE_S, pass_deadline_s=300),
        clock_tolerance_s=30 * 86_400,
        alerts=AlertSettings(site="home"),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=sampling, exclude=exclude),
    )


def _on_wifi_and_wired(site: FakeSite) -> FakeSite:
    site.speakers["192.0.2.11"].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    site.speakers["192.0.2.12"].network_info = (FIXTURES / "network_info_wired.xml").read_bytes()
    return site


def _pass(
    site: FakeSite, settings: WatchdogSettings, *, kind: PassKind, wifi_set: WifiSetStore | None, now: int = NOW
) -> PassOutcome:
    store = state_store_opener(clock=FixedClock(now))(settings, create=True)
    opener = site_opener(transport=site.transport(), clock=FixedClock(now))
    with opener(settings) as access:
        config = pass_config(settings, notifiers=())
        recorder = None if wifi_set is None else WifiSetRecorder(wifi_set, tz=config.tz)
        return run_pass(access, store, kind=kind, config=config, ports=PassPorts(wifi_set=recorder))


@pytest.mark.parametrize("kind", [PassKind.SITE, PassKind.STATION], ids=["site", "station"])
def test_a_regular_pass_records_the_set_it_read(home_site: FakeSite, tmp_path: Path, kind: PassKind) -> None:
    store = RecordingWifiSet()
    _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=kind, wifi_set=store)
    (recorded,) = store.recorded
    assert recorded.read_at == NOW
    assert _states(recorded.entries) == {"F0F000000003": NetworkState.WIFI, "F0F00000000D": NetworkState.WIRED}


def test_a_recheck_records_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet()
    _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.RECHECK, wifi_set=store)
    assert store.recorded == []


def test_the_pass_takes_the_exclude_list_from_the_settings(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet()
    settings = _settings(tmp_path, exclude=("F0F00000000D",))
    _pass(_on_wifi_and_wired(home_site), settings, kind=PassKind.SITE, wifi_set=store)
    (recorded,) = store.recorded
    assert _states(recorded.entries) == {"F0F000000003": NetworkState.WIFI}


def test_a_refused_write_does_not_fail_the_pass(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet(refuse=StoreFault.FULL)
    outcome = _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.SITE, wifi_set=store)
    assert all(reading.reachable for reading in outcome.site.speakers)


def test_a_failed_network_info_changes_nothing_the_pass_judges(home_site: FakeSite, tmp_path: Path) -> None:
    # The two speakers answer /networkInfo 404 (no body set): the pass reads them as reachable as
    # without sampling, and the set keeps their rows (UNANSWERED).
    store = RecordingWifiSet()
    sampled = _pass(home_site, _settings(tmp_path / "on"), kind=PassKind.SITE, wifi_set=store)
    asked = [request for request in home_site.requests if request.endswith("/networkInfo")]
    unsampled = _pass(home_site, _settings(tmp_path / "off", sampling=False), kind=PassKind.SITE, wifi_set=None)
    assert len(asked) == 2
    assert all(reading.reachable for reading in sampled.site.speakers)
    assert sampled.site.speakers == unsampled.site.speakers
    assert sampled.findings == unsampled.findings
    (recorded,) = store.recorded
    assert set(_states(recorded.entries).values()) == {NetworkState.UNANSWERED}


def test_a_pass_writes_the_real_database(home_site: FakeSite, tmp_path: Path) -> None:
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.SITE, wifi_set=db)
        stored = db.wifi_speakers()
    assert stored.skipped == 0
    assert [(s.device_id, s.address.text, s.interface.name) for s in stored.speakers] == [
        ("F0F000000003", "192.0.2.11", "wlan0")
    ]


def test_the_serve_loop_hands_its_wifi_set_to_every_regular_pass(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    clock = FakeClock(NOW)
    store = RecordingWifiSet()
    opener = site_opener(transport=_on_wifi_and_wired(home_site).transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(settings),
        store=FileStateStore(state_file(settings.state), clock=clock, create=True),
        notifiers=(SpyNotifier("ntfy"),),
        clock=clock,
        wifi_set=store,
    )
    exits: list[int] = []
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=exits.append, monotonic=ManualMonotonic())
    loop = ServeLoop(ports, serve_config(settings, notifiers=["ntfy"]), seams=ServeSeams(deadline=deadline))
    loop.run(ClockedStop(clock, waits=1))
    # The first pass is a station pass, the second a site pass; both recorded the set.
    assert [recorded.read_at - NOW for recorded in store.recorded] == [0, SITE_S]


def test_a_refused_set_write_is_warned_about_once_a_wall_clock_hour_however_many_passes_meet_it(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Design 12, as the sampler's store faults: five passes 600 s apart from NOW (12:25:20 UTC) meet a
    # locked database; the first four fall in one wall-clock hour, the fifth in the next.
    settings = _settings(tmp_path)
    clock = FakeClock(NOW)
    store = RecordingWifiSet(refuse=StoreFault.BUSY)
    opener = site_opener(transport=_on_wifi_and_wired(home_site).transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(settings),
        store=FileStateStore(state_file(settings.state), clock=clock, create=True),
        notifiers=(SpyNotifier("ntfy"),),
        clock=clock,
        wifi_set=store,
    )
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=lambda _code: None, monotonic=ManualMonotonic())
    loop = ServeLoop(ports, serve_config(settings, notifiers=["ntfy"]), seams=ServeSeams(deadline=deadline))
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        loop.run(ClockedStop(clock, waits=4))
    warnings = [record for record in caplog.records if record.name == SET_LOGGER]
    assert NOW // 3600 == (NOW + 3 * SITE_S) // 3600 != (NOW + 4 * SITE_S) // 3600
    assert len(warnings) == 2


def test_a_speaker_the_device_list_dropped_leaves_the_set_after_an_hour(home_site: FakeSite, tmp_path: Path) -> None:
    # Both on Wi-Fi; then the service drops 192.0.2.11 and the box is gone: each pass reads it at its
    # last-known address, unanswered, which keeps its row no longer once the hour has passed.
    site = _on_wifi_and_wired(home_site)
    site.speakers["192.0.2.12"].network_info = site.speakers["192.0.2.11"].network_info
    settings = _settings(tmp_path)
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        _pass(site, settings, kind=PassKind.SITE, wifi_set=db)
        both = _wifi_ids(db)
        site.list_only("192.0.2.12")
        site.speakers["192.0.2.11"].reachable = False
        within = _pass(site, settings, kind=PassKind.SITE, wifi_set=db, now=NOW + SITE_S)
        kept = _wifi_ids(db)
        _pass(site, settings, kind=PassKind.SITE, wifi_set=db, now=NOW + SET_RETIRE_AFTER_S + SITE_S)
        after = _wifi_ids(db)
    assert both == ["F0F000000003", "F0F00000000D"]
    assert within.site.read_at_last_known_address == ("F0F000000003",)
    assert kept == both
    assert after == ["F0F00000000D"]
