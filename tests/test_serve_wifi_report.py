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
from datetime import UTC, date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from typing import IO, TYPE_CHECKING, Any

import pytest
from message_levels import every_message
from wifi_samples import SPEAKER, StoredSamples, filled, lost, reading

from soundtouch_watchdog.adapters.config.stored_settings import live_settings, run_settings
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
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
from soundtouch_watchdog.adapters.state.settings_file import SettingsFile
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.settings_feed import SettingsFeed
from soundtouch_watchdog.application.wifi_report import WifiReporter, WifiReportPorts
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.errors import StoreFault, WifiReportTooSlowError, WifiStoreError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor
from soundtouch_watchdog.domain.notify import Reached, SendOutcome
from soundtouch_watchdog.domain.wifi_report import SignalLevel, SignalLimits

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from btx_lib_mail.lib_mail import DeliveryOptions

    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message
    from soundtouch_watchdog.domain.wifi_report import Reading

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
    site_name: str | None = None
    monotonic: ManualMonotonic = field(default_factory=ManualMonotonic)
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
        if self.site_name is not None:
            config = dataclasses.replace(config, site=self.site_name)
        serve_ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=told,
            clock=self.clock,
            heartbeat=self.heartbeat,
            wifi_report=WifiReporter(config, ports) if sampling else None,
        )
        names = [n.name for n in told]
        feed = SettingsFeed(
            self.changes,
            lambda values: run_settings(live_settings(self.settings, values, notifiers=names), notifiers=names),
        )
        serve_ports = dataclasses.replace(serve_ports, settings=feed)
        deadline = ProcessDeadline(timers=self.timers, exit_process=_no_exit, monotonic=self.monotonic)
        loop = ServeLoop(
            serve_ports,
            serve_config(self.settings, notifiers=[n.name for n in told]),
            seams=ServeSeams(deadline=deadline),
        )
        loop.run(ClockedStop(self.clock, waits=passes - 1))

    @property
    def changes(self) -> SettingsFile:
        """The settings changed while serve runs."""
        return SettingsFile(self.store.path, clock=self.clock)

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
    changed.setdefault("messages", every_message())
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


def test_a_report_time_moved_while_serve_runs_holds_for_the_same_morning(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6))

    def move(_message: Message) -> None:
        rig.changes.change("wifi.report_at", "09:00")

    # Called with the start message, so the change comes after the loop was built.
    rig.run(passes=6, others=(SpyNotifier("ntfy", on_send=move),))
    assert rig.hours == ["28 09"]


def test_a_report_time_moved_after_the_report_sends_none_for_that_day_again(
    home_site: FakeSite, tmp_path: Path
) -> None:
    levels = every_message({"ntfy": {"wifi_report": "always"}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=levels)

    def move(message: Message) -> None:
        if "Wi-Fi 20" in message.subject:
            rig.changes.change("wifi.report_at", "09:00")

    rig.run(passes=80, others=(SpyNotifier("ntfy", on_send=move),))
    assert rig.clock.now() > _utc(date(2026, 9, 29), 10)
    assert rig.hours == ["28 07", "29 09"]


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


class _FullDiskOnceRead(FileStateStore):
    """The real store on a disk that is full for the first ``fails`` saves after the report was read and dealt with."""

    rig: Rig
    fails: int = 2

    def save(self, state: StoredState) -> None:
        if self.rig.samples.opened and self.fails:
            self.fails -= 1
            raise OSError(errno.ENOSPC, "No space left on device")
        super().save(state)


def test_a_report_whose_day_could_not_be_saved_is_not_sent_again(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    disk = _FullDiskOnceRead(rig.store.path, clock=rig.clock, create=True)
    disk.rig = rig
    rig.store = disk
    rig.run(passes=5)
    assert disk.fails == 0
    assert rig.hours == ["28 07"]
    assert rig.samples.opened == 1
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_a_report_no_notifier_carries_is_not_built_and_no_day_is_kept(home_site: FakeSite, tmp_path: Path) -> None:
    switched_off = every_message({"email": {"wifi_report": False}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=switched_off)
    rig.run(passes=30)
    assert rig.reports == []
    assert rig.samples.opened == 0
    assert rig.stored().wifi_reported_day is None


def test_on_error_a_day_with_nothing_wrong_is_settled_unsent_after_one_read(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    quiet = every_message({"email": {"wifi_report": "on_error"}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=quiet)
    rig.samples.speakers = {SPEAKER: _all_day()}
    with caplog.at_level(logging.INFO):
        rig.run(passes=5)
    assert rig.reports == []
    assert rig.samples.opened == 1
    assert rig.stored().wifi_reported_day == YESTERDAY
    said = [r.getMessage() for r in caplog.records if "is not sent: nothing was wrong" in r.getMessage()]
    assert said == ["pass: the Wi-Fi report for 2026-09-27 is not sent: nothing was wrong, and wifi_report is on_error"]


def _quiet_rig(site: FakeSite, tmp_path: Path, *, at: int, pass_s: int = HOUR) -> Rig:
    levels = every_message({"email": {"wifi_report": "on_error"}})
    rig = _rig(site, tmp_path, at=at, pass_s=pass_s, messages=levels)
    rig.samples.speakers = {SPEAKER: _all_day()}
    return rig


def test_a_quiet_day_is_recorded_by_the_pass_that_judged_it(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 6))
    rig.run(passes=2)
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_a_quiet_day_that_could_not_be_recorded_is_judged_once(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 6))
    disk = _FullDiskOnceRead(rig.store.path, clock=rig.clock, create=True)
    disk.rig = rig
    rig.store = disk
    with caplog.at_level(logging.INFO):
        rig.run(passes=6)
    assert disk.fails == 0
    assert sum("is not sent: nothing was wrong" in r.getMessage() for r in caplog.records) == 1
    assert rig.stored().wifi_reported_day == YESTERDAY


def test_a_quiet_day_ends_the_wait_the_failed_tries_before_it_began(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 7), pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))

    def readable_only_from_half_past_seven_on_the_first_day() -> None:
        readable = _utc(TODAY, 7) + 1800 <= rig.clock.now() < _utc(TODAY, 23)
        rig.samples.refuses = None if readable else WifiStoreError("database is locked", fault=StoreFault.BUSY)

    rig.samples.on_open = readable_only_from_half_past_seven_on_the_first_day
    # The waiting alert makes some passes shorter than ten minutes, so the clock says how far they got.
    rig.run(passes=6 * 48)
    assert _utc(TODAY, 9) + 24 * HOUR < rig.clock.now() < _utc(TODAY, 7) + 48 * HOUR
    assert rig.stored().wifi_reported_day == YESTERDAY
    # An hour of its own on the next day, instead of a note with the first failed try.
    assert _notes(rig) == ["29 08:00"]


def test_on_error_a_day_with_a_dropout_is_sent(home_site: FakeSite, tmp_path: Path) -> None:
    quiet = every_message({"email": {"wifi_report": "on_error"}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=quiet)
    rig.samples.speakers = {SPEAKER: _all_day(lost(_utc(YESTERDAY, 9)))}
    rig.run(passes=5)
    assert rig.hours == ["28 07"]


def _refusing_reports_until(rig: Rig, at: int) -> SpyNotifier:
    notifier = rig.notifier()
    note = notifier.on_send

    def send(message: Message) -> None:
        refused = "Wi-Fi 20" in message.subject and rig.clock.now() < at
        notifier.fails_with = "the mail host is away" if refused else None
        if note is not None and not refused:
            note(message)

    notifier.on_send = send
    return notifier


def test_on_error_a_dropout_nobody_was_told_of_is_sent_with_the_quiet_day_after_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.speakers = {SPEAKER: _all_day(lost(_utc(YESTERDAY, 9)))}
    # An alert about the refusing notifier waits for confirmation throughout: look at it once an hour.
    alerts = rig.settings.alerts.model_copy(update={"confirm_hold_s": HOUR})
    rig.settings = rig.settings.model_copy(update={"alerts": alerts})
    rig.run(passes=30, notifier=_refusing_reports_until(rig, _utc(TODAY, 7) + 24 * HOUR))
    [(_, subject)] = rig.reports
    assert "Wi-Fi 2026-09-28" in subject
    assert rig.stored().wifi_reported_day == TODAY


def test_on_error_a_dropout_whose_report_could_not_be_made_is_sent_with_the_quiet_day_after_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.speakers = {SPEAKER: _all_day(lost(_utc(YESTERDAY, 9)))}

    def readable_from_the_next_report_time_on() -> None:
        locked = rig.clock.now() < _utc(TODAY, 7) + 24 * HOUR
        rig.samples.refuses = WifiStoreError("database is locked", fault=StoreFault.BUSY) if locked else None

    rig.samples.on_open = readable_from_the_next_report_time_on
    rig.run(passes=30)
    assert sum("Wi-Fi 2026-09-28" in subject for _, subject in rig.reports) == 1
    assert rig.stored().wifi_reported_day == TODAY


def test_on_error_a_dropout_already_told_does_not_send_the_quiet_day_after_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.speakers = {SPEAKER: _all_day(lost(_utc(YESTERDAY, 9)))}
    rig.run(passes=30)
    assert rig.hours == ["28 07"]
    assert rig.stored().wifi_reported_day == TODAY


class _DiskFullFromTheReportOn(FileStateStore):
    """The real store on a disk that takes no save between the first report and ``until``."""

    rig: Rig
    until: int

    def save(self, state: StoredState) -> None:
        if self.rig.reports and self.rig.clock.now() < self.until:
            raise OSError(errno.ENOSPC, "No space left on device")
        super().save(state)


def test_on_error_a_dropout_told_while_the_disk_was_full_does_not_send_the_quiet_day_after_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _quiet_rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.speakers = {SPEAKER: _all_day(lost(_utc(YESTERDAY, 9)))}
    disk = _DiskFullFromTheReportOn(rig.store.path, clock=rig.clock, create=True)
    disk.rig, disk.until = rig, _utc(TODAY, 7) + 24 * HOUR
    rig.store = disk
    rig.run(passes=30)
    assert rig.hours == ["28 07"]
    assert rig.stored().wifi_reported_day == TODAY


def test_a_quiet_day_one_notifier_wants_anyway_goes_to_that_one_only(home_site: FakeSite, tmp_path: Path) -> None:
    levels = every_message({"email": {"wifi_report": "always"}, "ntfy": {"wifi_report": "on_error"}})
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), messages=levels)
    rig.samples.speakers = {SPEAKER: _all_day()}
    ntfy = SpyNotifier("ntfy")
    rig.run(passes=5, others=(ntfy,))
    assert rig.hours == ["28 07"]
    assert not [m for m in ntfy.sent if "Wi-Fi 20" in m.subject]
    assert rig.stored().wifi_reported_day == YESTERDAY


def _all_day(*trouble: Reading) -> list[Reading]:
    """A good sample every minute of yesterday, a day longer on both sides for the zone, with ``trouble`` in it."""
    readings = [reading(_utc(YESTERDAY, 8)), *trouble]
    # A day more after today: these days are Vienna's, and today's report covers the host's.
    return list(filled(readings, last=TODAY + timedelta(days=1), days=4))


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
    # What rode with the report is delivered with it: no second and third mail.
    assert ["Wi-Fi 2026-09-27" in subject for subject in subjects] == [True]
    assert rig.stored().wifi_reported_day == YESTERDAY
    assert "email" not in rig.stored().notifier_health.streaks
    said = [r.getMessage() for r in caplog.records if "Wi-Fi report" in r.getMessage()]
    assert said == ["pass: the Wi-Fi report for 2026-09-27 reached 1 of 2 recipients (email); it is not sent again"]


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

    def readable_from_the_second_open() -> None:
        if rig.samples.opened == 2:
            rig.samples.refuses = None

    rig.samples.on_open = readable_from_the_second_open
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
SENT = SendOutcome.sent()
REFUSED = SendOutcome.failed("552 message content rejected")
#: Speaker B of the site, whose loss is the alert these tests wait for.
SPEAKER_B = "192.0.2.12"


@dataclass
class _Relay:
    """A mail relay that answers 552 to every mail with the report in it, and takes the others.

    ``refusal`` is what it answers, ``rest`` what it says to a mail sent again without the report,
    and ``takes_s`` how long each send takes on ``monotonic``.
    """

    clock: FakeClock
    name: str = "email"
    budget_s: float = 60.0
    refusing: bool = True
    refusal: SendOutcome = REFUSED
    rest: SendOutcome = SENT
    takes_s: float = 0.0
    monotonic: ManualMonotonic | None = None
    allowed_s: list[float | None] = field(default_factory=list[float | None])
    tried: list[tuple[str, bool]] = field(default_factory=list[tuple[str, bool]])
    taken: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
        self.allowed_s.append(within_s)
        if self.monotonic is not None:
            self.monotonic.advance(self.takes_s)
        now = f"{datetime.fromtimestamp(self.clock.now(), tz=UTC):%d %H:%M}"
        with_report = REPORT in message.subject
        self.tried.append((now, with_report))
        if with_report and self.refusing:
            return self.refusal
        if within_s is not None and not self.rest.ok:
            return self.rest
        self.taken.append((now, f"{message.subject}\n{message.body}"))
        return SENT

    @property
    def report_tries(self) -> list[str]:
        """When it was given the report."""
        return [at for at, with_report in self.tried if with_report]

    def alerted(self, about: str) -> list[str]:
        """When it took a message that says ``about``."""
        return [at for at, text in self.taken if about in text]


#: ntfy leaves the report out unless its switch is on.
BOTH_CARRY = every_message({"ntfy": {"wifi_report": True}})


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


def test_a_notifier_that_refuses_the_report_gets_the_alert_in_the_same_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    relay = _Relay(rig.clock)
    with caplog.at_level(logging.WARNING):
        rig.run(passes=4, notifier=relay)
    assert relay.report_tries == ["28 10:00", "28 12:00"]
    assert relay.alerted("unreachable") == ["28 10:00"]
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)
    said = [r.getMessage() for r in caplog.records if "without the report" in r.getMessage()]
    refused = "pass: email did not take the Wi-Fi report for 2026-09-27; "
    # At 12:00 nothing but the report was due, so there was no rest to send.
    assert said == [
        refused + "it took the rest of that message without the report",
        refused + "its next message goes without the report",
    ]


def test_a_notifier_that_took_the_report_is_not_kept_from_it_by_one_that_refuses_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path, messages=BOTH_CARRY)
    relay, other = _Relay(rig.clock), _Relay(rig.clock, name="ntfy", refusing=False)
    rig.run(passes=24, notifier=relay, others=(other,))
    # The other one settles each day, so each day's report is refused once.
    assert relay.report_tries == ["28 10:00", "29 07:00"]
    # Both have the alert at once; the reminder reaches both.
    assert relay.alerted("unreachable")[:2] == ["28 10:00", "28 16:00"]
    assert other.report_tries == ["28 10:00", "29 07:00"]
    assert other.alerted("unreachable")[0] == "28 10:00"
    assert rig.stored().wifi_reported_day == TODAY


def test_the_rest_a_notifier_takes_counts_as_a_delivery_wherever_one_counts(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    beats = rig.heartbeat.beats
    rig.run(passes=1, notifier=_Relay(rig.clock))
    stored = rig.stored()
    assert stored.message_floors["email"].last_sent_at == _utc(TODAY, 10)
    assert dict(stored.notifier_health.streaks) == {}
    assert rig.heartbeat.beats == beats + 1
    [alert] = [state for key, state in stored.watch.keys.items() if key.kind is FindingKind.UNREACHABLE]
    assert (alert.alerted, alert.last_alert_at) == (True, _utc(TODAY, 10))


def test_the_rest_goes_past_the_floor_the_report_had_opened_and_names_what_was_held(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    alerts = rig.settings.alerts.model_copy(update={"min_interval_s": 3 * HOUR})
    rig.settings = rig.settings.model_copy(update={"alerts": alerts})
    shut = MessageFloor(last_sent_at=_utc(TODAY, 9)).holding("passes fail", at=_utc(TODAY, 9))
    rig.keep(message_floors={"email": shut})
    relay = _Relay(rig.clock)
    rig.run(passes=2, notifier=relay)
    assert relay.report_tries == ["28 10:00"]
    assert relay.alerted("unreachable") == ["28 10:00"]
    assert relay.alerted("passes fail") == ["28 10:00"]
    assert rig.stored().message_floors["email"] == MessageFloor(last_sent_at=_utc(TODAY, 10))


def test_the_rest_gets_what_the_first_send_left_of_the_notifier_s_budget(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    relay = _Relay(rig.clock, takes_s=45, monotonic=rig.monotonic)
    rig.run(passes=1, notifier=relay)
    # The start message, the refused one, the rest.
    assert relay.allowed_s == [None, None, 15.0]
    assert relay.alerted("unreachable") == ["28 10:00"]


@pytest.mark.parametrize(
    ("refusal", "takes_s"),
    [
        (REFUSED, 60),
        (SendOutcome.failed("timed out", may_have_arrived=True), 1),
    ],
    ids=["budget used up", "may have arrived"],
)
def test_after_a_send_with_no_time_left_or_that_may_have_arrived_the_alert_waits_for_the_next_pass(
    home_site: FakeSite, tmp_path: Path, refusal: SendOutcome, takes_s: float
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    relay = _Relay(rig.clock, refusal=refusal, takes_s=takes_s, monotonic=rig.monotonic)
    rig.run(passes=2, notifier=relay)
    assert [at for at, _ in relay.tried].count("28 10:00") == 1 + 1  # the start message and one more
    assert relay.alerted("unreachable") == ["28 11:00"]


@pytest.mark.parametrize(
    ("min_interval_s", "told"), [(5 * HOUR, ["28 16:00"]), (0, [])], ids=["reminder alone", "every reminder with it"]
)
def test_without_time_for_the_rest_an_alert_another_notifier_took_waits_for_a_reminder_without_the_report(
    home_site: FakeSite, tmp_path: Path, min_interval_s: int, told: list[str]
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    alerts = rig.settings.alerts.model_copy(update={"min_interval_s": min_interval_s})
    rig.settings = rig.settings.model_copy(update={"alerts": alerts})
    relay = _Relay(rig.clock, takes_s=60, monotonic=rig.monotonic)
    other = _Relay(rig.clock, name="ntfy")
    # A reminder every six hours; the report again after five, or with every second pass and so with each of them.
    rig.run(passes=13, notifier=relay, others=(other,))
    assert other.alerted("unreachable") == ["28 10:00", "28 16:00", "28 22:00"]
    assert relay.alerted("unreachable")[:1] == told


def test_a_rest_that_reached_some_is_not_told_as_the_report_having_reached_them(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path, messages=BOTH_CARRY)
    relay = _Relay(rig.clock, rest=SendOutcome.failed("550 no such user", reached=Reached(count=1, of=2)))
    other = _Relay(rig.clock, name="ntfy", refusing=False)
    with caplog.at_level(logging.INFO):
        rig.run(passes=1, notifier=relay, others=(other,))
    assert "pass: the Wi-Fi report for 2026-09-27 was delivered" in [r.getMessage() for r in caplog.records]
    assert dict(rig.stored().notifier_health.streaks) == {}


def test_an_alert_that_reached_one_of_two_recipients_is_not_sent_again(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    some = SendOutcome.failed("550 no such user", reached=Reached(count=1, of=2))
    relay = _Relay(rig.clock, refusal=some)
    with caplog.at_level(logging.WARNING):
        rig.run(passes=4, notifier=relay)
    # The start message and the alert with the report; nothing is left to send at 11:00, 12:00 and 13:00.
    assert [at for at, _ in relay.tried] == ["28 10:00", "28 10:00"]
    assert dict(rig.stored().notifier_health.streaks) == {}
    assert rig.stored().message_floors["email"] == MessageFloor(last_sent_at=_utc(TODAY, 10))
    said = [r.getMessage() for r in caplog.records if "counts as delivered" in r.getMessage()]
    assert said == [
        "delivery: email reached 1 of 2 recipients and counts as delivered; the others are not sent it again: "
        "550 no such user"
    ]


def test_a_notifier_that_refuses_a_message_without_the_report_is_not_sent_it_twice(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _with_an_alert_due(home_site, tmp_path)
    alerts: list[Message] = []
    broken = SpyNotifier("ntfy", budget_s=60)

    def fail_the_alert(message: Message) -> None:
        if "unreachable" in message.body:
            alerts.append(message)
            broken.fails_with = "HTTP 500"

    broken.on_send = fail_the_alert
    rig.run(passes=1, notifier=_Relay(rig.clock), others=(broken,))
    assert len(alerts) == 1


def test_a_refused_report_with_nothing_beside_it_is_followed_by_no_second_send(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 6), min_interval_s=HOUR)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    relay = _Relay(rig.clock)
    rig.run(passes=2, notifier=relay)
    assert [with_report for at, with_report in relay.tried if at == "28 07:00"] == [True]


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
        assert relay.alerted("unreachable") == ["28 10:00"]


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


def test_the_heartbeat_stops_for_a_pass_whose_refused_report_was_all_it_sent(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.run(passes=7, notifier=_Relay(rig.clock))
    # Seven passes; 07:00 and 08:00 had the report refused, and 07:00 had the first summary to send as well.
    assert rig.heartbeat.beats == 6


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


class _Unjudgeable(SignalLimits):
    """Limits that fold a report and cannot say how good a day's signal was."""

    def level(self, dbm: int) -> SignalLevel:
        """Raise, as a defect in the judgment would."""
        raise LookupError("no level, see https://user:secret@example.com/path?token=1")


def _cannot_be_judged(rig: Rig) -> None:
    # Only a level of on_error rests on whether anything was wrong.
    rig.settings = rig.settings.model_copy(update={"messages": every_message({"email": {"wifi_report": "on_error"}})})
    rig.samples.speakers = {SPEAKER: _all_day()}
    rig.limits = _Unjudgeable()


class _Unprintable(str):
    """A site name that neither the report nor the note about it can be headed with."""

    __slots__ = ()

    def __format__(self, spec: str) -> str:
        """Raise, as a defect in what both share would."""
        raise LookupError("no words, see https://user:secret@example.com/path?token=1")


def _nothing_can_be_worded(rig: Rig) -> None:
    rig.site_name = _Unprintable("home")


@pytest.mark.parametrize(
    ("breaks", "what"),
    [
        (_cannot_start_a_thread, "built"),
        (_cannot_be_judged, "put into a message"),
        (_cannot_be_worded, "put into a message"),
        (_nothing_can_be_worded, "put into a message"),
    ],
    ids=["built", "judged", "composed", "note-too"],
)
def test_an_error_while_the_report_is_made_leaves_the_alert_alone_and_is_logged_once_a_day(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture, breaks: Callable[[Rig], None], what: str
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
    assert [record.getMessage().partition(":")[0] for record in logged] == [
        f"the Wi-Fi report for 2026-09-27 could not be {what} and stays owed",
        f"the Wi-Fi report for 2026-09-28 could not be {what} and stays owed",
    ]
    for record in logged:
        assert record.levelno == logging.ERROR
        traceback = str(vars(record)["wifi_report_traceback"])
        assert "Traceback" in traceback
        assert "https://example.com/..." in traceback
        assert "secret" not in traceback + record.getMessage()


@pytest.mark.parametrize("limits", [_Unwordable(), _Unjudgeable()], ids=["worded", "judged"])
def test_a_report_that_could_not_be_worded_or_judged_is_sent_once_it_can(
    home_site: FakeSite, tmp_path: Path, limits: SignalLimits
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7))
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.speakers = {SPEAKER: _all_day()}
    rig.limits = limits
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


def test_without_an_hourly_interval_a_report_that_cannot_be_built_is_read_with_every_second_pass(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    rig.samples.refuses = WifiReportTooSlowError(25.0)
    rig.run(passes=12)
    assert rig.samples.opened == 6


def _notes(rig: Rig) -> list[str]:
    return [f"{sent:%d %H:%M}" for sent, body in rig.taken if "The Wi-Fi report for" in body]


def _locked(rig: Rig) -> None:
    rig.samples.refuses = WifiStoreError("database is locked", fault=StoreFault.BUSY)


@pytest.mark.parametrize("breaks", [_locked, _cannot_be_worded], ids=["built", "worded"])
def test_a_report_that_cannot_be_made_for_an_hour_is_told_once_a_day(
    home_site: FakeSite, tmp_path: Path, breaks: Callable[[Rig], None]
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    breaks(rig)
    rig.run(passes=6 * 24 * 2)
    # The second day's report fails as well: no new hour of silence.
    assert _notes(rig) == ["28 08:00", "29 07:00"]
    assert rig.reports == []
    # Telling it settles nothing: the report itself stays owed.
    assert rig.stored().wifi_reported_day == date(2026, 9, 26)


def test_the_note_gives_the_reason_without_a_secret_and_the_switch_that_governs_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _cannot_start_a_thread(rig)
    notifier = rig.notifier()
    rig.run(passes=3, notifier=notifier)
    [told] = [m for m in notifier.sent if "The Wi-Fi report for" in m.body]
    assert told.subject == "[home] soundtouch-watchdog: no Wi-Fi report for 2026-09-27"
    assert "can't start new thread" in told.body
    assert "secret" not in told.body
    assert not told.urgent
    assert told.document is not None
    assert [part.value for part in told.document.parts] == ["wifi_report"]


@pytest.mark.parametrize("min_interval_s", [0, HOUR])
def test_a_database_that_is_readable_again_within_the_hour_is_not_told(
    home_site: FakeSite, tmp_path: Path, min_interval_s: int
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=min_interval_s, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)

    def readable_after_fifty_minutes() -> None:
        if rig.clock.now() > _utc(TODAY, 7) + 3000:
            rig.samples.refuses = None

    rig.samples.on_open = readable_after_fifty_minutes
    rig.run(passes=12)
    assert _notes(rig) == []
    assert rig.hours == ["28 08"]


def test_the_report_still_comes_after_the_note_once_it_can_be_made(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)

    def readable_from_ten() -> None:
        if rig.clock.now() >= _utc(TODAY, 10):
            rig.samples.refuses = None

    rig.samples.on_open = readable_from_ten
    rig.run(passes=24)
    assert _notes(rig) == ["28 08:00"]
    assert rig.hours == ["28 10"]
    assert rig.stored().wifi_reported_day == YESTERDAY


@pytest.mark.parametrize("min_interval_s", [43_200, 86_400])
def test_tries_a_day_apart_are_told_as_well(home_site: FakeSite, tmp_path: Path, min_interval_s: int) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=min_interval_s)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)
    # A wait is shorter than a pass, so the clock says how many days these were.
    rig.run(passes=24 * 30)
    assert rig.clock.now() > _utc(TODAY, 7) + 3 * 86_400
    days = [note[:2] for note in _notes(rig)]
    assert days[-3:] == ["29", "30", "01"]
    assert len(days) == len(set(days))


def test_after_a_report_was_made_a_new_fault_has_its_hour_again(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)

    def readable_on_the_first_day_from_ten() -> None:
        fine = _utc(TODAY, 10) <= rig.clock.now() < _utc(TODAY, 23)
        rig.samples.refuses = None if fine else WifiStoreError("database is locked", fault=StoreFault.BUSY)

    rig.samples.on_open = readable_on_the_first_day_from_ten
    rig.run(passes=6 * 27)
    assert _notes(rig) == ["28 08:00", "29 08:00"]


def test_a_note_the_notifier_refused_is_tried_again_and_the_alert_beside_it_goes_out(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)
    notifier = rig.notifier()
    note = notifier.on_send

    def away_at_eight(message: Message) -> None:
        if note is not None:
            note(message)
        notifier.fails_with = "the mail host is away" if rig.clock.now() == _utc(TODAY, 8) else None

    notifier.on_send = away_at_eight
    rig.run(passes=18, notifier=notifier)
    assert _notes(rig) == ["28 08:00", "28 09:00"]
    assert "email did not take the note on the missing Wi-Fi report for 2026-09-27" in caplog.text


def test_a_notifier_whose_report_switch_is_off_gets_no_note(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, at=_utc(TODAY, 7), min_interval_s=HOUR, pass_s=600)
    rig.keep(wifi_reported_day=date(2026, 9, 26))
    _locked(rig)
    other = SpyNotifier("ntfy")
    rig.run(passes=12, others=(other,))
    assert _notes(rig) == ["28 08:00"]
    assert not any("The Wi-Fi report for" in message.body for message in other.sent)
