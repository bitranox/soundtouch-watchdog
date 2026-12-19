"""The check at ``serve``'s start: a damaged Wi-Fi sample database is moved aside with its -wal and -shm.

Every test runs a real ``sqlite3`` file in ``tmp_path``; a damaged file is made by writing bytes
over a real one, and a held lock by a second real connection.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb, set_aside_if_damaged

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_linux

NOW = 1_800_000_000
COMPANIONS = ("-wal", "-shm")


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / DB_FILE_NAME


def _sound(path: Path) -> None:
    with WatchdogDb.open(path):
        pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def _with_companions(path: Path, body: bytes) -> dict[str, bytes]:
    """``path`` and its -wal and -shm, each holding its own garbage; what the file and its -wal hold, by name.

    The -shm is left out of what is held: it is SQLite's index of the -wal, which any open rebuilds.
    """
    path.write_bytes(body)
    for suffix in COMPANIONS:
        path.with_name(path.name + suffix).write_bytes(f"garbage of {suffix}".encode())
    wal = path.with_name(path.name + "-wal")
    return {path.name: body, wal.name: wal.read_bytes()}


def _schema_version(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        return int(connection.execute("SELECT max(version) FROM schema_version").fetchone()[0])


def test_a_missing_file_is_no_damage_and_nothing_is_created(tmp_path: Path) -> None:
    assert set_aside_if_damaged(_db_path(tmp_path), now=NOW) is None
    assert _names(tmp_path) == []


def test_a_sound_database_is_left_untouched(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _sound(path)
    before = _sha256(path)
    assert set_aside_if_damaged(path, now=NOW) is None
    assert _sha256(path) == before
    # The check's read may leave an empty -wal and its -shm, as any reader of a WAL file does.
    assert set(_names(tmp_path)) <= {DB_FILE_NAME, *(DB_FILE_NAME + suffix for suffix in COMPANIONS)}


def test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    held = _with_companions(path, b"no database at all " * 400)
    moved = set_aside_if_damaged(path, now=NOW)
    stamp = f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert moved == tmp_path / stamp
    # The three stay together under one name: SQLite pairs a file with its -wal by name alone.
    assert _names(tmp_path) == [stamp, f"{stamp}-shm", f"{stamp}-wal"]
    assert {name: (tmp_path / name.replace(DB_FILE_NAME, stamp)).read_bytes() for name in held} == held
    _sound(path)
    assert _schema_version(path) == 1


def test_a_database_cut_in_half_is_moved_aside(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _sound(path)
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])
    assert set_aside_if_damaged(path, now=NOW) == tmp_path / f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert not path.exists()


def _with_bad_cell_pointer(path: Path) -> None:
    """A database SQLite opens and reads, whose ``quick_check`` answers with a finding row, not an error."""
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE t (a INTEGER PRIMARY KEY, b TEXT)")
        connection.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 100) for i in range(200)])
    connection.close()
    data = bytearray(path.read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    # The first cell pointer of the table's second leaf page (page 3), aimed into its own header.
    third = 2 * page_size
    data[third + 8 : third + 10] = (5).to_bytes(2, "big")
    path.write_bytes(bytes(data))


def test_a_database_whose_quick_check_reports_a_finding_is_moved_aside(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _with_bad_cell_pointer(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] != "ok"
    connection.close()
    assert set_aside_if_damaged(path, now=NOW) == tmp_path / f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert not path.exists()


def test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it(
    tmp_path: Path,
) -> None:
    path = _db_path(tmp_path)
    first = _with_companions(path, b"the first damaged file " * 400)
    set_aside_if_damaged(path, now=NOW)
    _with_companions(path, b"the second damaged file " * 400)
    moved = set_aside_if_damaged(path, now=NOW)
    stamp = f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert moved == tmp_path / f"{stamp}-1"
    assert {name: (tmp_path / name.replace(DB_FILE_NAME, stamp)).read_bytes() for name in first} == first
    assert (tmp_path / f"{stamp}-1-wal").exists()


def test_a_write_lock_another_connection_holds_does_not_stop_the_check(tmp_path: Path) -> None:
    # A WAL reader never waits for a writer, so BEGIN IMMEDIATE elsewhere leaves the check its answer.
    path = _db_path(tmp_path)
    _sound(path)
    holder = sqlite3.connect(path, autocommit=True)
    try:
        holder.execute("BEGIN IMMEDIATE")
        assert set_aside_if_damaged(path, now=NOW) is None
    finally:
        holder.close()
    assert path.exists()


def test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays(tmp_path: Path) -> None:
    # Only an exclusive lock keeps a WAL reader out: the check waits its busy timeout, then leaves
    # the file for the open to report.
    path = _db_path(tmp_path)
    _sound(path)
    holder = sqlite3.connect(path, autocommit=True)
    try:
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("CREATE TABLE held (a)")
        holder.execute("COMMIT")
        started = time.monotonic()
        assert set_aside_if_damaged(path, now=NOW, busy_timeout_ms=200) is None
        elapsed = time.monotonic() - started
    finally:
        holder.close()
    assert 0.2 <= elapsed < 5.0
    assert [name for name in _names(tmp_path) if ".corrupt-" in name] == []
    assert path.exists()
