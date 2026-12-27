"""Settings changed at run time reach the running loop: before the start message and before each pass.

The loop runs on the real state store and the real settings file in ``tmp_path``; the site and the
notifiers are the serve doubles.
"""

from __future__ import annotations

import errno
import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import pytest
from message_levels import every_message

from soundtouch_watchdog.adapters.config.stored_settings import live_settings, run_settings, with_changes
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    load_watchdog_settings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile, StoreSeams
from soundtouch_watchdog.application.live_status import StatusBoard
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.settings_feed import Refreshed, RunSettings, SettingsFeed
from soundtouch_watchdog.application.settings_store import ReplacedFile, SettingsProblem, StoredSettings
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.account_repair import LatchReason, RepairLatch
from soundtouch_watchdog.domain.changeable import CHANGEABLE, SettingType, checked_value
from soundtouch_watchdog.domain.errors import SettingsNotStoredError, StateLockTimeoutError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from pathlib import Path

    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.changeable import SettingValue
    from soundtouch_watchdog.domain.digest import Message

NOW = 1_790_519_120
NAMES = ("email", "ntfy")
SETTINGS_LINE = "The file with the settings changed at run time was corrupt and was moved aside to"
FEED_LOGGER = "soundtouch_watchdog.application.settings_feed"


def _full_disk(_handle: int) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


class WatchedFile(SettingsFile):
    """The real settings file, with something that happens while ``serve`` reads it."""

    def __init__(self, state_path: Path, *, clock: FakeClock, during_a_look: Callable[[], None]) -> None:
        super().__init__(state_path, clock=clock)
        self._during_a_look = during_a_look

    def read(self) -> StoredSettings:
        self._during_a_look()
        return super().read()


@dataclass
class Rig:
    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore
    email: SpyNotifier = field(default_factory=lambda: SpyNotifier("email"))
    ntfy: SpyNotifier = field(default_factory=lambda: SpyNotifier("ntfy"))
    board: StatusBoard = field(default_factory=StatusBoard)
    timers: RecordingTimers = field(default_factory=RecordingTimers)
    exits: list[int] = field(default_factory=list[int])
    during_a_look: Callable[[], None] = lambda: None

    @property
    def file(self) -> SettingsFile:
        return SettingsFile(self.store.path, clock=self.clock)

    def feed(self) -> SettingsFeed:
        return SettingsFeed(
            WatchedFile(self.store.path, clock=self.clock, during_a_look=self.during_a_look),
            lambda changes: run_settings(live_settings(self.settings, changes, notifiers=NAMES), notifiers=NAMES),
        )

    def run(self, *, waits: int = 0) -> None:
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=(self.email, self.ntfy),
            clock=self.clock,
            settings=self.feed(),
            board=self.board,
        )
        deadline = ProcessDeadline(timers=self.timers, exit_process=self.exits.append, monotonic=ManualMonotonic())
        loop = ServeLoop(ports, serve_config(self.settings, notifiers=NAMES), seams=ServeSeams(deadline=deadline))
        loop.run(ClockedStop(self.clock, waits=waits))

    def state(self) -> StoredState:
        with self.store.lock():
            return self.store.load()

    def save(self, change: Callable[[StoredState], StoredState]) -> None:
        with self.store.lock():
            self.store.save(change(self.store.load()))

    def damage(self) -> None:
        self.store.path.with_name("settings.json").write_text("{", encoding="utf-8")


@pytest.fixture
def rig(home_site: FakeSite, tmp_path: Path) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    clock = FakeClock(NOW)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    with store.lock():
        store.load()
    return Rig(site=home_site, settings=settings, clock=clock, store=store)


def _started(messages: list[Message]) -> list[Message]:
    return [message for message in messages if "started" in message.subject]


def _no_advice(_needed: float) -> str:
    return ""


def _comparable(settings: RunSettings) -> RunSettings:
    """``settings`` without the one function in them: two builds of the same values make two of it."""
    passes = settings.config.passes
    repair = replace(passes.account_repair, budget_advice=_no_advice)
    return replace(settings, config=replace(settings.config, passes=replace(passes, account_repair=repair)))


def _in_a_file(setting_id: str, value: object) -> dict[str, Any]:
    tree: Any = value
    for key in reversed(("watchdog", *setting_id.split("."))):
        tree = {key: tree}
    return tree


@pytest.mark.os_agnostic
@pytest.mark.parametrize("setting_id", CHANGEABLE)
def test_every_change_gives_the_loop_what_the_same_line_in_the_configuration_gives(setting_id: str) -> None:
    setting = CHANGEABLE[setting_id]
    samples: Mapping[SettingType, list[object]] = {
        SettingType.LEVEL: list(setting.allowed),
        SettingType.FINDING_KINDS: [[], [setting.allowed[0]] if setting.allowed else []],
        SettingType.TIME_OF_DAY: ["06:30"],
        SettingType.LANGUAGE: ["en", "de"],
    }
    for value in samples[setting.type]:
        changes = {setting_id: checked_value(setting_id, value)}
        changed = run_settings(live_settings(WatchdogSettings(), changes, notifiers=NAMES), notifiers=NAMES)
        same = load_watchdog_settings(_in_a_file(setting_id, value))
        assert _comparable(changed) == _comparable(
            run_settings(live_settings(same, {}, notifiers=NAMES), notifiers=NAMES)
        )


@pytest.mark.os_agnostic
def test_a_change_stored_before_the_start_decides_the_start_message(rig: Rig) -> None:
    rig.file.change("messages.email.start", "never")
    rig.run()
    assert not _started(rig.email.sent)
    assert _started(rig.ntfy.sent)


@pytest.mark.os_agnostic
def test_a_look_at_the_settings_that_never_returns_ends_at_the_deadline(rig: Rig) -> None:
    ended: list[list[int]] = []

    def hang() -> None:
        # What a real timer does once its interval is over, while this read still blocks.
        rig.exits.clear()
        rig.timers.fire_all()
        ended.append(list(rig.exits))

    rig.during_a_look = hang
    rig.run()
    assert ended == [[70], [70]], "at the start and before the pass"


@pytest.mark.os_agnostic
def test_no_deadline_of_a_look_at_the_settings_outlives_the_look(rig: Rig) -> None:
    rig.file.change("messages.email.start", "never")
    rig.run(waits=2)
    assert rig.timers.running == 0


@pytest.mark.os_agnostic
def test_the_loop_serve_builds_takes_changes_up_from_the_file_beside_its_state(rig: Rig) -> None:
    rig.file.change("messages.email.start", "never")
    services = build_testing(site=rig.site, now=NOW, doubles=ServeDoubles())
    services.serve_loop(rig.settings, notifiers=(rig.email, rig.ntfy)).run(ClockedStop(rig.clock, waits=0))
    assert not _started(rig.email.sent)
    assert _started(rig.ntfy.sent)


@pytest.mark.os_agnostic
def test_a_change_made_while_serve_runs_holds_from_the_next_pass_for_that_notifier_only(rig: Rig) -> None:
    rig.run()
    summaries = [message.subject for message in rig.email.sent if message not in _started(rig.email.sent)]
    assert summaries, "the first pass has a message of its own to switch off"
    rig.store.path.unlink()
    rig.email.sent.clear()
    rig.ntfy.sent.clear()
    parts = ("alerts", "first_pass_summary", "recoveries")

    def switch_off(_message: Message) -> None:
        for part in parts:
            rig.file.change(f"messages.email.{part}", "never")
        rig.email.on_send = None

    rig.email.on_send = switch_off
    rig.run()
    assert [message.subject for message in rig.email.sent] == [_started(rig.email.sent)[0].subject]
    assert [message.subject for message in rig.ntfy.sent if message not in _started(rig.ntfy.sent)] == summaries


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("part", "configured", "changed", "sent"),
    [
        ("alerts", "never", "always", ["10 alerts", "1 alert"]),
        ("alerts", "never", "on_error", ["10 alerts", "1 alert"]),
        ("recoveries", "never", "always", ["10 alerts", "1 alert", "1 recovered"]),
        ("first_pass_summary", "never", "always", ["watching 2 speakers"]),
        ("first_pass_summary", "always", "on_error", []),
    ],
)
def test_a_level_changed_while_serve_runs_decides_the_messages_really_sent(
    rig: Rig, part: str, configured: str, changed: str, sent: list[str]
) -> None:
    others = {each.value: "never" for each in MessagePart}
    email = {**others, "start": "always", "alerts": "always" if part == "recoveries" else "never", part: configured}
    at_once = AlertSettings(site="home", timezone="UTC", min_interval_s=0, confirm_hold_s=0)
    rig.settings = rig.settings.model_copy(update={"messages": every_message({"email": email}), "alerts": at_once})

    def change(_message: Message) -> None:
        rig.file.change(f"messages.email.{part}", changed)
        rig.ntfy.on_send = None

    # ntfy is sent last, so this runs after the start message and before the first pass.
    rig.ntfy.on_send = change
    rig.run()
    rig.site.service_up = False
    rig.run(waits=9)
    rig.site.service_up = True
    rig.run(waits=1)
    assert [
        message.subject.removeprefix("[home] soundtouch-watchdog: ")
        for message in rig.email.sent
        if message not in _started(rig.email.sent)
    ] == sent


@pytest.mark.os_agnostic
def test_a_start_message_changed_to_on_error_is_sent_after_an_outage_only(rig: Rig) -> None:
    rig.run()
    rig.file.change("messages.email.start", "on_error")
    rig.email.sent.clear()
    rig.run()
    assert not _started(rig.email.sent)
    rig.clock.advance(2 * 3600)
    rig.run()
    assert len(_started(rig.email.sent)) == 1


@pytest.mark.os_agnostic
def test_a_reset_gives_the_configured_value_back_at_the_next_look(rig: Rig) -> None:
    feed = rig.feed()
    rig.file.change("messages.email.start", "never")
    assert feed.refresh().settings is not None
    assert feed.refresh() == Refreshed()
    rig.file.change("messages.email.start", None)
    back = feed.refresh().settings
    assert back is not None
    configured = run_settings(live_settings(rig.settings, {}, notifiers=NAMES), notifiers=NAMES)
    assert _comparable(back) == _comparable(configured)


@pytest.mark.os_agnostic
def test_a_notifier_switched_off_while_failing_loses_its_streak_and_starts_anew_when_it_comes_back(rig: Rig) -> None:
    streaks = {name: NotifierStreak(failures=9, last_reason="refused") for name in NAMES}
    levels = [setting_id for setting_id in CHANGEABLE if setting_id.startswith("messages.email.")]

    def silence(_message: Message) -> None:
        rig.save(lambda state: replace(state, notifier_health=NotifierHealth(streaks=streaks)))
        for setting_id in levels:
            if CHANGEABLE[setting_id].type is SettingType.LEVEL:
                rig.file.change(setting_id, "never")
        rig.ntfy.on_send = None

    # ntfy is sent last, so this runs after both got the start message.
    rig.ntfy.on_send = silence
    # Refused at the start, so the start message itself does not end the streak.
    rig.email.fails_with = "refused"
    rig.run()
    assert "email" not in rig.state().notifier_health.streaks
    # Not even judged as failing: the pass read the state after the streak was gone.
    assert not [key for key in rig.state().watch.keys if key.kind is FindingKind.NOTIFIER_FAILING]
    rig.file.change("messages.email.start", None)
    rig.run()
    assert rig.state().notifier_health.streaks["email"].failures == 1


@pytest.mark.os_agnostic
def test_a_file_damaged_before_the_start_is_moved_aside_and_told_with_the_start_message(rig: Rig) -> None:
    rig.damage()
    rig.run()
    moved = rig.store.path.with_name(f"settings.json.corrupt-{NOW}")
    assert moved.read_text(encoding="utf-8") == "{"
    start = _started(rig.email.sent)[0]
    assert "the changed settings were corrupt" in start.subject
    assert start.urgent
    line = next(line for line in start.body.splitlines() if line.startswith(SETTINGS_LINE))
    assert line == (
        f"{SETTINGS_LINE} {moved} at 2026-09-27 14:25 UTC; for every setting not changed since "
        "then the configuration holds again, so make your changes once more."
    )
    assert rig.state().settings_corrupt_notice is None
    assert sum(SETTINGS_LINE in message.body for message in rig.email.sent) == 1


@pytest.mark.os_agnostic
def test_a_file_damaged_while_serve_runs_is_told_with_the_next_pass_and_the_configuration_holds(rig: Rig) -> None:
    rig.file.change("messages.email.first_pass_summary", "never")

    def damage(_message: Message) -> None:
        rig.damage()
        rig.email.on_send = None

    rig.email.on_send = damage
    rig.run(waits=3)
    assert SETTINGS_LINE not in rig.email.sent[0].body
    assert SETTINGS_LINE in rig.email.sent[1].body
    assert sum(SETTINGS_LINE in message.body for message in rig.email.sent) == 1
    assert rig.state().settings_corrupt_notice is None


@pytest.mark.os_agnostic
def test_a_file_damaged_while_serve_runs_on_the_configuration_alone_is_told_once(rig: Rig) -> None:
    def damage(_message: Message) -> None:
        rig.damage()
        rig.email.on_send = None

    rig.email.on_send = damage
    rig.run(waits=3)
    assert [SETTINGS_LINE in message.body for message in rig.email.sent].count(True) == 1


@pytest.mark.os_agnostic
def test_damage_met_by_a_change_that_silences_the_start_is_told_in_one_message_over_later_passes(rig: Rig) -> None:
    rig.file.change("messages.email.recoveries", "never")
    rig.damage()
    rig.file.change("messages.email.start", "never")
    rig.run(waits=2)
    assert not _started(rig.email.sent)
    assert sum(SETTINGS_LINE in message.body for message in rig.email.sent) == 1
    assert rig.state().settings_corrupt_notice is None


@pytest.mark.os_agnostic
def test_damage_a_change_met_while_serve_was_stopped_is_told_once_at_the_next_start(rig: Rig) -> None:
    rig.damage()
    rig.file.change("messages.ntfy.recoveries", "never")
    rig.file.change("messages.ntfy.repairs", "never")
    rig.run()
    rig.run()
    kept = rig.store.path.with_name(f"settings.json.corrupt-{NOW}")
    assert kept.read_text(encoding="utf-8") == "{"
    assert [f"{SETTINGS_LINE} {kept} at " in message.body for message in _started(rig.email.sent)] == [True, False]
    assert set(rig.file.read().values) == {"messages.ntfy.recoveries", "messages.ntfy.repairs"}


@pytest.mark.os_agnostic
def test_damage_a_change_met_while_serve_runs_is_told_with_the_next_pass_and_shown_in_the_status(rig: Rig) -> None:
    quiet = every_message({"ntfy": {"corrupt_state": "never"}})
    rig.settings = rig.settings.model_copy(update={"messages": quiet})

    def damage(_message: Message) -> None:
        rig.damage()
        rig.file.change("messages.ntfy.recoveries", "never")
        rig.email.on_send = None
        # Nobody takes the notice, so what the status shows can still be read afterwards.
        rig.email.fails_with = "refused"

    rig.email.on_send = damage
    rig.run(waits=1)
    notice = rig.state().settings_corrupt_notice
    assert notice is not None
    assert notice.moved_to.read_text(encoding="utf-8") == "{"
    assert rig.file.read().replaced is None


@pytest.mark.os_agnostic
def test_a_damage_notice_the_state_file_did_not_take_is_owed_at_the_next_start(rig: Rig) -> None:
    rig.damage()
    rig.store = FileStateStore(rig.store.path, clock=rig.clock, create=False, seams=StoreSeams(fsync=_full_disk))
    rig.run()
    assert rig.file.read().replaced is not None
    rig.store = FileStateStore(rig.store.path, clock=rig.clock, create=False)
    rig.email.sent.clear()
    rig.run()
    assert SETTINGS_LINE in _started(rig.email.sent)[0].body
    assert rig.file.read().replaced is None


@pytest.mark.os_agnostic
def test_a_damage_notice_a_pass_could_not_store_is_still_owed(rig: Rig) -> None:
    full: list[bool] = []

    def sync(handle: int) -> None:
        if full:
            _full_disk(handle)
        os.fsync(handle)

    def damage(_message: Message) -> None:
        rig.damage()
        full.append(True)
        rig.email.on_send = None

    rig.store = FileStateStore(rig.store.path, clock=rig.clock, create=False, seams=StoreSeams(fsync=sync))
    rig.email.on_send = damage
    rig.run()
    assert rig.state().settings_corrupt_notice is None
    assert rig.file.read().replaced is not None
    full.clear()
    rig.email.sent.clear()
    rig.run()
    assert SETTINGS_LINE in _started(rig.email.sent)[0].body
    assert rig.file.read().replaced is None


@pytest.mark.os_agnostic
def test_a_damage_notice_no_notifier_took_stays_owed_over_a_restart(rig: Rig) -> None:
    rig.damage()
    rig.email.fails_with = rig.ntfy.fails_with = None
    rig.file.change("messages.ntfy.corrupt_state", "never")
    rig.damage()
    rig.email.fails_with = "refused"
    # The damaged file took the change with it: both notifiers carry the notice, ntfy takes it.
    rig.run()
    assert rig.state().settings_corrupt_notice is None
    quiet = every_message({"ntfy": {"corrupt_state": "never"}})
    rig.settings = rig.settings.model_copy(update={"messages": quiet})
    rig.damage()
    rig.run()
    assert rig.state().settings_corrupt_notice is not None
    rig.email.fails_with = None
    rig.email.sent.clear()
    rig.run()
    assert SETTINGS_LINE in rig.email.sent[0].body
    assert rig.state().settings_corrupt_notice is None


@dataclass
class ScriptedStore:
    """A settings store that answers as scripted, one entry a read."""

    reads: list[StoredSettings | OSError]
    aside: Exception | None = None
    forget: Exception | None = None
    forgotten: list[ReplacedFile] = field(default_factory=list[ReplacedFile])

    def read(self) -> StoredSettings:
        answer = self.reads.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer

    def change(self, setting_id: str, value: object, *, check: object = None) -> StoredSettings:
        raise NotImplementedError

    def set_aside_if_damaged(self) -> None:
        if self.aside is not None:
            raise self.aside

    def forget_replaced(self, replaced: ReplacedFile) -> None:
        self.forgotten.append(replaced)
        if self.forget is not None:
            raise self.forget


def _built(changes: Mapping[str, SettingValue]) -> RunSettings:
    return _comparable(run_settings(live_settings(WatchdogSettings(), changes, notifiers=NAMES), notifiers=NAMES))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == FEED_LOGGER and r.levelno == logging.WARNING]


CHANGED = StoredSettings(values={"wifi.report_at": "06:30"})


@pytest.mark.os_agnostic
def test_ids_of_the_file_are_logged_short_few_and_on_one_line(caplog: pytest.LogCaptureFixture) -> None:
    ids = ("a.later\n2026-01-01 ERROR forged \x1b[31m", "x" * 5000, *(f"later.{number}" for number in range(300)))
    SettingsFeed(ScriptedStore([StoredSettings(values={}, ignored=ids)]), _built).refresh()
    (warning,) = _warnings(caplog)
    assert "a.later2026-01-01 ERROR forged [31m, xxx" in warning
    assert warning.isprintable()
    assert "later.0" in warning
    assert warning.endswith("and 292 more")
    assert len(warning) < 1000


@pytest.mark.os_agnostic
def test_a_file_that_cannot_be_read_keeps_the_last_values_and_is_warned_about_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refused = PermissionError(13, "refused")
    feed = SettingsFeed(ScriptedStore([CHANGED, refused, refused, CHANGED, refused]), _built)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        assert feed.refresh().settings is not None
        assert [feed.refresh() for _ in range(2)] == [Refreshed(), Refreshed()]
        assert len(_warnings(caplog)) == 1
        assert "could not be read; the last ones hold" in _warnings(caplog)[0]
        assert feed.refresh() == Refreshed()
        feed.refresh()
    assert len(_warnings(caplog)) == 2


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("stored", "said"),
    [
        (StoredSettings(problem=SettingsProblem.NEWER), "a newer version wrote the changed settings"),
        (StoredSettings(ignored=("messages.sms.start",)), "are ignored: messages.sms.start"),
    ],
)
def test_what_this_version_cannot_take_leaves_the_configuration_and_is_said_once(
    caplog: pytest.LogCaptureFixture, stored: StoredSettings, said: str
) -> None:
    feed = SettingsFeed(ScriptedStore([CHANGED, stored, stored]), _built)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        feed.refresh()
        assert feed.refresh() == Refreshed(settings=_built({}))
        assert feed.refresh() == Refreshed()
    assert len(_warnings(caplog)) == 1
    assert said in _warnings(caplog)[0]


@pytest.mark.os_agnostic
def test_a_damaged_file_that_cannot_be_moved_leaves_the_configuration_and_is_said_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    damaged = StoredSettings(problem=SettingsProblem.DAMAGED)
    store = ScriptedStore([CHANGED, *[damaged] * 4], aside=SettingsNotStoredError("read-only file system"))
    feed = SettingsFeed(store, _built)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        feed.refresh()
        assert feed.refresh() == Refreshed(settings=_built({}))
        assert feed.refresh() == Refreshed()
    assert len(_warnings(caplog)) == 1


@pytest.mark.os_agnostic
def test_a_change_the_loop_cannot_be_built_with_keeps_the_last_one_and_is_tried_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = True

    def build(changes: Mapping[str, SettingValue]) -> RunSettings:
        if broken:
            raise RuntimeError("no")
        return _built(changes)

    feed = SettingsFeed(ScriptedStore([CHANGED, CHANGED]), build)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        assert feed.refresh() == Refreshed()
    broken = False
    assert feed.refresh() == Refreshed(settings=_built(CHANGED.values))
    assert "could not be taken up" in _warnings(caplog)[0]


@pytest.mark.os_agnostic
def test_a_file_moved_aside_is_told_even_when_the_loop_cannot_be_built_then(tmp_path: Path) -> None:
    def build(_changes: Mapping[str, SettingValue]) -> RunSettings:
        raise RuntimeError("no")

    damaged = StoredSettings(problem=SettingsProblem.DAMAGED)
    # The change stored right behind the move is what the loop cannot be built with.
    replaced = ReplacedFile(moved_to=tmp_path / "settings.json.corrupt-1", found_at=1)
    feed = SettingsFeed(ScriptedStore([damaged, replace(CHANGED, replaced=replaced)]), build)
    assert feed.refresh() == Refreshed(replaced=replaced)


@pytest.mark.os_agnostic
def test_a_replaced_file_is_logged_once_given_until_it_is_recorded_and_then_no_more(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    replaced = ReplacedFile(moved_to=tmp_path / "settings.json.corrupt-1", found_at=1)
    stored = StoredSettings(replaced=replaced)
    store = ScriptedStore([stored] * 5, forget=SettingsNotStoredError("read-only file system"))
    feed = SettingsFeed(store, _built)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        assert [feed.refresh().replaced for _ in range(2)] == [replaced, replaced]
        feed.recorded(replaced)
        # Not forgotten in the file, so it is asked for again, but the owner is not told twice.
        assert [feed.refresh().replaced for _ in range(2)] == [None, None]
    assert store.forgotten == [replaced] * 3
    named = [line for line in _warnings(caplog) if str(replaced.moved_to) in line]
    assert len(named) == 1
    assert len(_warnings(caplog)) == 2


@pytest.mark.os_agnostic
def test_a_repair_nobody_would_hear_of_is_logged_as_paused_and_as_going_on(caplog: pytest.LogCaptureFixture) -> None:
    def build(changes: Mapping[str, SettingValue]) -> RunSettings:
        paused = (FindingKind.WEDGED,) if changes else ()
        return replace(_built(changes), paused_repairs=paused)

    feed = SettingsFeed(ScriptedStore([CHANGED, StoredSettings()]), build)
    with caplog.at_level(logging.INFO, logger=FEED_LOGGER):
        feed.refresh()
        feed.refresh()
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("repair ")]
    assert said == [
        "repair pauses for wedged: no one notifier carries both its alert and the repair reports",
        "repair goes on for wedged",
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("quiet", ["repairs", "muted_kinds"])
def test_the_latch_names_every_repair_it_holds_while_a_change_pauses_some(rig: Rig, quiet: str) -> None:
    # The latch holds a paused repair too: with the change reset it is still latched off.
    _repairing(rig, "account-short", "wedged", "clock-reset")
    latch = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail="account ...0001: spread")
    rig.save(lambda state: replace(state, account_repairs=replace(state.account_repairs, latch=latch)))
    for name in NAMES:
        rig.file.change(f"messages.{name}.start", "always")
        rig.file.change(f"messages.{name}.{quiet}", "never" if quiet == "repairs" else ["account-short"])
    rig.run()
    (start,) = _started(rig.email.sent)
    assert "Automatic preset and POWER-press repair is latched off since " in start.body
    assert "The clock repair is not latched and keeps running." in start.body


def _repairing(rig: Rig, *kinds: str) -> None:
    repair = {
        "enabled": True,
        "dry_run": True,
        "repair_budget_s": 400,
        "kinds": list(kinds),
        "speaker_service_url": "http://192.0.2.10:8000",
    }
    told = rig.settings.model_dump()
    told["intervals"] |= {"site_pass_s": 3600, "pass_deadline_s": 900}
    rig.settings = load_watchdog_settings({"watchdog": {**told, "repair": repair}}, resolve=lambda _host: ())


@pytest.mark.os_agnostic
def test_the_status_tells_which_repairs_a_change_pauses(rig: Rig) -> None:
    _repairing(rig, "wedged")

    def paused() -> tuple[FindingKind, ...]:
        rig.run()
        assert rig.board.view.status is not None
        return rig.board.view.status.repairs_paused

    assert paused() == ()
    for name in NAMES:
        rig.file.change(f"messages.{name}.repairs", "never")
    assert paused() == (FindingKind.WEDGED,)
    rig.file.change("messages.email.repairs", None)
    assert paused() == ()


@pytest.mark.os_agnostic
def test_a_changed_report_time_moves_the_next_report_and_repeats_none() -> None:
    settings = WatchdogSettings.model_validate({"alerts": {"timezone": "UTC"}})
    seven = run_settings(live_settings(settings, {}, notifiers=NAMES), notifiers=NAMES).report_time
    nine = run_settings(live_settings(settings, {"wifi.report_at": "09:00"}, notifiers=NAMES), notifiers=NAMES)
    assert with_changes(settings, {"wifi.report_at": "09:00"}).wifi.report_at == "09:00"
    at_eight = NOW - NOW % 86_400 + 8 * 3600
    day_before = nine.report_time.latest(at_eight)
    today = seven.latest(at_eight)
    assert (today - day_before).days == 1
    # Sent at seven, moved to nine: that day is not owed again, neither now nor at nine.
    for now in (at_eight, at_eight + 7200):
        assert nine.report_time.due(today, now=now).day is None
    # Not sent yet, moved forward to seven: owed at once.
    assert seven.due(day_before, now=at_eight).day == today


class _HeldElsewhere(FileStateStore):
    """The real store, whose lock another process holds from :attr:`held` on; each refused wait is added up."""

    held = False
    waited_s = 0.0
    on_wait: Callable[[], None] = staticmethod(lambda: None)

    @contextmanager
    def lock(self, *, timeout_s: float | None = None, on_wait: Callable[[Path], None] | None = None) -> Generator[None]:
        if self.held:
            self.waited_s += timeout_s or 0
            self.on_wait()
            raise StateLockTimeoutError(self.lock_path, timeout_s=timeout_s or 0)
        with super().lock(timeout_s=timeout_s, on_wait=on_wait):
            yield


def _held_once_a_change_is_seen(rig: Rig) -> _HeldElsewhere:
    # The looks: at the start, before the first pass, before the second one.
    store = _HeldElsewhere(rig.store.path, clock=rig.clock, create=True)
    looks: list[int] = []

    def change_at_the_third_look() -> None:
        looks.append(len(looks))
        if len(looks) == 3:
            rig.file.change("messages.email.start", "never")
            store.held = True

    rig.store = store
    rig.during_a_look = change_at_the_third_look
    return store


@pytest.mark.os_agnostic
def test_a_changed_setting_costs_no_second_wait_for_a_lock_that_stays_held(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    store = _held_once_a_change_is_seen(rig)
    rig.run(waits=1)
    assert store.waited_s == 300 + 30 + 15, "one wait: the pass deadline, its margin, a second wave of streams"
    (failed,) = [r.getMessage() for r in caplog.records if "pass failed" in r.getMessage()]
    assert "StateLockBusyError" in failed


@pytest.mark.os_agnostic
def test_a_stop_during_the_wait_to_record_a_changed_setting_ends_serve_without_a_word(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    store = _held_once_a_change_is_seen(rig)
    stop = ClockedStop(rig.clock, waits=1)
    store.on_wait = stop.set
    services = build_testing(site=rig.site, now=NOW, doubles=ServeDoubles())
    built = services.serve_loop(rig.settings, notifiers=(rig.email, rig.ntfy))
    ports = replace(built.ports, clock=rig.clock, store=store, settings=rig.feed())
    ServeLoop(ports, serve_config(rig.settings, notifiers=NAMES)).run(stop)
    assert store.waited_s == 1, "one slice of the wait"
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


@pytest.mark.os_agnostic
def test_what_a_change_alters_in_the_state_is_recorded_once_the_lock_is_free_again(rig: Rig) -> None:
    store = _HeldElsewhere(rig.store.path, clock=rig.clock, create=True)
    streaks = {name: NotifierStreak(failures=9, last_reason="refused") for name in NAMES}
    looks: list[int] = []

    def silence_email_then_let_go() -> None:
        looks.append(len(looks))
        if len(looks) == 3:
            rig.save(lambda state: replace(state, notifier_health=NotifierHealth(streaks=streaks)))
            for setting_id, setting in CHANGEABLE.items():
                if setting_id.startswith("messages.email.") and setting.type is SettingType.LEVEL:
                    rig.file.change(setting_id, "never")
        store.held = len(looks) == 3

    rig.store = store
    rig.during_a_look = silence_email_then_let_go
    rig.run(waits=3)
    assert len(looks) > 3
    assert "email" not in rig.state().notifier_health.streaks
