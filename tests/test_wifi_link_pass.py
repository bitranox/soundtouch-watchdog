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
    link_policy,
    pass_config,
)
from soundtouch_watchdog.adapters.memory.serve import ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock
from soundtouch_watchdog.adapters.memory.wifi import SharedStop
from soundtouch_watchdog.adapters.memory.wifi_set import RecordingWifiSet
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.live_status import Standing, live_status
from soundtouch_watchdog.application.watch_pass import PassKind, PassPorts, run_pass
from soundtouch_watchdog.application.wifi_link import LinkWatch
from soundtouch_watchdog.application.wifi_set import WifiSetRecorder
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.findings import SITE_SUBJECT, FindingKind
from soundtouch_watchdog.domain.policy import UnreachableScope, record_delivery
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wifi import SshOutcome
from soundtouch_watchdog.domain.wifi_link import LinkPolicy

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
        self.wifi_set: WifiSetRecorder | None = None

    def hour(self, now: int, *, lost_minutes: int, device: str = ONE) -> None:
        """The hour before ``now`` with its latest minutes lost."""
        times = range(now - 3540, now + 60, 60)
        self.hours[device] = [lost(ts) if ts > now - lost_minutes * 60 else reading(ts) for ts in times]

    def run(self, now: int, *, kind: PassKind = PassKind.SITE) -> PassOutcome:
        store = state_store_opener(clock=FixedClock(now))(self.settings, create=True)
        opener = site_opener(transport=self.site.transport(), clock=FixedClock(now))
        config = pass_config(self.settings, notifiers=self.notifiers)
        with opener(self.settings) as access:
            ports = PassPorts(links=self.watch, wifi_set=self.wifi_set)
            outcome = run_pass(access, store, kind=kind, config=config, ports=ports)
        folded = outcome.folded
        with store.lock():
            state = store.load()
            keys = record_delivery(
                state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=now
            )
            store.save(replace(state, watch=replace(state.watch, keys=keys)))
        return outcome

    def standing(self, outcome: PassOutcome, key: AlertKey) -> Standing:
        """What the status page is told of one fault after that pass."""
        store = state_store_opener(clock=FixedClock(outcome.now))(self.settings, create=True)
        with store.lock():
            state = store.load()
        config = pass_config(self.settings, notifiers=self.notifiers)
        shown = live_status(outcome, state, passes=config, site_pass_s=STEP)
        return next(each.standing for each in shown.findings if (each.kind, each.subject) == (key.kind, key.subject))

    def forget(self, device: str) -> None:
        """Drop what the watchdog knows of a speaker, as ``accept`` does for a retired one."""
        store = state_store_opener(clock=FixedClock(NOW))(self.settings, create=True)
        with store.lock():
            state = store.load()
            kept = {each: known for each, known in state.watch.baselines.items() if each != device}
            store.save(replace(state, watch=replace(state.watch, baselines=kept)))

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


def test_an_hour_with_too_many_gaps_no_longer_holds_the_unreachable_alert_back(world: _World) -> None:
    world.site.speakers[FIRST_IP].reachable = False
    for n in (1, 2, 3):
        world.hour(NOW + n * STEP, lost_minutes=30)
        assert DOWN not in world.run(NOW + n * STEP).folded.alerts
    # The sampler stored only a few minutes of this hour: enough to see it, too few to judge it.
    now = NOW + 4 * STEP
    world.hours[ONE] = [lost(ts) for ts in range(now - 900, now + 60, 60)]
    assert DOWN in world.run(now).folded.alerts


def test_a_retired_speaker_raises_no_alert_from_the_samples_it_left(world: _World) -> None:
    del world.site.speakers[FIRST_IP]
    world.forget(ONE)
    for n in range(1, 9):
        world.hour(NOW + n * STEP, lost_minutes=60)
        folded = world.run(NOW + n * STEP).folded
        assert ONE not in {key.subject for key in folded.keys if key.kind is K.WIFI_LINK}


def test_a_retired_speaker_raises_no_alert_while_the_service_is_down_either(world: _World) -> None:
    del world.site.speakers[FIRST_IP]
    world.forget(ONE)
    world.site.service_up = False
    world.hour(NOW + STEP, lost_minutes=60)
    assert LINK not in world.run(NOW + STEP).folded.keys


def test_without_the_device_list_a_known_speaker_is_judged(world: _World) -> None:
    world.site.service_up = False
    world.hour(NOW + STEP, lost_minutes=30)
    assert LINK in world.run(NOW + STEP).folded.keys


def _listed_by_address_and_away(world: _World) -> None:
    world.site.list_devices({FIRST_IP: {}, SECOND_IP: {"info": {"device_id": TWO, "name": "Speaker 2"}}})
    world.site.speakers[FIRST_IP].reachable = False


def test_a_known_speaker_listed_by_its_address_alone_is_told_once_when_it_is_away(world: _World) -> None:
    _listed_by_address_and_away(world)
    alerts: list[AlertKey] = []
    for n in (1, 2):
        world.hour(NOW + n * STEP, lost_minutes=0)
        alerts += world.run(NOW + n * STEP).folded.alerts
    assert alerts == [DOWN]


def test_the_link_holds_the_alert_of_a_speaker_listed_by_its_address_alone_back(world: _World) -> None:
    _listed_by_address_and_away(world)
    alerts: list[AlertKey] = []
    for n in range(1, 4):
        world.hour(NOW + n * STEP, lost_minutes=30)
        alerts += world.run(NOW + n * STEP).folded.alerts
    assert alerts == [LINK]


def test_a_silent_speaker_listed_by_its_address_alone_stays_in_the_wifi_set(world: _World) -> None:
    stored = RecordingWifiSet()
    world.wifi_set = WifiSetRecorder(stored, tz=None)
    world.run(NOW + STEP)
    _listed_by_address_and_away(world)
    # Longer than the set keeps a speaker nobody lists.
    for n in range(2, 12):
        world.run(NOW + n * STEP)
    assert ONE in {speaker.device_id for speaker in stored.wifi_speakers().speakers}


def test_a_first_pass_over_speakers_listed_by_address_alone_owes_its_summary(
    home_site: FakeSite, tmp_path: Path
) -> None:
    home_site.list_devices({FIRST_IP: {}, SECOND_IP: {}})
    assert _World(home_site, _settings(tmp_path)).run(NOW).first_pass_summary_since == NOW


def test_the_sites_count_ends_while_the_only_one_away_is_covered_and_listed_by_its_address(world: _World) -> None:
    alerts = world.settings.alerts.model_copy(update={"unreachable_scope": UnreachableScope.SITE})
    world.settings = world.settings.model_copy(update={"alerts": alerts})
    _listed_by_address_and_away(world)
    site = AlertKey(K.UNREACHABLE, SITE_SUBJECT)
    world.hour(NOW + STEP, lost_minutes=0)
    assert site in world.run(NOW + STEP).folded.keys
    world.hour(NOW + 2 * STEP, lost_minutes=30)
    assert site not in world.run(NOW + 2 * STEP).folded.keys


def test_a_new_speaker_listed_by_its_address_alone_is_judged(world: _World) -> None:
    world.forget(ONE)
    world.site.list_devices({FIRST_IP: {}, SECOND_IP: {"info": {"device_id": TWO, "name": "Speaker 2"}}})
    world.hour(NOW + STEP, lost_minutes=30)
    assert LINK in world.run(NOW + STEP).folded.keys


def test_a_pass_whose_device_list_is_empty_neither_ends_nor_repeats_an_alert(world: _World) -> None:
    # The service answers with an empty list for a moment after it was restarted.
    world.forget(ONE)
    world.hour(NOW + STEP, lost_minutes=30)
    assert world.run(NOW + STEP).folded.alerts == (LINK,)
    world.forget(ONE)
    listed = world.site.speakers.pop(FIRST_IP)
    world.hour(NOW + 2 * STEP, lost_minutes=30)
    assert LINK in world.run(NOW + 2 * STEP).folded.keys
    world.site.speakers[FIRST_IP] = listed
    world.hour(NOW + 3 * STEP, lost_minutes=30)
    assert LINK not in world.run(NOW + 3 * STEP).folded.alerts


def test_an_alert_of_a_retired_speaker_ends_once_the_wi_fi_set_drops_it(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    world.run(NOW + STEP)
    del world.site.speakers[FIRST_IP]
    world.forget(ONE)
    world.samples.in_set = (TWO,)
    assert LINK not in world.run(NOW + 2 * STEP).folded.keys


def test_a_known_speaker_the_list_no_longer_names_is_judged(world: _World) -> None:
    del world.site.speakers[FIRST_IP]
    world.hour(NOW + STEP, lost_minutes=30)
    assert LINK in world.run(NOW + STEP).folded.keys


def test_an_alert_calls_the_speaker_by_its_name(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    outcome = world.run(NOW + STEP)
    assert outcome.folded.keys[LINK].subject_name not in {"", ONE}


def test_a_speaker_excluded_by_name_is_not_judged(world: _World) -> None:
    world.hour(NOW + STEP, lost_minutes=30)
    name = world.run(NOW + STEP).folded.keys[LINK].subject_name
    wifi = world.settings.wifi.model_copy(update={"exclude": (name,)})
    world.settings = world.settings.model_copy(update={"wifi": wifi})
    assert LINK not in world.run(NOW + 2 * STEP).folded.keys


def test_a_pass_warns_of_a_notifier_that_hears_of_no_link(world: _World, caplog: pytest.LogCaptureFixture) -> None:
    world.settings = world.settings.model_copy(
        update={"messages": every_message({"email": {"muted_kinds": ["wifi-link"]}})}
    )
    world.run(NOW + STEP)
    assert "wifi-link is switched off for email" in caplog.text


def test_each_setting_reaches_the_rule() -> None:
    wifi = WifiSettings(enabled=True, link_back_minutes=7, sample_interval_s=300, exclude=("Kitchen",))
    rule = link_policy(WatchdogSettings(thresholds=Thresholds(wifi_link=33), wifi=wifi))
    assert rule == LinkPolicy(lost_minutes=33, back_minutes=7, interval_s=300, exclude=frozenset({"Kitchen"}))


def test_the_status_calls_a_put_off_alert_watched_and_not_confirming(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    alerts = AlertSettings(site="home", confirm_hold_s=120, timezone="UTC", min_interval_s=0)
    world = _World(home_site, _settings(tmp_path, alerts=alerts))
    world.hour(NOW, lost_minutes=0)
    world.run(NOW)
    home_site.speakers[FIRST_IP].reachable = False
    standings: list[Standing] = []
    for n in range(1, 5):
        world.hour(NOW + n * STEP, lost_minutes=30)
        standings.append(world.standing(world.run(NOW + n * STEP), DOWN))
    # Seen once; then its hold runs; then the link alert, told by now, puts it off.
    assert standings == [Standing.WATCHED, Standing.CONFIRMING, Standing.WATCHED, Standing.WATCHED]


def test_a_put_off_alert_is_watched_at_the_very_end_of_its_hold(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    alerts = AlertSettings(site="home", confirm_hold_s=120, timezone="UTC", min_interval_s=0)
    world = _World(home_site, _settings(tmp_path, alerts=alerts))
    world.hour(NOW, lost_minutes=0)
    world.run(NOW)
    home_site.speakers[FIRST_IP].reachable = False
    for n in (1, 2):
        world.hour(NOW + n * STEP, lost_minutes=30)
        world.run(NOW + n * STEP)
    # The recheck comes exactly when the hold ends.
    ends = NOW + 2 * STEP + 120
    world.hour(ends, lost_minutes=30)
    assert world.standing(world.run(ends, kind=PassKind.RECHECK), DOWN) == Standing.WATCHED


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


def test_a_recheck_that_finds_the_speaker_on_a_cable_confirms_no_link_alert(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A recheck does not record the Wi-Fi set, so the samples of the speaker are still read.
    home_site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    alerts = AlertSettings(site="home", confirm_hold_s=120, timezone="UTC", min_interval_s=0)
    world = _World(home_site, _settings(tmp_path, alerts=alerts))
    world.hour(NOW, lost_minutes=30)
    assert LINK in world.run(NOW).folded.pending
    home_site.speakers[FIRST_IP].network_info = (FIXTURES / "network_info_wired.xml").read_bytes()
    world.hour(NOW + 120, lost_minutes=32)
    assert world.run(NOW + 120, kind=PassKind.RECHECK).folded.alerts == ()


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
    # The sampler runs on its own thread: on a plain ClockedStop it would use up the loop's waits.
    services.serve_loop(settings, notifiers=(ntfy,)).run(SharedStop(FakeClock(NOW), waits=1))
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
