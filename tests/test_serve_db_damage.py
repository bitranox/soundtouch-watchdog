"""``serve``'s start checks the Wi-Fi sample database and tells the owner when it moved a damaged one aside.

The loop runs on the real state store in ``tmp_path`` and the serve doubles of
:mod:`soundtouch_watchdog.adapters.memory.serve`. The check itself is a port (the store's
``set_aside_if_damaged`` in production, tested on real files beside it): here a double that answers
as the test scripts and records when and how it was called.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from filelock import FileLock, Timeout
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

NOW = 1_790_519_120
LOOP_LOGGER = "soundtouch_watchdog.application.serve"
MOVED_DB = "watchdog.sqlite.corrupt-1790519120"
DB_LINE = "The Wi-Fi sample database was corrupt and was moved aside to"
STATE_LINE = "The state file was corrupt and was moved aside to"


@dataclass
class ScriptedCheck:
    """The database check's port: answers as scripted, records each stamp and whether the state lock was held."""

    lock_path: Path
    moves_to: Path | None = None
    raises: Exception | None = None
    stamps: list[int] = field(default_factory=lambda: [])
    lock_held: list[bool] = field(default_factory=lambda: [])

    def __call__(self, now: int) -> Path | None:
        self.stamps.append(now)
        self.lock_held.append(_held(self.lock_path))
        if self.raises is not None:
            raise self.raises
        return self.moves_to


def _held(lock_path: Path) -> bool:
    # A second lock object on the same file conflicts with the store's own, even in this process.
    other = FileLock(lock_path, fallback_to_soft=False)
    try:
        other.acquire(timeout=0)
    except Timeout:
        return True
    other.release()
    return False


@dataclass
class Rig:
    """One serve loop's world on the real state store; ``check`` is the database check port."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore

    def loop(self, *notifiers: SpyNotifier, check: ScriptedCheck | None) -> ServeLoop:
        config = serve_config(self.settings, notifiers=[n.name for n in notifiers])
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=notifiers,
            clock=self.clock,
            check_wifi_db=check,
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        return ServeLoop(ports, config, seams=ServeSeams(deadline=deadline))

    def state(self) -> StoredState:
        with self.store.lock():
            return self.store.load()

    def check(self, *, moves_to: Path | None = None, raises: Exception | None = None) -> ScriptedCheck:
        return ScriptedCheck(lock_path=self.store.lock_path, moves_to=moves_to, raises=raises)


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _rig(site: FakeSite, tmp_path: Path, messages: dict[str, dict[str, bool]]) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=every_message(messages),
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    clock = FakeClock(NOW)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    return Rig(site=site, settings=settings, clock=clock, store=store)


def _corrupt_state_file(rig: Rig) -> Path:
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    return rig.store.path.with_name(f"state.json.corrupt-{NOW}")


def _moved_db(rig: Rig) -> Path:
    return rig.store.path.with_name(MOVED_DB)


def _lines_with(message: Message, start: str) -> list[str]:
    return [line for line in message.body.splitlines() if line.startswith(start)]


#: ntfy carries the start message and no corrupt notice, email both: the notices ride email alone.
SPLIT = {"email": {"start": True, "corrupt_state": True}, "ntfy": {"start": True, "corrupt_state": False}}
BOTH = {"email": {"start": True}, "ntfy": {"start": True}}


def test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    moved_state = _corrupt_state_file(rig)
    check = rig.check(moves_to=_moved_db(rig))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, check=check).run(ClockedStop(rig.clock, waits=0))
    start = email.sent[0]
    assert start.subject == (
        "[home] soundtouch-watchdog: started; the state file was corrupt; the Wi-Fi sample database was corrupt"
    )
    assert _lines_with(start, STATE_LINE) == [
        f"{STATE_LINE} {moved_state} at 2026-09-27 14:25 UTC; a fresh state was started, so every speaker's "
        "last-known-good is taken anew."
    ]
    assert _lines_with(start, DB_LINE) == [
        f"{DB_LINE} {_moved_db(rig)} at 2026-09-27 14:25 UTC, with its -wal and -shm files; a new database was "
        "started, so the Wi-Fi samples taken before then are not in it."
    ]
    assert start.urgent
    state = rig.state()
    assert (state.corrupt_notice, state.db_corrupt_notice) == (None, None)
    assert all(DB_LINE not in message.body for message in [*email.sent[1:], *ntfy.sent[1:]])


def test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    check = rig.check()
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy"), check=check).run(ClockedStop(rig.clock, waits=1))
    assert check.stamps == [NOW]
    assert check.lock_held == [True]


def test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, SPLIT)
    moved_state = _corrupt_state_file(rig)
    email, ntfy = SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, check=rig.check(moves_to=_moved_db(rig))).run(ClockedStop(rig.clock, waits=0))
    # ntfy took the start message but carries no notice; email refused both its messages.
    assert all(DB_LINE not in message.body for message in ntfy.sent)
    owed = rig.state()
    assert owed.corrupt_notice is not None
    assert owed.db_corrupt_notice is not None
    assert (owed.db_corrupt_notice.moved_to, owed.db_corrupt_notice.found_at) == (_moved_db(rig), NOW)
    passed = email.sent[1]
    db_lines, state_lines = _lines_with(passed, DB_LINE), _lines_with(passed, STATE_LINE)
    assert [line.startswith(f"{DB_LINE} {_moved_db(rig)} at ") for line in db_lines] == [True]
    assert [line.startswith(f"{STATE_LINE} {moved_state} at ") for line in state_lines] == [True]
    assert "the Wi-Fi sample database was corrupt" in passed.subject
    # The next start finds nothing new; its message, once email takes it, settles both.
    mended = SpyNotifier("email")
    rig.loop(mended, SpyNotifier("ntfy"), check=rig.check()).run(ClockedStop(rig.clock, waits=0))
    assert _lines_with(mended.sent[0], DB_LINE)
    settled = rig.state()
    assert (settled.corrupt_notice, settled.db_corrupt_notice) == (None, None)


def test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    quiet = {"email": {"start": True, "corrupt_state": False}, "ntfy": {"start": True, "corrupt_state": False}}
    rig = _rig(home_site, tmp_path, quiet)
    email = SpyNotifier("email")
    with caplog.at_level(logging.WARNING, logger=LOOP_LOGGER):
        rig.loop(email, SpyNotifier("ntfy"), check=rig.check(moves_to=_moved_db(rig))).run(
            ClockedStop(rig.clock, waits=0)
        )
    assert all(DB_LINE not in message.body for message in email.sent)
    texts = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    uncarried = [text for text in texts if text.startswith("serve start: the Wi-Fi sample database was corrupt")]
    assert len(uncarried) == 1
    assert str(_moved_db(rig)) in uncarried[0]
    assert "no notifier carries corrupt_state" in uncarried[0]
    assert rig.state().db_corrupt_notice is None


def test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    email = SpyNotifier("email")
    check = rig.check(raises=PermissionError("the state directory refused the rename"))
    with caplog.at_level(logging.WARNING, logger=LOOP_LOGGER):
        rig.loop(email, SpyNotifier("ntfy"), check=check).run(ClockedStop(rig.clock, waits=0))
    assert email.sent[0].subject == "[home] soundtouch-watchdog: started"
    texts = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    assert [text for text in texts if "could not be checked" in text] == [
        "serve start: the Wi-Fi sample database could not be checked; sampling's own open reports it: "
        "PermissionError: the state directory refused the rename"
    ]
    assert rig.state().db_corrupt_notice is None
