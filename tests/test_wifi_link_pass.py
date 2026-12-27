"""The ``wifi-link`` alert through a whole pass, and through ``serve`` with the real database."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from api_world import stored_sample
from message_levels import every_message
from wifi_samples import StoredSamples, lost, reading

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    Thresholds,
    WatchdogSettings,
    WifiSettings,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.watch_pass import PassKind, PassPorts, run_pass
from soundtouch_watchdog.application.wifi_link import LinkWatch
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.policy import record_delivery
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wifi import SshOutcome

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.watch_pass import PassOutcome
    from soundtouch_watchdog.domain.wifi import Sample
    from soundtouch_watchdog.domain.wifi_report import Reading

K = FindingKind
NOW = 1_790_519_100
STEP = 600
ONE, TWO = "F0F000000003", "F0F00000000D"
FIRST_IP, SECOND_IP = "192.0.2.11", "192.0.2.12"
LINK, DOWN = AlertKey(K.WIFI_LINK, ONE), AlertKey(K.UNREACHABLE, ONE)
FIXTURES = Path(__file__).parent / "fixtures" / "speaker"


def _settings(tmp_path: Path, **changed: Any) -> WatchdogSettings:
    fields: dict[str, Any] = {
        "service_url": "http://192.0.2.10:8000",
        "clock_tolerance_s": 30 * 86_400,
        "intervals": Intervals(site_pass_s=STEP, station_pass_s=86_400, pass_deadline_s=300),
        "alerts": AlertSettings(site="home", confirm_hold_s=0, timezone="UTC", min_interval_s=0),
        "thresholds": Thresholds(unreachable=2),
        "messages": every_message(),
        "state": StateSettings(directory=str(tmp_path / "state")),
        "wifi": WifiSettings(enabled=True),
    }
    return WatchdogSettings(**{**fields, **changed})


class _World:
    """One site, its samples and the passes over it, each delivered as the serve loop does."""

    def __init__(self, site: FakeSite, settings: WatchdogSettings) -> None:
        self.site, self.settings = site, settings
        self.hours: dict[str, list[Reading]] = {}
        self.samples = StoredSamples(self.hours)
        self.watch = LinkWatch(self.samples)
        self.notifiers: tuple[str, ...] = ("email",)

    def hour(self, now: int, *, lost_minutes: int, device: str = ONE) -> None:
        """The hour before ``now`` with its latest minutes lost."""
        times = range(now - 3540, now + 60, 60)
        self.hours[device] = [lost(ts) if ts > now - lost_minutes * 60 else reading(ts) for ts in times]

    def run(self, now: int, *, kind: PassKind = PassKind.SITE) -> PassOutcome:
        store = state_store_opener(clock=FixedClock(now))(self.settings, create=True)
        opener = site_opener(transport=self.site.transport(), clock=FixedClock(now))
        config = pass_config(self.settings, notifiers=self.notifiers)
        with opener(self.settings) as access:
            outcome = run_pass(access, store, kind=kind, config=config, ports=PassPorts(links=self.watch))
        folded = outcome.folded
        with store.lock():
            state = store.load()
            keys = record_delivery(
                state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=now
            )
            store.save(replace(state, watch=replace(state.watch, keys=keys)))
        return outcome

    def body(self, outcome: PassOutcome) -> str:
        message = outcome.routed["email"].message
        return "" if message is None else message.body


@pytest.fixture
def world(home_site: FakeSite, tmp_path: Path) -> _World:
    for ip in (FIRST_IP, SECOND_IP):
        home_site.speakers[ip].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    world = _World(home_site, _settings(tmp_path))
    world.hour(NOW, lost_minutes=0)
    world.run(NOW)
    return world


def test_a_dropping_link_is_told_once_and_then_that_it_is_fine_again(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=21)
    bad = world.run(NOW + STEP)
    assert bad.folded.alerts == (LINK,)
    assert "21 of 60 Wi-Fi checks failed in the last hour" in world.body(bad)

    world.hour(NOW + 2 * STEP, lost_minutes=30)
    assert world.run(NOW + 2 * STEP).folded.alerts == ()

    world.hour(NOW + 3 * STEP, lost_minutes=0)
    back = world.run(NOW + 3 * STEP)
    assert back.folded.recoveries == (LINK,)
    assert "fine again" in world.body(back)


def test_the_unreachable_alert_waits_for_the_link_and_comes_when_only_it_is_left(world: _World) -> None:
    world.site.speakers[FIRST_IP].reachable = False
    alerts: list[AlertKey] = []
    for n in range(1, 5):
        world.hour(NOW + n * STEP, lost_minutes=30)
        alerts += world.run(NOW + n * STEP).folded.alerts
    assert alerts == [LINK]

    world.hour(NOW + 5 * STEP, lost_minutes=0)
    after = world.run(NOW + 5 * STEP)
    assert (after.folded.recoveries, after.folded.alerts) == ((LINK,), (DOWN,))


def test_when_the_samples_stop_the_unreachable_alert_no_longer_waits(world: _World) -> None:
    world.site.speakers[FIRST_IP].reachable = False
    for n in (1, 2):
        world.hour(NOW + n * STEP, lost_minutes=30)
        assert DOWN not in world.run(NOW + n * STEP).folded.alerts
    assert world.run(NOW + 3 * STEP + 3600).folded.alerts == (DOWN,)


def test_samples_that_cannot_be_read_hold_a_link_alert_as_it_was(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    world.run(NOW + STEP)
    world.samples.refuses = WifiStoreError("database is locked", fault=StoreFault.BUSY)
    blind = world.run(NOW + 2 * STEP)
    assert blind.folded.recoveries == ()
    assert blind.folded.keys[LINK].alerted


def test_a_dropping_link_keeps_no_speaker_from_renewing_what_it_should_hold(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    world.run(NOW + STEP)
    store = state_store_opener(clock=FixedClock(NOW))(world.settings, create=True)
    with store.lock():
        baselines = store.load().watch.baselines
    assert baselines[ONE].taken_at == NOW + STEP


def test_a_speaker_put_on_a_cable_is_fine_again(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    world.run(NOW + STEP)
    world.site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wired.xml").read_bytes()
    world.samples.in_set = ()
    assert world.run(NOW + 2 * STEP).folded.recoveries == (LINK,)


def test_a_notifier_that_gets_no_link_alert_is_told_of_unreachable_at_once(world: _World) -> None:
    # The other notifier takes the link alert, so without the check that one would hold this one back.
    world.notifiers = ("email", "ntfy")
    world.settings = world.settings.model_copy(
        update={"messages": every_message({"email": {"muted_kinds": ["wifi-link"]}})}
    )
    world.site.speakers[FIRST_IP].reachable = False
    alerts: list[AlertKey] = []
    for n in (1, 2):
        world.hour(NOW + n * STEP, lost_minutes=30)
        alerts += world.run(NOW + n * STEP).folded.alerts
    assert alerts == [LINK, DOWN]


def test_with_sampling_off_the_stored_samples_are_not_looked_at(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    world.run(NOW + STEP)
    world.settings = world.settings.model_copy(update={"wifi": WifiSettings(enabled=False)})
    opened = world.samples.opened
    after = world.run(NOW + 2 * STEP)
    assert world.samples.opened == opened
    assert LINK not in after.folded.keys


def test_a_held_link_alert_is_confirmed_by_a_recheck(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    alerts = AlertSettings(site="home", confirm_hold_s=120, timezone="UTC", min_interval_s=0)
    world = _World(home_site, _settings(tmp_path, alerts=alerts))
    world.hour(NOW, lost_minutes=30)
    assert world.run(NOW).folded.alerts == ()
    world.hour(NOW + 120, lost_minutes=32)
    assert world.run(NOW + 120, kind=PassKind.RECHECK).folded.alerts == (LINK,)


@pytest.mark.parametrize(("lost_minutes", "told"), [(20, False), (21, True)])
def test_serve_tells_of_a_link_from_the_real_database(
    home_site: FakeSite, tmp_path: Path, lost_minutes: int, told: bool
) -> None:
    for speaker in home_site.speakers.values():
        speaker.network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    settings = _settings(tmp_path)
    state = Path(settings.state.directory)
    state.mkdir(mode=0o700)
    with WatchdogDb.open(state / DB_FILE_NAME) as db:
        for ts in range(NOW - 3540, NOW + 60, 60):
            sample = replace(stored_sample(ts), device_id=ONE)
            db.write_round([_lost_sample(sample) if ts > NOW - lost_minutes * 60 else sample])
    ntfy = SpyNotifier("ntfy")
    services = build_testing(site=home_site, now=NOW, doubles=ServeDoubles())
    services.serve_loop(settings, notifiers=(ntfy,)).run(ClockedStop(FakeClock(NOW), waits=1))
    said = "\n".join(message.body for message in ntfy.sent)
    assert (f"{lost_minutes} of 60 Wi-Fi checks failed in the last hour" in said) is told


def _lost_sample(sample: Sample) -> Sample:
    unmeasured: dict[str, Any] = dict.fromkeys(
        (
            "connected", "bssid", "ssid", "freq_mhz", "signal_dbm", "signal_avg_dbm", "tx_bitrate_mbit",
            "rx_bitrate_mbit", "tx_retries", "tx_failed", "tx_packets", "rx_packets", "inactive_ms",
        )
    )  # fmt: skip
    return replace(sample, reachable=False, ssh_outcome=SshOutcome.LOST, **unmeasured)
