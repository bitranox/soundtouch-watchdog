"""The file of stored settings: what it gives back, what it refuses, and what it never loses."""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
from typing import TYPE_CHECKING

import pytest
from conftest import try_lock_from_another_thread
from filelock import FileLock

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, SettingsFile, StoreSeams
from soundtouch_watchdog.application.settings_store import ReplacedFile, StoredSettings
from soundtouch_watchdog.domain.changeable import CHANGEABLE, UnknownSettingError, ValueRefusedError
from soundtouch_watchdog.domain.errors import (
    SettingsFromNewerVersionError,
    SettingsNotStoredError,
    StateFileForeignOwnerError,
    StateFileMissingError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from soundtouch_watchdog.domain.changeable import SettingValue

EPOCH = 1_790_519_120
START = "messages.email.start"
MUTED = "messages.ntfy.muted_kinds"
REPORT_AT = "wifi.report_at"


def _settings(tmp_path: Path, *, seams: StoreSeams | None = None, user: int | None = None) -> SettingsFile:
    """The settings file of a site whose ``serve`` has run once."""
    state = tmp_path / "state.json"
    if not state.exists():
        serve = FileStateStore(state, clock=FixedClock(EPOCH), create=True)
        with serve.lock():
            serve.load()
    return SettingsFile(state, clock=FixedClock(EPOCH), seams=seams, user=user, lock_wait_s=0.05)


def _write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _raw(tmp_path: Path) -> object:
    return json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))


def _full_disk(_handle: int) -> None:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def _unsynced(_directory: Path) -> None:
    raise OSError(errno.EIO, os.strerror(errno.EIO))


@pytest.mark.os_agnostic
def test_a_site_nobody_changed_has_nothing_stored_and_gets_no_file(tmp_path: Path) -> None:
    assert _settings(tmp_path).read() == StoredSettings()
    assert not (tmp_path / "settings.json").exists()


@pytest.mark.os_agnostic
def test_a_stored_change_is_read_back_by_another_process_as_it_was_set(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    file.change(START, "never")
    file.change(MUTED, [_kinds()[0]])
    file.change(REPORT_AT, "06:30")

    read = _settings(tmp_path).read()

    assert dict(read.values) == {START: "never", MUTED: (_kinds()[0],), REPORT_AT: "06:30"}
    assert read.problem is None
    assert read.ignored == ()


def _kinds() -> tuple[str, ...]:
    return CHANGEABLE[MUTED].allowed


@pytest.mark.os_agnostic
def test_a_change_answers_with_what_is_stored_after_it(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    assert dict(file.change(START, "never").values) == {START: "never"}
    assert dict(file.change(START, "never").values) == {START: "never"}
    assert dict(file.change(START, None).values) == {}
    assert dict(file.change(START, None).values) == {}


@pytest.mark.os_agnostic
def test_a_reset_leaves_the_other_settings_alone(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    file.change(START, "never")
    file.change(REPORT_AT, "06:30")
    file.change(START, None)
    assert dict(file.read().values) == {REPORT_AT: "06:30"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["x", None])
def test_an_unknown_setting_is_refused_and_nothing_is_written(tmp_path: Path, value: str | None) -> None:
    with pytest.raises(UnknownSettingError):
        _settings(tmp_path).change("messages.email.recipients", value)
    assert not (tmp_path / "settings.json").exists()


@pytest.mark.os_agnostic
def test_a_refused_value_is_not_written(tmp_path: Path) -> None:
    with pytest.raises(ValueRefusedError):
        _settings(tmp_path).change(START, "sometimes")
    assert not (tmp_path / "settings.json").exists()


@pytest.mark.os_agnostic
def test_what_a_newer_version_stored_is_ignored_named_and_kept(tmp_path: Path) -> None:
    _write(tmp_path, {"format": 1, "settings": {"messages.sms.start": "never", START: "weekly", REPORT_AT: "06:30"}})
    file = _settings(tmp_path)

    read = file.read()
    assert dict(read.values) == {REPORT_AT: "06:30"}
    assert read.ignored == (START, "messages.sms.start")
    assert read.problem is None

    file.change(REPORT_AT, "07:15")
    assert _raw(tmp_path) == {
        "format": 1,
        "settings": {"messages.sms.start": "never", START: "weekly", REPORT_AT: "07:15"},
    }


@pytest.mark.os_agnostic
def test_a_newer_format_is_neither_read_nor_written_over(tmp_path: Path) -> None:
    path = _write(tmp_path, {"format": 2, "settings": {START: "never"}, "more": True})
    before = path.read_bytes()
    file = _settings(tmp_path)

    read = file.read()
    assert (dict(read.values), read.problem) == ({}, "newer")
    with pytest.raises(SettingsFromNewerVersionError):
        file.change(START, "always")
    file.set_aside_if_damaged()
    assert path.read_bytes() == before


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"[]",
        b"\xff\xfe",
        b'{"format": 1}',
        b'{"format": 1, "settings": []}',
        b'{"format": true, "settings": {}}',
        b'{"format": "1", "settings": {}}',
        b'{"format": 0, "settings": {}}',
        b'{"format": 1, "settings": {"a": NaN}}',
        b"[" * 100_000,
        b'{"format": 1, "settings": {}}' + b" " * 70_000,
    ],
)
def test_a_damaged_file_stores_nothing_and_is_set_aside_with_its_bytes(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(content)
    file = _settings(tmp_path)
    read = file.read()
    assert (dict(read.values), read.problem) == ({}, "damaged")

    file.set_aside_if_damaged()

    aside = tmp_path / f"settings.json.corrupt-{EPOCH}"
    assert aside.read_bytes() == content
    assert stat.S_IMODE(aside.stat().st_mode) == 0o600 or os.name == "nt"
    replaced = ReplacedFile(moved_to=aside, found_at=EPOCH)
    assert file.read() == StoredSettings(replaced=replaced)
    file.set_aside_if_damaged()
    assert file.read() == StoredSettings(replaced=replaced)
    file.forget_replaced(replaced)
    assert file.read() == StoredSettings()


@pytest.mark.os_agnostic
def test_a_change_to_a_damaged_file_keeps_the_damaged_bytes_first(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_bytes(b"{broken")
    file = _settings(tmp_path)
    file.change(START, "never")
    file.change(REPORT_AT, "06:30")
    kept = tmp_path / f"settings.json.corrupt-{EPOCH}"
    assert file.read() == StoredSettings(
        values={START: "never", REPORT_AT: "06:30"}, replaced=ReplacedFile(moved_to=kept, found_at=EPOCH)
    )
    assert kept.read_bytes() == b"{broken"


@pytest.mark.os_agnostic
def test_a_reset_replaces_a_damaged_file_too(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_bytes(b"{broken")
    after = _settings(tmp_path).change(START, None)
    assert after.problem is None
    assert _settings(tmp_path).read() == after
    assert after.replaced is not None


@pytest.mark.os_agnostic
def test_a_damaged_file_stays_where_it_is_when_the_change_is_refused_or_cannot_be_written(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_bytes(b"{broken")
    file = _settings(tmp_path)
    before = {entry.name for entry in tmp_path.iterdir()} | {"settings.json.lock"}

    def refuse(_stored: StoredSettings) -> None:
        raise ValueRefusedError("changed meanwhile")

    def no_rename(_temporary: str, _target: Path) -> None:
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    with pytest.raises(ValueRefusedError):
        file.change(START, "never", check=refuse)
    for seams in (StoreSeams(fsync=_full_disk), StoreSeams(replace=no_rename)):
        with pytest.raises(SettingsNotStoredError):
            _settings(tmp_path, seams=seams).change(START, "never")
        with pytest.raises(SettingsNotStoredError):
            _settings(tmp_path, seams=seams).set_aside_if_damaged()
    assert (tmp_path / "settings.json").read_bytes() == b"{broken"
    assert file.read().problem == "damaged"
    assert {entry.name for entry in tmp_path.iterdir()} == before


@pytest.mark.os_agnostic
def test_a_damaged_file_is_told_even_when_the_folder_cannot_be_synced(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_bytes(b"{broken")
    _settings(tmp_path, seams=StoreSeams(fsync_directory=_unsynced)).set_aside_if_damaged()
    assert _settings(tmp_path).read().replaced is not None


@pytest.mark.os_agnostic
def test_two_damaged_files_in_one_second_are_both_kept_and_only_the_told_one_is_forgotten(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    told: list[ReplacedFile] = []
    for content in (b"{one", b"{two"):
        (tmp_path / "settings.json").write_bytes(content)
        file.set_aside_if_damaged()
        replaced = file.read().replaced
        assert replaced is not None
        assert replaced.moved_to.read_bytes() == content
        told.append(replaced)
    file.forget_replaced(told[0])
    assert file.read().replaced == told[1]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "record",
    [
        7,
        {},
        {"moved_to": "settings.json.corrupt-1"},
        {"moved_to": "/etc/passwd", "found_at": 1},
        {"moved_to": "../settings.json.corrupt-1", "found_at": 1},
        {"moved_to": "settings.json.corrupt-1\n", "found_at": 1},
        {"moved_to": "settings.json.corrupt-1", "found_at": True},
        {"moved_to": "settings.json.corrupt-1", "found_at": -1},
        {"moved_to": "settings.json.corrupt-1", "found_at": 10**18},
    ],
)
def test_a_record_of_a_replaced_file_nobody_wrote_so_is_passed_over(tmp_path: Path, record: object) -> None:
    _write(tmp_path, {"format": 1, "settings": {START: "never"}, "replaced": record})
    assert _settings(tmp_path).read() == StoredSettings(values={START: "never"})


@pytest.mark.os_agnostic
def test_a_change_stored_while_the_damage_is_looked_at_is_not_set_aside(tmp_path: Path) -> None:
    other = _settings(tmp_path)
    (tmp_path / "settings.json").write_bytes(b"{broken")

    class Overtaken(SettingsFile):
        looks = 0

        def read(self) -> StoredSettings:
            seen = super().read()
            self.looks += 1
            if self.looks == 1:
                other.change(START, "never")
            return seen

    Overtaken(tmp_path / "state.json", clock=FixedClock(EPOCH)).set_aside_if_damaged()
    assert dict(other.read().values) == {START: "never"}


@pytest.mark.os_agnostic
def test_a_sound_file_is_not_set_aside(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    file.set_aside_if_damaged()
    assert not (tmp_path / "settings.json").exists()
    file.change(START, "never")
    file.set_aside_if_damaged()
    assert file.read() == StoredSettings(values={START: "never"})


@pytest.mark.os_agnostic
def test_a_full_disk_leaves_the_old_value_and_no_leftover(tmp_path: Path) -> None:
    _settings(tmp_path).change(START, "never")
    before = sorted(entry.name for entry in tmp_path.iterdir())

    with pytest.raises(SettingsNotStoredError):
        _settings(tmp_path, seams=StoreSeams(fsync=_full_disk)).change(START, "always")

    assert dict(_settings(tmp_path).read().values) == {START: "never"}
    assert sorted(entry.name for entry in tmp_path.iterdir()) == before


@pytest.mark.os_agnostic
def test_a_change_in_place_is_no_failure_when_only_the_folder_cannot_be_synced(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    file = _settings(tmp_path, seams=StoreSeams(fsync_directory=_unsynced))
    assert dict(file.change(START, "never").values) == {START: "never"}
    assert dict(file.read().values) == {START: "never"}
    assert "a power cut now could undo it" in caplog.text


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "unknown",
    [
        pytest.param('"' + "x" * 65_480 + '"', id="size"),
        pytest.param("[" * 190 + "]" * 190, id="depth"),
        pytest.param("1e400", id="number"),
    ],
)
def test_a_change_never_writes_a_file_its_own_reader_refuses(tmp_path: Path, unknown: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"format": 1, "settings": {"of.later": ' + unknown + "}}", encoding="utf-8")
    before = path.read_bytes()
    file = _settings(tmp_path)
    assert file.read().ignored == ("of.later",), "the file is sound before the change"

    with pytest.raises(SettingsNotStoredError, match="could not be read back"):
        file.change(START, "never")

    assert path.read_bytes() == before
    assert file.read().ignored == ("of.later",)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("setting_id", "value"), [(MUTED, ["wedged", "station-dead"]), (MUTED, []), (START, "never"), (REPORT_AT, None)]
)
def test_a_change_already_in_place_writes_nothing_and_succeeds_on_a_full_disk(
    tmp_path: Path, setting_id: str, value: object
) -> None:
    first = _settings(tmp_path).change(setting_id, value)
    path = tmp_path / "settings.json"
    before = (path.read_bytes(), path.stat().st_ino) if path.exists() else None

    assert _settings(tmp_path, seams=StoreSeams(fsync=_full_disk)).change(setting_id, value) == first

    assert ((path.read_bytes(), path.stat().st_ino) if path.exists() else None) == before


@pytest.mark.os_agnostic
def test_a_file_that_cannot_be_opened_is_an_error_not_an_empty_answer(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    (tmp_path / "settings.json").mkdir()
    with pytest.raises(OSError, match=r"settings\.json"):
        file.read()
    with pytest.raises(SettingsNotStoredError):
        file.change(START, "never")


@pytest.mark.os_agnostic
def test_the_file_is_private(tmp_path: Path) -> None:
    _settings(tmp_path).change(START, "never")
    assert stat.S_IMODE((tmp_path / "settings.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "settings.json.lock").stat().st_mode) == 0o600


@pytest.mark.os_agnostic
def test_another_user_than_serves_may_not_change_and_leaves_nothing(tmp_path: Path) -> None:
    before = _settings(tmp_path)
    names = sorted(entry.name for entry in tmp_path.iterdir())
    with pytest.raises(StateFileForeignOwnerError):
        _settings(tmp_path, user=os.geteuid() + 1).change(START, "never")
    assert sorted(entry.name for entry in tmp_path.iterdir()) == names
    assert before.read() == StoredSettings()


@pytest.mark.os_agnostic
def test_another_user_than_serves_replaces_no_damaged_file(tmp_path: Path) -> None:
    file = _settings(tmp_path, user=os.geteuid() + 1)
    (tmp_path / "settings.json").write_bytes(b"{broken")
    names = sorted(entry.name for entry in tmp_path.iterdir())
    with pytest.raises(StateFileForeignOwnerError):
        file.set_aside_if_damaged()
    assert sorted(entry.name for entry in tmp_path.iterdir()) == names


@pytest.mark.os_agnostic
def test_another_user_than_serves_forgets_no_replaced_file(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    (tmp_path / "settings.json").write_bytes(b"{broken")
    file.set_aside_if_damaged()
    replaced = file.read().replaced
    assert replaced is not None
    with pytest.raises(StateFileForeignOwnerError):
        _settings(tmp_path, user=os.geteuid() + 1).forget_replaced(replaced)
    assert file.read().replaced == replaced


@pytest.mark.os_agnostic
def test_a_site_serve_never_ran_on_cannot_be_changed(tmp_path: Path) -> None:
    file = SettingsFile(tmp_path / "nowhere" / "state.json", clock=FixedClock(EPOCH))
    assert file.read() == StoredSettings()
    with pytest.raises(StateFileMissingError):
        file.change(START, "never")


@pytest.mark.os_agnostic
def test_the_callers_check_sees_what_is_stored_and_can_stop_the_change(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    file.change(START, "never")
    seen: list[Mapping[str, SettingValue]] = []

    class StopError(Exception):
        pass

    def check(stored: StoredSettings) -> None:
        seen.append(dict(stored.values))
        raise StopError

    with pytest.raises(StopError):
        file.change(START, "always", check=check)
    assert seen == [{START: "never"}]
    assert dict(file.read().values) == {START: "never"}


@pytest.mark.os_agnostic
def test_nobody_else_can_change_anything_while_the_caller_checks(tmp_path: Path) -> None:
    held: list[str] = []

    def check(_stored: StoredSettings) -> None:
        held.append(try_lock_from_another_thread(tmp_path / "settings.json.lock"))

    _settings(tmp_path).change(START, "never", check=check)
    assert held == ["timed out"]


@pytest.mark.os_agnostic
def test_a_change_that_cannot_get_the_lock_is_not_stored(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    with FileLock(tmp_path / "settings.json.lock"), pytest.raises(SettingsNotStoredError, match="another change"):
        file.change(START, "never")
    assert file.read() == StoredSettings()


@pytest.mark.os_agnostic
def test_two_writers_at_once_lose_no_change(tmp_path: Path) -> None:
    ids = [f"messages.{notifier}.{part}" for notifier in ("email", "ntfy") for part in ("start", "alerts")]
    _settings(tmp_path)
    ready = threading.Barrier(len(ids))
    failed: list[BaseException] = []

    def one(setting_id: str) -> None:
        file = SettingsFile(tmp_path / "state.json", clock=FixedClock(EPOCH), lock_wait_s=20)
        try:
            ready.wait(timeout=10)
            for value in ("never", "always", "on_error", "never"):
                file.change(setting_id, value)
        except BaseException as exc:
            failed.append(exc)

    threads = [threading.Thread(target=one, args=(each,)) for each in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert failed == []
    assert dict(_settings(tmp_path).read().values) == dict.fromkeys(ids, "never")


@pytest.mark.os_agnostic
def test_a_change_removes_what_a_hard_exit_left_and_nothing_else(tmp_path: Path) -> None:
    file = _settings(tmp_path)
    left, other = tmp_path / ".settings.json.ab12_x.tmp", tmp_path / ".settings.json.mine.bak"
    left.write_text("half", encoding="utf-8")
    other.write_text("mine", encoding="utf-8")
    file.change(START, "never")
    assert (left.exists(), other.exists()) == (False, True)
