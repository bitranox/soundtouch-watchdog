"""``serve`` sends the daily Wi-Fi report with the next pass once it is due, and settles its day in the state.

The loop runs on the real state store in ``tmp_path`` with the serve doubles; its passes run on a
fake clock, one an hour, and the samples come from memory.
"""

from __future__ import annotations

import dataclasses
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
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    delivery_budget_s,
    serve_config,
    state_file,
    wifi_report_config,
)
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.memory.access_points import NamedAccessPoints
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.notifiers.email import EmailNotifier
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.wifi_report import WifiReporter, WifiReportPorts
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError

if TYPE_CHECKING:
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
    reports: list[tuple[datetime, str]] = field(default_factory=list[tuple[datetime, str]])

    def notifier(self, **changed: Any) -> SpyNotifier:
        """A notifier whose reports are noted with the hour they came."""

        def note(message: Message) -> None:
            if "Wi-Fi 20" in message.subject:
                self.reports.append((datetime.fromtimestamp(self.clock.now(), tz=UTC), message.subject))

        return SpyNotifier("email", on_send=note, **changed)

    def run(self, *, passes: int, notifier: Notifier | None = None, sampling: bool = True) -> None:
        """Run ``passes`` passes, the first one now, one an hour."""
        told = notifier if notifier is not None else self.notifier()
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = WifiReportPorts(open_samples=self.samples, names=None)
        serve_ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=(told,),
            clock=self.clock,
            wifi_report=WifiReporter(wifi_report_config(self.settings), ports) if sampling else None,
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=_no_exit, monotonic=ManualMonotonic())
        loop = ServeLoop(
            serve_ports, serve_config(self.settings, notifiers=[told.name]), seams=ServeSeams(deadline=deadline)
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


def _rig(site: FakeSite, tmp_path: Path, *, at: int, min_interval_s: int = 0, **changed: Any) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=HOUR, station_pass_s=86_400, pass_deadline_s=300),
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


def test_a_report_the_notifier_failed_to_take_is_sent_again_with_the_next_pass(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    failing = rig.notifier()
    failing.on_send = _failing_from_the_report_on(failing, rig)
    rig.run(passes=3, notifier=failing)
    assert rig.hours == ["28 07", "28 08", "28 09"]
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
