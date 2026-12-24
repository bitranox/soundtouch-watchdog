"""``serve`` sends the daily Wi-Fi report with the next pass once it is due, and settles its day in the state.

The loop runs on the real state store in ``tmp_path`` with the serve doubles; its passes run on a
fake clock, one an hour, and the samples come from memory.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import logging
import smtplib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email import policy
from email.parser import BytesParser
from typing import IO, TYPE_CHECKING, Any

import pytest
from wifi_samples import SPEAKER, StoredSamples, reading

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    MessagesSettings,
    NtfyMessageSwitchSettings,
    StateSettings,
    Thresholds,
    WatchdogSettings,
    WifiSettings,
    delivery_budget_s,
    serve_config,
    state_file,
    wifi_report_config,
)
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.memory.access_points import NamedAccessPoints
from soundtouch_watchdog.adapters.memory.serve import (
    ClockedStop,
    RecordingTimers,
    ServeDoubles,
    SpyHeartbeat,
    SpyNotifier,
)
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.notifiers.email import EmailNotifier
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.wifi_report import WifiReporter, WifiReportPorts
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiReportTooSlowError, WifiStoreError
from soundtouch_watchdog.domain.notify import SendOutcome
from soundtouch_watchdog.domain.wifi_report import SignalLevel, SignalLimits

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from btx_lib_mail.lib_mail import DeliveryOptions

    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

pytestmark = pytest.mark.os_agnostic

HOUR = 3600
TODAY = date(2026, 9, 28)
YESTERDAY = date(2026, 9, 27)


def _utc(day: date, hour: int) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=UTC).timestamp())


@dataclass
class Rig:
    """One serve loop on a fake clock, with what it sent about the report and when."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore
    samples: StoredSamples = field(default_factory=StoredSamples)
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    heartbeat: SpyHeartbeat = field(default_factory=SpyHeartbeat)
    limits: SignalLimits | None = None
    reports: list[tuple[datetime, str]] = field(default_factory=list[tuple[datetime, str]])
    taken: list[tuple[datetime, str]] = field(default_factory=list[tuple[datetime, str]])

    def notifier(self, **changed: Any) -> SpyNotifier:
        """A notifier whose reports are noted with the hour they came."""

        def note(message: Message) -> None:
            self.taken.append((datetime.fromtimestamp(self.clock.now(), tz=UTC), message.body))
            if "Wi-Fi 20" in message.subject:
                self.reports.append((datetime.fromtimestamp(self.clock.now(), tz=UTC), message.subject))

        return SpyNotifier("email", on_send=note, **changed)

    def run(
        self, *, passes: int, notifier: Notifier | None = None, others: tuple[Notifier, ...] = (), sampling: bool = True
    ) -> None:
        """Run ``passes`` passes, the first one now, one an hour or as the settings say."""
        told = (notifier if notifier is not None else self.notifier(), *others)
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = WifiReportPorts(open_samples=self.samples, names=None)
        config = wifi_report_config(self.settings)
        if self.limits is not None:
            config = dataclasses.replace(config, limits=self.limits)
        serve_ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=told,
            clock=self.clock,
            heartbeat=self.heartbeat,
            wifi_report=WifiReporter(config, ports) if sampling else None,
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=_no_exit, monotonic=ManualMonotonic())
        loop = ServeLoop(
            serve_ports,
            serve_config(self.settings, notifiers=[n.name for n in told]),
            seams=ServeSeams(deadline=deadline),
        )
        loop.run(ClockedStop(self.clock, waits=passes - 1))

    def restart(self, *, at: int, passes: int, wifi: WifiSettings | None = None) -> None:
        """Start serve anew on the same state with its clock at ``at``, and ``wifi`` settings changed meanwhile."""
        self.clock = FakeClock(at)
        self.store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        if wifi is not None:
            self.settings = self.settings.model_copy(update={"wifi": wifi})
        self.run(passes=passes)

    def keep(self, **changed: Any) -> None:
        """Change the stored state before the loop starts."""
        with self.store.lock():
            self.store.save(dataclasses.replace(self.store.load(), **changed))

    def stored(self) -> StoredState:
        """The state as the loop left it."""
        with self.store.lock():
            return self.store.load()

    @property
    def hours(self) -> list[str]:
        """When each report was sent."""
        return [f"{sent:%d %H}" for sent, _ in self.reports]


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _rig(
    site: FakeSite, tmp_path: Path, *, at: int, min_interval_s: int = 0, pass_s: int = HOUR, **changed: Any
) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=pass_s, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=min_interval_s),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=True),
        **changed,
    )
    clock = FakeClock(at)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    samples = StoredSamples({SPEAKER: [reading(_utc(day, 8)) for day in (YESTERDAY, TODAY)]})
    return Rig(site=site, settings=settings, clock=clock, store=store, samples=samples)


def test_switched_on_at_nine_the_first_report_comes_at_seven_the_next_morning(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 9))
    rig.run(passes=25)
    assert rig.hours == ["29 07"]
    assert "Wi-Fi 2026-09-28: Speaker A lost 0 slow 0" in rig.reports[0][1]
    assert rig.stored().wifi_reported_day == TODAY


def test_switched_on_at_six_the_first_report_comes_at_seven_the_same_morning(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6))
    rig.run(passes=4)
    assert rig.hours == ["28 07"]
    assert "Wi-Fi 2026-09-27" in rig.reports[0][1]


def test_after_two_days_without_serve_one_report_comes_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 9))
    rig.keep(wifi_reported_day=date(2026, 9, 25))
    rig.run(passes=5)
    assert rig.hours == ["28 09"]
    assert "Wi-Fi 2026-09-27" in rig.reports[0][1]


def test_report_at_moved_later_the_same_day_does_not_send_that_day_s_report_again(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.run(passes=1)
    rig.restart(at=_utc(TODAY, 8), passes=1, wifi=WifiSettings(enabled=True, report_at="09:00"))
    rig.restart(at=_utc(TODAY, 9), passes=1)
    assert rig.hours == ["28 07"]


def test_a_clock_some_hours_behind_after_a_restart_does_not_send_the_report_again(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.run(passes=1)
    rig.restart(at=_utc(TODAY, 5), passes=1)
    rig.restart(at=_utc(TODAY, 10), passes=2)
    assert rig.hours == ["28 07"]
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_while_sampling_is_off_three_days_owe_nothing_and_leave_the_state_as_it_was(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6))
    rig.run(passes=72, sampling=False)
    assert rig.reports == []
    assert rig.samples.opened == 0
    assert "wifi_reported_day" not in json.loads(rig.store.path.read_text(encoding="utf-8"))


def test_a_site_that_ran_without_sampling_gets_its_first_report_the_morning_after_it_is_on(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    # An alert waits for confirmation throughout (the monotonic clock stands still): look at it once an hour.
    alerts = rig.settings.alerts.model_copy(update={"confirm_hold_s": HOUR})
    rig.settings = rig.settings.model_copy(update={"alerts": alerts})
    rig.run(passes=3, sampling=False)
    assert rig.stored().wifi_reported_day is None
    # Nothing else is due in these passes, so the day alone is what gets the state written.
    rig.run(passes=48)
    assert rig.hours == ["29 07", "30 07"]


class _FullDiskAfterTheReport(FileStateStore):
    """The real store on a disk that is full for the first ``fails`` saves after the report went out."""

    rig: Rig
    fails: int = 2

    def save(self, state: StoredState) -> None:
        if self.rig.reports and self.fails:
            self.fails -= 1
            raise OSError(errno.ENOSPC, "No space left on device")
        super().save(state)


def test_a_report_whose_day_could_not_be_saved_is_not_sent_again(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    disk = _FullDiskAfterTheReport(rig.store.path, clock=rig.clock, create=True)
    disk.rig = rig
    rig.store = disk
    rig.run(passes=5)
    assert disk.fails == 0
    assert rig.hours == ["28 07"]
    assert rig.samples.opened == 1
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_a_report_no_notifier_carries_is_not_built_and_no_day_is_kept(home_site: FakeSite, tmp_path: Path) -> None:
    switched_off = MessagesSettings.model_validate({"email": {"wifi_report": False}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=switched_off)
    rig.run(passes=30)
    assert rig.reports == []
    assert rig.samples.opened == 0
    assert rig.stored().wifi_reported_day is None


def test_the_report_neither_waits_for_the_message_an_hour_before_it_nor_holds_the_next_one(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), min_interval_s=3 * HOUR)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    # The first pass's summary goes out at 06 and shuts the message floor until 09.
    rig.run(passes=3)
    assert rig.hours == ["28 07"]
    assert rig.stored().wifi_reported_day == YESTERDAY
    assert rig.stored().message_floors["email"].last_sent_at == _utc(TODAY, 6)


def test_a_report_the_notifier_failed_to_take_sits_out_one_pass_and_is_sent_again_without_a_new_read(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    failing = rig.notifier()
    failing.on_send = _failing_from_the_report_on(failing, rig)
    rig.run(passes=3, notifier=failing)
    assert rig.hours == ["28 07", "28 09"]
    assert rig.samples.opened == 1
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)


@dataclass
class _RefusingOne:
    """An SMTP relay that refuses one of two recipients from the second mail on (the start message has to arrive)."""

    mails: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        if recipient == "gone@example.com" and len(self.mails) >= 2:
            raise smtplib.SMTPRecipientsRefused({recipient: (550, b"no such user")})
        mail = BytesParser(policy=policy.default).parsebytes(message.read())
        self.mails.append((recipient, str(mail["Subject"])))


def test_a_recipient_that_got_the_report_is_not_sent_it_again_because_another_was_refused(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _RefusingOne()
    config = EmailConfig(
        smtphosts=["smtp.example.com"],
        from_address="w@example.com",
        recipients=["owner@example.com", "gone@example.com"],
    )
    with caplog.at_level(logging.INFO):
        rig.run(passes=3, notifier=EmailNotifier(config, budget_s=30, transport=relay))
    subjects = [subject for recipient, subject in relay.mails if recipient == "owner@example.com"][1:]
    # What rode with the report stays owed as without it, and is sent again alone.
    assert ["Wi-Fi 2026-09-27" in subject for subject in subjects] == [True, False, False]
    assert rig.stored().wifi_reported_day == YESTERDAY
    assert rig.stored().notifier_health.streaks["email"].failures == 3
    said = [r.getMessage() for r in caplog.records if "Wi-Fi report" in r.getMessage()]
    assert said == [
        "pass: the Wi-Fi report for 2026-09-27 reached 1 of 2 recipients (email) though the send failed; "
        "it is not sent again"
    ]


def _failing_from_the_report_on(notifier: SpyNotifier, rig: Rig) -> Any:
    # The start message has to arrive, or serve ends.
    note = notifier.on_send

    def send(message: Message) -> None:
        if note is not None:
            note(message)
        notifier.fails_with = "the mail host is away" if rig.reports else None

    return send


def test_samples_that_cannot_be_read_are_a_warning_and_the_report_comes_once_they_can(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.refuses = WifiStoreError("database is locked", fault=StoreFault.BUSY)

    def readable_from_the_third_open() -> None:
        if rig.samples.opened == 3:
            rig.samples.refuses = None

    rig.samples.on_open = readable_from_the_third_open
    with caplog.at_level(logging.WARNING):
        rig.run(passes=4)
    assert rig.hours == ["28 09"]
    assert sum("stays owed" in record.getMessage() for record in caplog.records) == 1
    assert rig.stored().failing_passes.consecutive == 0


def test_the_deadline_grows_by_the_report_s_budget_before_the_samples_are_read(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    at_open: list[str] = []
    rig.samples.on_open = lambda: at_open.append(rig.timers.events[-1])
    rig.run(passes=1, notifier=rig.notifier(budget_s=60))
    [running] = at_open
    # One wave more for the site's streams; what matters is what was added to the pass's own.
    pass_s = float(rig.timers.events[rig.timers.events.index(running) - 2].rsplit(" ", 1)[-1])
    assert float(running.rsplit(" ", 1)[-1]) - pass_s == 60 + 25


def test_the_settings_budget_covers_what_serve_adds() -> None:
    sampling = WatchdogSettings(wifi=WifiSettings(enabled=True))
    reporter = WifiReporter(
        wifi_report_config(sampling), WifiReportPorts(open_samples=StoredSamples(), names=NamedAccessPoints())
    )
    assert delivery_budget_s(sampling) - delivery_budget_s(WatchdogSettings()) == reporter.budget_s


def test_a_pass_interval_the_report_no_longer_fits_in_is_refused_and_says_why() -> None:
    intervals = Intervals(site_pass_s=380, station_pass_s=86_400, pass_deadline_s=300)
    WatchdogSettings(intervals=intervals)
    with pytest.raises(ValueError, match=r"100 s: .* and 30 s to build the Wi-Fi report while wifi.enabled is on"):
        WatchdogSettings(intervals=intervals, wifi=WifiSettings(enabled=True))


def test_with_sampling_on_serve_is_wired_to_the_report_and_without_it_to_none(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    services = build_testing(site=home_site, now=rig.clock.now(), doubles=ServeDoubles())
    assert services.serve_loop(rig.settings, notifiers=(SpyNotifier("email"),)).ports.wifi_report is not None
    off = rig.settings.model_copy(update={"wifi": WifiSettings()})
    assert services.serve_loop(off, notifiers=(SpyNotifier("email"),)).ports.wifi_report is None


# --- the report never costs an alert ------------------------------------------------------------

REPORT = "Wi-Fi 20"
#: Speaker B of the site, whose loss is the alert these tests wait for.
SPEAKER_B = "192.0.2.12"


@dataclass
class _Relay:
    """A mail relay that answers 552 to every mail with the report in it, and takes the others."""

    clock: FakeClock
    name: str = "email"
    budget_s: float = 0.0
    refusing: bool = True
    tried: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])
    taken: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def send(self, message: Message) -> SendOutcome:
        now = f"{datetime.fromtimestamp(self.clock.now(), tz=UTC):%d %H:%M}"
        with_report = REPORT in message.subject
        self.tried.append((now, with_report))
        if with_report and self.refusing:
            return SendOutcome.failed("552 message content rejected")
        self.taken.append((now, f"{message.subject}\n{message.body}"))
        return SendOutcome.sent()

    @property
    def report_tries(self) -> list[str]:
        """When it was given the report."""
        return [at for at, with_report in self.tried if with_report]

    def alerted(self, about: str) -> list[str]:
        """When it took a message that says ``about``."""
        return [at for at, text in self.taken if about in text]


#: ntfy leaves the report out unless its switch is on.
BOTH_CARRY = MessagesSettings(ntfy=NtfyMessageSwitchSettings(wifi_report=True))


def _alerting_at_once(rig: Rig) -> Rig:
    """``rig`` without the hold before an alert, which these tests' still monotonic clock never ends."""
    alerts = rig.settings.alerts.model_copy(update={"confirm_hold_s": 0})
    rig.settings = rig.settings.model_copy(update={"alerts": alerts})
    return rig


def _with_an_alert_due(site: FakeSite, tmp_path: Path, **changed: Any) -> Rig:
    """A rig that has run once, owes a report, and whose next pass finds Speaker B gone."""
    rig = _alerting_at_once(_rig(site, tmp_path, at=_utc(TODAY, 9), thresholds=Thresholds(unreachable=1), **changed))
    rig.run(passes=1)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.clock.advance(rig.settings.intervals.site_pass_s)
    site.speakers[SPEAKER_B].reachable = False
    return rig


def test_a_notifier_that_refuses_the_report_gets_the_alert_with_the_next_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    relay = _Relay(rig.clock)
    with caplog.at_level(logging.WARNING):
        rig.run(passes=4, notifier=relay)
    assert relay.report_tries == ["28 10:00", "28 12:00"]
    assert relay.alerted("unreachable") == ["28 11:00"]
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)
    said = [r.getMessage() for r in caplog.records if "without the report" in r.getMessage()]
    assert (
        said
        == ["pass: email did not take the Wi-Fi report for 2026-09-27; its next message goes without the report"] * 2
    )


def test_a_notifier_that_took_the_report_is_not_kept_from_it_by_one_that_refuses_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path, messages=BOTH_CARRY)
    relay, other = _Relay(rig.clock), _Relay(rig.clock, name="ntfy", refusing=False)
    rig.run(passes=24, notifier=relay, others=(other,))
    # The other one settles each day, so each day's report is refused once.
    assert relay.report_tries == ["28 10:00", "29 07:00"]
    # An alert one notifier took is settled, whatever the message carried; the reminder reaches both.
    assert relay.alerted("unreachable")[0] == "28 16:00"
    assert other.report_tries == ["28 10:00", "29 07:00"]
    assert other.alerted("unreachable")[0] == "28 10:00"
    assert rig.stored().wifi_reported_day == TODAY


def test_a_notifier_that_leaves_the_report_out_gets_its_alert_beside_one_that_is_sent_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    relay, other = _Relay(rig.clock, refusing=False), _Relay(rig.clock, name="ntfy")
    rig.run(passes=1, notifier=relay, others=(other,))
    assert relay.report_tries == ["28 10:00"]
    assert other.report_tries == []
    assert other.alerted("unreachable") == ["28 10:00"]


def test_a_new_day_s_report_goes_to_the_notifiers_that_are_not_waiting(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=86_400, messages=BOTH_CARRY)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay, other = _Relay(rig.clock), _Relay(rig.clock, name="ntfy", refusing=False)
    rig.clock.advance(HOUR)
    rig.run(passes=24, notifier=relay, others=(other,))
    assert relay.report_tries == ["28 08:00"]
    assert other.report_tries == ["28 08:00", "29 07:00"]


def test_each_notifier_that_refuses_the_report_waits_on_its_own(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _with_an_alert_due(home_site, tmp_path, messages=BOTH_CARRY)
    relays = _Relay(rig.clock), _Relay(rig.clock, name="ntfy")
    rig.run(passes=2, notifier=relays[0], others=relays[1:])
    for relay in relays:
        assert relay.report_tries == ["28 10:00"]
        assert relay.alerted("unreachable") == ["28 11:00"]


def test_a_refused_report_is_tried_once_in_the_hourly_interval_and_a_restart_tries_once_more(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _Relay(rig.clock)
    rig.run(passes=14, notifier=relay)
    assert relay.report_tries == ["28 07:00", "28 08:00", "28 09:00"]
    rig.clock.advance(600)
    rig.run(passes=6, notifier=relay)
    assert relay.report_tries == ["28 07:00", "28 08:00", "28 09:00", "28 09:20"]


def test_a_new_report_day_does_not_shorten_the_wait_after_a_refusal(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), min_interval_s=3 * HOUR)
    rig.keep(wifi_reported_day=date(2026, 9, 25))
    relay = _Relay(rig.clock)
    rig.run(passes=5, notifier=relay)
    # Due anew at 07 for the next day, and still not before 09.
    assert relay.report_tries == ["28 06:00", "28 09:00"]


def test_a_refused_report_reaches_the_owner_once_the_notifier_takes_it(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _Relay(rig.clock)
    rig.run(passes=3, notifier=relay)
    rig.clock.advance(600)
    relay.refusing = False
    caplog.clear()
    rig.run(passes=9, notifier=relay)
    assert relay.alerted(REPORT) == ["28 07:30"]
    assert rig.stored().wifi_reported_day == YESTERDAY
    assert rig.samples.opened == 2
    assert not [record for record in caplog.records if "without the report" in record.getMessage()]


@dataclass
class _ReplyLost:
    """An SMTP relay that delivers every mail, and whose reply to it never comes once ``lost`` is set."""

    lost: bool = False
    inbox: list[str] = field(default_factory=list[str])

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        del host, sender, recipient, delivery
        self.inbox.append(str(BytesParser(policy=policy.default).parsebytes(message.read())["Subject"]))
        if self.lost:
            raise TimeoutError("timed out waiting for the reply to the end of data")


def test_a_relay_whose_reply_is_lost_delivers_one_copy_of_the_report_an_hour(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _ReplyLost()
    config = EmailConfig(smtphosts=["smtp.example.com"], from_address="w@example.com", recipients=["o@example.com"])

    # The start message has to arrive, or serve ends.
    def lose_from_the_report_on() -> None:
        relay.lost = True

    rig.samples.on_open = lose_from_the_report_on
    rig.run(passes=6 + 10, notifier=EmailNotifier(config, budget_s=30, transport=relay))
    assert sum(REPORT in subject for subject in relay.inbox) == 2


def test_the_heartbeat_stops_for_the_pass_whose_report_was_refused_and_goes_on_without_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.run(passes=7, notifier=_Relay(rig.clock))
    # Seven passes, of which 07:00 and 08:00 had the report refused.
    assert rig.heartbeat.beats == 5


def test_a_notifier_that_takes_nothing_but_the_refused_report_is_reported_as_failing(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _alerting_at_once(_rig(home_site, tmp_path, at=_utc(TODAY, 6), min_interval_s=HOUR, pass_s=600))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _Relay(rig.clock)
    rig.run(passes=6 * 5, notifier=relay)
    assert relay.report_tries[:3] == ["28 07:00", "28 08:00", "28 09:00"]
    [first, *_] = relay.alerted("email notifier")
    assert first == "28 09:10"


class _Unwordable(SignalLimits):
    """Limits that fold a report and cannot be put into words."""

    def ranges(self) -> tuple[tuple[SignalLevel, str], ...]:
        """Raise, as a defect in the text would."""
        raise LookupError("no words, see https://user:secret@example.com/path?token=1")


def _cannot_start_a_thread(rig: Rig) -> None:
    rig.samples.refuses = RuntimeError("can't start new thread, see https://user:secret@example.com/path?token=1")


def _cannot_be_worded(rig: Rig) -> None:
    rig.limits = _Unwordable()


@pytest.mark.parametrize("breaks", [_cannot_start_a_thread, _cannot_be_worded], ids=["built", "composed"])
def test_an_error_while_the_report_is_made_leaves_the_alert_alone_and_is_logged_once_a_day(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, breaks: Callable[[Rig], None]
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    breaks(rig)
    with caplog.at_level(logging.WARNING):
        rig.run(passes=24)
    [alerted, *_] = [f"{sent:%d %H}" for sent, body in rig.taken if "unreachable" in body]
    assert alerted == "28 10"
    assert rig.reports == []
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)
    assert rig.stored().failing_passes.consecutive == 0
    logged = [record for record in caplog.records if "stays owed" in record.getMessage()]
    assert [record.getMessage()[:37] for record in logged] == [
        "the Wi-Fi report for 2026-09-27 could",
        "the Wi-Fi report for 2026-09-28 could",
    ]
    for record in logged:
        assert record.levelno == logging.ERROR
        traceback = str(vars(record)["wifi_report_traceback"])
        assert "Traceback" in traceback
        assert "https://example.com/..." in traceback
        assert "secret" not in traceback + record.getMessage()


def test_a_report_that_could_not_be_worded_is_sent_once_it_can(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.limits = _Unwordable()
    rig.run(passes=2)
    assert rig.reports == []
    rig.limits = None
    rig.run(passes=1)
    assert len(rig.reports) == 1


def test_an_interrupt_while_the_report_is_built_ends_serve(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))

    def interrupted() -> None:
        raise KeyboardInterrupt

    rig.samples.on_open = interrupted
    with pytest.raises(KeyboardInterrupt):
        rig.run(passes=2)


@pytest.mark.parametrize(
    "refusal",
    [WifiStoreError("database is locked", fault=StoreFault.BUSY), WifiReportTooSlowError(25.0), MemoryError()],
    ids=["busy", "too-slow", "unexpected"],
)
def test_a_report_that_cannot_be_built_is_read_once_in_the_hourly_interval(
    home_site: FakeSite, tmp_path: Path, refusal: Exception
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.refuses = refusal
    rig.run(passes=10)
    assert rig.samples.opened == 2
