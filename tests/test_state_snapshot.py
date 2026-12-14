"""The state store's one lock-free reader, and a save that such a reader cannot make fail.

``self-check`` (and M3's ``repair`` before its quiet wait) reads the state without the state lock:
it must never wait for a pass, never write, never sweep a temporary file and never move a corrupt
file aside. A save replaces the file through the directory, so a reader holding the file open
never makes it fail; the overlap is run for real here.
"""

from __future__ import annotations

import errno
import os
import stat
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import own_user, runs_as_root, try_lock_from_another_thread
from filelock import FileLock

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, StoreSeams, probe_state_access
from soundtouch_watchdog.application.state import FailingPasses, StoredState
from soundtouch_watchdog.domain.errors import (
    StateFileCorruptError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
    StateUnreadableReason,
)

EPOCH = 1_790_519_120
#: Saves the writer makes while a reader keeps reading; enough for the two to overlap many times.
OVERLAP_SAVES = 200
#: How long the test waits for its reader thread; never the bound under test.
JOIN_S = 30.0
SAVED = replace(StoredState.fresh(), service_version="0.137.1", failing_passes=FailingPasses(consecutive=1, since=60))
NEEDS_UNREACHABLE_FILES = pytest.mark.skipif(
    runs_as_root(),
    reason="needs a file this user may not read: POSIX modes, and root reads any file",
)


def _saved(tmp_path: Path, *, seams: StoreSeams | None = None) -> FileStateStore:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        store.load()
        store.save(SAVED)
    if seams is None:
        return store
    return FileStateStore(store.path, clock=FixedClock(EPOCH), create=False, seams=seams)


def _listing(directory: Path) -> dict[str, tuple[int, int]]:
    """Every entry with its size and modification time: what a reader must leave as it was."""
    return {entry.name: (entry.stat().st_size, entry.stat().st_mtime_ns) for entry in directory.iterdir()}


# --- the snapshot -------------------------------------------------------------------------------


def test_a_snapshot_returns_the_stored_state(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    assert FileStateStore(store.path, clock=FixedClock(EPOCH), create=False).snapshot() == SAVED


def test_a_held_lock_does_not_block_a_snapshot_and_the_snapshot_takes_no_lock(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    reader = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    holder = FileLock(store.lock_path, fallback_to_soft=False)
    with holder.acquire(timeout=0):
        started = time.monotonic()
        assert reader.snapshot() == SAVED
        assert time.monotonic() - started < 1.0
    # A reader that had taken the lock would still hold it, or have waited above.
    assert try_lock_from_another_thread(store.lock_path) == "acquired"


def test_a_snapshot_creates_no_lock_file_and_writes_nothing(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    store.lock_path.unlink(missing_ok=True)
    before = _listing(store.path.parent)
    FileStateStore(store.path, clock=FixedClock(EPOCH), create=False).snapshot()
    assert _listing(store.path.parent) == before


def test_a_corrupt_file_is_refused_and_left_byte_for_byte_even_by_serves_store(tmp_path: Path) -> None:
    # serve's own store moves a corrupt file aside on load; its snapshot never does.
    store = _saved(tmp_path)
    store.path.write_bytes(b"{not json \x00\xff")
    before = _listing(store.path.parent)
    with pytest.raises(StateFileCorruptError) as refused:
        store.snapshot()
    assert refused.value.path == store.path
    assert store.path.read_bytes() == b"{not json \x00\xff"
    assert _listing(store.path.parent) == before


def test_a_temp_file_a_hard_exit_left_is_left_alone(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    handle, name = tempfile.mkstemp(dir=store.path.parent, prefix=".state.json.", suffix=".tmp")
    os.close(handle)
    store.snapshot()
    assert Path(name).exists()


def test_a_missing_file_is_refused_even_by_serves_store_and_nothing_is_made(tmp_path: Path) -> None:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with pytest.raises(StateFileMissingError) as refused:
        store.snapshot()
    assert refused.value.path == store.path
    assert not store.path.parent.exists()


def test_a_snapshot_refuses_a_state_file_another_user_owns(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False, user=own_user()[0] + 1)
    with pytest.raises(StateFileForeignOwnerError):
        another.snapshot()


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not search: POSIX modes, and root searches any directory",
)
def test_a_snapshot_refuses_a_state_directory_this_user_may_not_reach(tmp_path: Path) -> None:
    store = _saved(tmp_path)
    store.path.parent.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError):
            FileStateStore(store.path, clock=FixedClock(EPOCH), create=False).snapshot()
    finally:
        store.path.parent.chmod(0o700)


def test_a_snapshot_refuses_a_name_the_system_refuses(tmp_path: Path) -> None:
    # What stat raises on a file system that refuses a character in a name: errno EINVAL.
    def name_refused(path: Path) -> os.stat_result:
        raise OSError(errno.EINVAL, "Invalid argument", str(path))

    reader = _saved(tmp_path, seams=StoreSeams(stat=name_refused))
    with pytest.raises(StateFileUnreadableError) as refused:
        reader.snapshot()
    assert (refused.value.path, refused.value.reason) == (reader.path, StateUnreadableReason.INVALID_NAME)


@NEEDS_UNREACHABLE_FILES
def test_a_read_refused_is_refused_as_unreadable(tmp_path: Path) -> None:
    reader = _saved(tmp_path)
    reader.path.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError) as refused:
            reader.snapshot()
    finally:
        reader.path.chmod(0o600)
    assert refused.value.path == reader.path


# --- the save a reader cannot break -------------------------------------------------------------


def test_a_replace_refused_fails_the_save_and_keeps_the_old_file(tmp_path: Path) -> None:
    calls: list[str] = []

    def never(_source: str, target: Path) -> None:
        calls.append("replace")
        raise PermissionError(errno.EACCES, "Permission denied", str(target))

    store = _saved(tmp_path, seams=StoreSeams(replace=never))
    before = store.path.read_bytes()
    with store.lock(), pytest.raises(PermissionError):
        store.save(replace(SAVED, service_version="0.138.0"))
    assert calls == ["replace"]
    assert store.path.read_bytes() == before
    assert sorted({p.name for p in store.path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]


def test_a_file_held_open_by_a_reader_does_not_fail_the_save(tmp_path: Path) -> None:
    # The overlap for real: the replace swaps the directory entry, which an open reader never stops.
    store = _saved(tmp_path)
    newer = replace(SAVED, service_version="0.138.0")
    with store.path.open("rb") as held:
        writer = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
        with writer.lock():
            writer.save(newer)
        assert not held.closed
    assert store.snapshot() == newer
    assert stat.S_ISREG(store.path.stat().st_mode)


# --- the corrupt file's recovery a reader cannot break --------------------------------------------

CORRUPT = b"{not json \x00\xff"


def _corrupt(tmp_path: Path) -> Path:
    """A corrupt state file where serve's store will look, as a reader may be holding it."""
    path = _saved(tmp_path).path
    path.write_bytes(CORRUPT)
    return path


def test_the_state_path_holds_the_corrupt_bytes_until_the_fresh_state_replaces_them(tmp_path: Path) -> None:
    # A lock-free reader between the copy and the replace must meet the corrupt file, never no
    # file: that would be "no state file, only serve creates it" while serve is writing one.
    path = _corrupt(tmp_path)
    seen: list[tuple[bool, bytes | None]] = []

    def replace_file(source: str, target: Path) -> None:
        seen.append((target.exists(), target.read_bytes() if target.exists() else None))
        Path(source).replace(target)

    serve = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(replace=replace_file))
    with serve.lock():
        loaded = serve.load()
    assert seen == [(True, CORRUPT)]
    copy = path.with_name(f"state.json.corrupt-{EPOCH}")
    assert copy.read_bytes() == CORRUPT
    assert loaded == StoredState.fresh(corrupt_notice=loaded.corrupt_notice)
    assert loaded.corrupt_notice is not None
    assert loaded.corrupt_notice.moved_to == copy
    assert serve.snapshot() == loaded


def test_a_replace_over_a_corrupt_file_refused_fails_and_leaves_only_it(tmp_path: Path) -> None:
    # The state file still holds the corrupt bytes, so the copy goes too: the next pass makes it
    # again, and failed passes do not pile up copies of one corrupt file.
    def never(_source: str, target: Path) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(target))

    path = _corrupt(tmp_path)
    serve = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(replace=never))
    with serve.lock(), pytest.raises(PermissionError):
        serve.load()
    assert path.read_bytes() == CORRUPT
    assert sorted({p.name for p in path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]


def test_a_corrupt_file_held_open_by_a_reader_is_still_replaced(tmp_path: Path) -> None:
    # The overlap for real: self-check's snapshot or write probe has the corrupt file open while
    # serve's load replaces it.
    path = _corrupt(tmp_path)
    with path.open("rb") as held:
        serve = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
        with serve.lock():
            loaded = serve.load()
        assert held.read() == CORRUPT
    assert path.with_name(f"state.json.corrupt-{EPOCH}").read_bytes() == CORRUPT
    assert loaded.corrupt_notice is not None
    assert serve.snapshot() == loaded


# --- a reader and a writer in a loop ------------------------------------------------------------


def test_a_reader_looping_beside_a_writer_fails_neither(tmp_path: Path) -> None:
    # self-check's two lock-free touches of the file (the snapshot and the write probe) run in a
    # loop while serve's store saves again and again: no save may fail, no read may be refused.
    store = _saved(tmp_path)
    reader = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    stop = threading.Event()
    failures: list[BaseException] = []
    reads: list[bool] = []

    def keep_reading() -> None:
        while not stop.is_set():
            try:
                reader.snapshot()
                assert probe_state_access(store.path).file_writable
            except BaseException as exc:  # recorded for the assertion below, in the test's thread
                failures.append(exc)
                return
            reads.append(True)

    worker = threading.Thread(target=keep_reading)
    worker.start()
    try:
        for count in range(OVERLAP_SAVES):
            with store.lock():
                store.save(replace(SAVED, service_version=f"0.{count}"))
    finally:
        stop.set()
        worker.join(timeout=JOIN_S)
    assert not worker.is_alive()
    assert failures == []
    assert reads
    assert store.snapshot().service_version == f"0.{OVERLAP_SAVES - 1}"
