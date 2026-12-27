"""The watchdog's SQLite store: open, migrations, the round write, retention and the Wi-Fi set.

Every test runs a real ``sqlite3`` database in ``tmp_path``. Locks are taken by a second real
connection, never simulated. The file-mode test sets the process umask: that is process-global
state, an edge of the operating system, so it is set and restored around the one test that needs it.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from soundtouch_watchdog.adapters.store import sqlite as sqlite_store
from soundtouch_watchdog.adapters.store.sqlite import (
    DB_FILE_NAME,
    MIGRATIONS,
    SCHEMA_V1,
    SQLITE_FLOOR,
    PerCallWifiSet,
    WatchdogDb,
    fault_of,
    require_sqlite,
)
from soundtouch_watchdog.domain import errors
from soundtouch_watchdog.domain.errors import (
    WIFI_STORE_REFUSALS,
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import (
    Interface,
    NetworkState,
    RoundWritten,
    Sample,
    SshOutcome,
    UnstoredReading,
    WifiSetEntry,
    WifiSpeaker,
)
from soundtouch_watchdog.domain.wifi_report import Link, Reading

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from soundtouch_watchdog.application.ports import SampleReader, SamplerStore, SampleSink, WifiSetStore

pytestmark = pytest.mark.os_linux

NOW = 1_800_000_000
MINUTE = 1_800_000_060
SPEAKER_1 = "F0F000000001"
SPEAKER_2 = "F0F000000002"


def _sample(device_id: str = SPEAKER_1, ts: int = MINUTE, **changes: Any) -> Sample:
    base = Sample(
        device_id=device_id,
        ts=ts,
        name="Speaker 1",
        ip="192.0.2.5",
        reachable=True,
        ssh_outcome=SshOutcome.OK,
        connected=True,
        bssid="f0:f0:00:00:00:1f",
        ssid="Example-SSID",
        freq_mhz=5300,
        signal_dbm=-61,
        signal_avg_dbm=-60,
        tx_bitrate_mbit=65.0,
        rx_bitrate_mbit=72.2,
        tx_retries=3,
        tx_failed=1,
        tx_packets=1000,
        rx_packets=2000,
        inactive_ms=40,
        error=None,
        took_ms=120,
    )
    return dataclasses.replace(base, **changes)


# Each refusal test catches SQLite's own error too, so a refusal that escapes untranslated fails an
# assertion naming it rather than erroring out of the test.
_REFUSALS = (WifiStoreError, sqlite3.Error)


def _open(path: Path, *, read_only: bool = False, busy_timeout_ms: int = 5000) -> WatchdogDb:
    return WatchdogDb.open(path, read_only=read_only, busy_timeout_ms=busy_timeout_ms, now=lambda: NOW)


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / DB_FILE_NAME


def _rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(path, autocommit=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------------------------- open


def test_a_new_file_holds_schema_version_1_the_four_tables_and_its_pragmas(tmp_path: Path) -> None:
    path = _db_path(tmp_path)

    with _open(path):
        pass

    assert _rows(path, "SELECT version, applied_at FROM schema_version") == [(1, NOW)]
    tables = _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    assert tables == [("import_done",), ("sample",), ("schema_version",), ("wifi_speaker",)]
    assert _rows(path, "PRAGMA auto_vacuum") == [(2,)]
    assert _rows(path, "PRAGMA journal_mode") == [("wal",)]


def test_a_second_open_migrates_nothing(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    with _open(path):
        pass

    assert _rows(path, "SELECT count(*) FROM schema_version") == [(1,)]
    assert MIGRATIONS[-1][0] == 1


def test_the_sample_table_has_one_column_per_sample_field_in_order(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    columns = [row[1] for row in _rows(path, "PRAGMA table_info(sample)")]

    assert columns == [field.name for field in dataclasses.fields(Sample)]


def test_a_version_0_file_already_in_wal_mode_still_gets_incremental_vacuum(tmp_path: Path) -> None:
    # A file left between its first journal_mode write and its first table (a crash at creation):
    # page 1 exists, so the auto_vacuum pragma alone no longer takes effect.
    path = _db_path(tmp_path)
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.close()
    assert _rows(path, "PRAGMA auto_vacuum") == [(0,)]

    with _open(path):
        pass

    assert _rows(path, "PRAGMA auto_vacuum") == [(2,)]
    assert _rows(path, "SELECT version FROM schema_version") == [(1,)]


def _make_version_2(path: Path) -> None:
    with _open(path):
        pass
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (2, ?)", (NOW,))
    connection.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_a_newer_file_is_refused_naming_both_versions_and_left_untouched(tmp_path: Path, *, read_only: bool) -> None:
    path = _db_path(tmp_path)
    _make_version_2(path)
    before = _sha256(path)

    with pytest.raises(DatabaseNewerError) as refused:
        _open(path, read_only=read_only)

    assert (refused.value.stored, refused.value.known) == (2, 1)
    assert "version 2" in str(refused.value)
    assert "1" in str(refused.value)
    assert _sha256(path) == before
    assert _rows(path, "SELECT version FROM schema_version ORDER BY version") == [(1,), (2,)]


def test_a_read_only_open_refuses_a_missing_file_and_creates_none(tmp_path: Path) -> None:
    path = _db_path(tmp_path)

    # WifiStoreError too: without the check, SQLite's own refusal would be what the open raises.
    with pytest.raises((DatabaseMissingError, WifiStoreError)) as refused:
        _open(path, read_only=True)

    assert isinstance(refused.value, DatabaseMissingError)
    assert not path.exists()


def test_a_read_only_open_refuses_a_file_not_yet_migrated(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    path.touch()

    with pytest.raises(DatabaseOlderError) as refused:
        _open(path, read_only=True)

    assert (refused.value.stored, refused.value.known) == (0, 1)


def test_a_read_only_open_cannot_write(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    with _open(path, read_only=True) as reader, pytest.raises(_REFUSALS) as refused:
        reader.write_round([_sample()])

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.OTHER
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)


def test_sqlite_older_than_the_floor_is_refused_naming_both_versions() -> None:
    with pytest.raises(SqliteTooOldError) as refused:
        require_sqlite((3, 29, 9))

    assert "3.29.9" in str(refused.value)
    assert "3.30.0" in str(refused.value)


def _refusal(version: tuple[int, int, int]) -> SqliteTooOldError | None:
    try:
        require_sqlite(version)
    except SqliteTooOldError as refused:
        return refused
    return None


def test_sqlite_at_the_floor_and_the_linked_one_are_accepted() -> None:
    assert SQLITE_FLOOR == (3, 30, 0)
    assert _refusal((3, 30, 0)) is None
    assert _refusal(sqlite3.sqlite_version_info) is None


def test_the_file_its_wal_and_its_shm_are_0600_under_a_umask_of_022(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    previous = os.umask(0o022)
    try:
        with _open(path) as db:
            db.write_round([_sample()])
            modes = {
                name: stat.S_IMODE(path.with_name(f"{path.name}{name}").stat().st_mode) for name in ("", "-wal", "-shm")
            }
    finally:
        os.umask(previous)

    assert modes == {"": 0o600, "-wal": 0o600, "-shm": 0o600}


def test_the_context_manager_closes_the_connection(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        pass

    # A closed connection is the caller's bug, not a fault of the store: it is never a WifiStoreError.
    with pytest.raises((sqlite3.ProgrammingError, WifiStoreError)) as misused:
        db.device_ids()

    assert isinstance(misused.value, sqlite3.ProgrammingError), misused.value


# -------------------------------------------------------------------------------------- connections


@pytest.mark.parametrize("read_only", [True, False])
def test_a_reader_that_has_read_sees_a_row_committed_after_that_read(tmp_path: Path, *, read_only: bool) -> None:
    path = _db_path(tmp_path)
    with _open(path) as writer, _open(path, read_only=read_only) as reader:
        assert reader.device_ids() == ()

        writer.write_round([_sample()])

        assert reader.device_ids() == (SPEAKER_1,)


#: What journal_size_limit cuts the -wal back to: one default autocheckpoint of 1000 4-KiB pages.
_WAL_LIMIT = 4 * 1024 * 1024
#: A filler written by another connection, so the -wal grows well past the limit first.
_FILLER = 10 * 1024 * 1024


@pytest.mark.parametrize("reopened", [False, True], ids=["fresh", "reopened"])
def test_the_wal_shrinks_back_to_the_limit_after_a_checkpoint(tmp_path: Path, *, reopened: bool) -> None:
    # The limit is a setting of each connection, never stored in the file: a reopened file needs it
    # set again. Another connection (with no limit) grows the -wal to its high-water mark and its
    # autocheckpoint copies it all back; the next write through the store restarts the -wal, and
    # only a limit cuts the file back then.
    path = _db_path(tmp_path)
    if reopened:
        _open(path).close()
    wal = path.with_name(f"{path.name}-wal")
    with _open(path) as db:
        other = sqlite3.connect(path, autocommit=True)
        try:
            other.execute("CREATE TABLE filler (data BLOB)")
            other.execute("INSERT INTO filler VALUES (randomblob(?))", (_FILLER,))
        finally:
            other.close()
        grown = wal.stat().st_size
        db.write_round([_sample()])
        shrunk = wal.stat().st_size
    assert grown > _FILLER
    assert 0 < shrunk <= _WAL_LIMIT


# ------------------------------------------------------------------------------------------- writes


def test_write_round_counts_inserted_and_ignored_and_keeps_the_row_stored_first(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        first = db.write_round([_sample(), _sample(SPEAKER_2)])
        again = db.write_round([_sample(signal_dbm=-90, took_ms=999), _sample(SPEAKER_2, ts=MINUTE + 60)])

    assert first == RoundWritten(inserted=2, ignored=0)
    assert again == RoundWritten(inserted=1, ignored=1)
    kept = _rows(path, "SELECT signal_dbm, took_ms FROM sample WHERE device_id = 'F0F000000001'")
    assert kept == [(-61, 120)]


_SAMPLE_COLUMNS = tuple(field.name for field in dataclasses.fields(Sample))
#: The sample's readings a speaker prints as a whole number: SQLite INTEGER columns that may be NULL.
_INTEGER_READINGS = (
    "freq_mhz",
    "signal_dbm",
    "signal_avg_dbm",
    "tx_retries",
    "tx_failed",
    "tx_packets",
    "rx_packets",
    "inactive_ms",
)


def test_the_integer_readings_are_every_nullable_integer_column_a_speaker_prints(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass
    columns = _rows(path, "PRAGMA table_info(sample)")
    nullable = {str(row[1]) for row in columns if row[2] == "INTEGER" and row[3] == 0}
    # connected is a flag the parser sets, took_ms the probe's own wall time: neither is printed.
    assert nullable - {"connected", "took_ms"} == set(_INTEGER_READINGS)


@pytest.mark.parametrize("value", [2**63, -(2**63) - 1], ids=["above", "below"])
@pytest.mark.parametrize("column", _INTEGER_READINGS)
def test_a_reading_past_sqlites_integer_is_stored_absent_and_the_rounds_other_rows_are_written(
    tmp_path: Path, column: str, value: int
) -> None:
    path = _db_path(tmp_path)
    beyond = _sample(SPEAKER_2, name="Speaker 2", **{column: value})
    with _open(path) as db:
        written = db.write_round([_sample(), beyond])
    unstored = UnstoredReading(device_id=SPEAKER_2, name="Speaker 2", ip="192.0.2.5", column=column)
    assert written == RoundWritten(inserted=2, ignored=0, unstored=(unstored,))
    stored = [
        dict(zip(_SAMPLE_COLUMNS, row, strict=True)) for row in _rows(path, "SELECT * FROM sample ORDER BY device_id")
    ]
    # Only that one field is absent: the speaker's other readings and the other speaker's row stay.
    assert stored == [dataclasses.asdict(_sample()), dataclasses.asdict(beyond) | {column: None}]


@pytest.mark.parametrize("value", [2**63 - 1, -(2**63)], ids=["largest", "smallest"])
def test_a_reading_at_sqlites_integer_bounds_is_stored_as_given(tmp_path: Path, value: int) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        written = db.write_round([_sample(tx_packets=value)])
    assert written == RoundWritten(inserted=1, ignored=0)
    assert _rows(path, "SELECT tx_packets FROM sample") == [(value,)]


def test_write_round_stores_every_field_as_given(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    lost = _sample(ssh_outcome=SshOutcome.LOST, connected=None, bssid=None, error="Connection timed out")
    with _open(path) as db:
        db.write_round([lost])

    row = _rows(path, "SELECT * FROM sample")[0]

    assert row[4:7] == (1, "lost", None)
    assert row[-2:] == ("Connection timed out", 120)


def _hold_write_lock(path: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(path, autocommit=True)
    holder.execute("BEGIN IMMEDIATE")
    return holder


def test_write_round_waits_for_the_busy_timeout_then_raises_busy(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path, busy_timeout_ms=200) as db:
        holder = _hold_write_lock(path)
        started = time.monotonic()
        try:
            with pytest.raises(_REFUSALS) as refused:
                db.write_round([_sample()])
            elapsed = time.monotonic() - started
        finally:
            holder.close()
        assert isinstance(refused.value, WifiStoreError), refused.value
        assert db.write_round([_sample()]) == RoundWritten(inserted=1, ignored=0)

    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert fault_of(refused.value.__cause__) is StoreFault.BUSY
    assert 0.15 <= elapsed <= 2.0


def test_a_migration_waits_for_the_write_lock_even_after_reading_the_version(tmp_path: Path) -> None:
    # A migration reads the stored version inside its transaction (two first opens race otherwise):
    # a deferred BEGIN takes a read snapshot there, and its first write then fails BUSY at once
    # instead of waiting for the lock.
    path = _db_path(tmp_path)
    _make_empty_wal_file(path)
    holder = _hold_write_lock(path)
    started = time.monotonic()
    try:
        with pytest.raises(_REFUSALS) as refused:
            _open(path, busy_timeout_ms=200)
        elapsed = time.monotonic() - started
    finally:
        holder.close()

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert 0.15 <= elapsed <= 2.0


def _make_empty_wal_file(path: Path) -> None:
    """A file with no table yet, already incremental and in WAL mode, as a first open leaves it."""
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.close()


def test_a_second_first_open_finds_the_migration_done_while_it_waited(tmp_path: Path) -> None:
    # Another process holds the write lock and migrates the new file; this open read version 0
    # before it waited for the lock, so it must read the version again once it holds the lock.
    path = _db_path(tmp_path)
    _make_empty_wal_file(path)
    holder = _hold_write_lock(path)
    opened: list[bool] = []
    failed: list[BaseException] = []

    def first_open() -> None:
        try:
            # A connection is closed in the thread that opened it.
            _open(path, busy_timeout_ms=5000).close()
            opened.append(True)
        except BaseException as error:  # handed to the test's thread, which asserts on it
            failed.append(error)

    waiter = threading.Thread(target=first_open)
    waiter.start()
    # Long enough for the open to read version 0 and block on the lock; were it slower, it would
    # read version 1 before its transaction and pass the same way.
    time.sleep(0.5)
    holder.executescript(SCHEMA_V1)
    holder.execute("INSERT INTO schema_version (version, applied_at) VALUES (1, ?)", (NOW - 60,))
    holder.execute("COMMIT")
    holder.close()
    waiter.join(timeout=10)

    assert failed == []
    assert opened == [True]
    assert _rows(path, "SELECT version, applied_at FROM schema_version") == [(1, NOW - 60)]


#: The two roles that open a new file at once on serve's first start with sampling on: the
#: sampler's own open and the first site pass's per-call set write.
#:
#: Each child sleeps a random 0-1 ms before every statement the store sends, through a connection
#: factory set in the child alone. Without it the two children run in lockstep and never meet the
#: race: with the retry in ``_enter_wal`` removed, lockstep children failed 0 first opens of 2000,
#: jittered ones 54 of 2000, each within milliseconds.
_FIRST_OPEN_CHILD = """
import random
import sqlite3
import sys
import time
from pathlib import Path

from soundtouch_watchdog.adapters.store.sqlite import PerCallWifiSet, WatchdogDb


class Jittered(sqlite3.Connection):
    def execute(self, *args):
        time.sleep(random.uniform(0, 0.001))
        return super().execute(*args)

    def executescript(self, *args):
        time.sleep(random.uniform(0, 0.001))
        return super().executescript(*args)


_connect = sqlite3.connect
sqlite3.connect = lambda *args, **kwargs: _connect(*args, factory=Jittered, **kwargs)

role = sys.argv[1]
busy_timeout_ms = int(sys.argv[2])
for line in sys.stdin:
    path = Path(line.rstrip("\\n"))
    try:
        if role == "sampler":
            WatchdogDb.open(path, busy_timeout_ms=busy_timeout_ms).close()
        else:
            PerCallWifiSet(path, busy_timeout_ms=busy_timeout_ms).record_wifi_set((), read_at=100)
        print("ok", flush=True)
    except Exception as error:
        print(f"{role}: {type(error).__name__}: {error}", flush=True)
"""
#: Without the retry in ``_enter_wal`` eight runs of this test all failed, after 33 to 1000 trials
#: (about one failed trial in 110 overall): a thousand trials meet it.
_FIRST_OPEN_TRIALS = 1000
#: The race this test guards is SQLite answering busy sooner than the busy timeout, which fails
#: as fast with a long timeout as with serve's 5 s. A loaded host can block file creation for
#: seconds (measured: 2-5 s, up to 9 s), and a child holding the lock inside such a stall made the
#: other wait out serve's 5 s: an environment stall, not the race. A minute keeps it from reading
#: as one. A trial costs about 25 ms; one whose child waits the whole minute costs about a minute.
_FIRST_OPEN_BUSY_TIMEOUT_MS = 60_000
#: The test stops after this many failed trials: the assertion shows no more, and a store that
#: waits out the minute in every trial would otherwise hold the run for hours, not 3 minutes.
_FIRST_OPEN_FAILURES_SHOWN = 3


def _removed(path: Path) -> None:
    for name in (path.name, f"{path.name}-wal", f"{path.name}-shm"):
        path.with_name(name).unlink(missing_ok=True)


def test_two_processes_creating_one_new_file_at_once_both_open_it(tmp_path: Path) -> None:
    # Two real processes, each told the same new path at once through its stdin: the sampler's open
    # and the first pass's set write race on the creation (journal mode, vacuum mode, migration).
    children = [
        subprocess.Popen(  # noqa: S603 - fixed argv: this interpreter running the module's own child program
            [sys.executable, "-c", _FIRST_OPEN_CHILD, role, str(_FIRST_OPEN_BUSY_TIMEOUT_MS)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for role in ("sampler", "pass")
    ]
    failures: list[str] = []
    ran = 0
    try:
        for trial in range(_FIRST_OPEN_TRIALS):
            path = tmp_path / f"first-open-{trial}.sqlite"
            for child in children:
                assert child.stdin is not None
                child.stdin.write(f"{path}\n")
            for child in children:
                assert child.stdin is not None
                child.stdin.flush()
            for child in children:
                assert child.stdout is not None
                answer = child.stdout.readline().rstrip("\n")
                if answer != "ok":
                    failures.append(f"trial {trial}: {answer or 'the child ended'}")
            ran += 1
            _removed(path)
            if len(failures) >= _FIRST_OPEN_FAILURES_SHOWN:
                break
    finally:
        for child in children:
            assert child.stdin is not None
            child.stdin.close()
            child.wait(timeout=30)
    print(f"first open by two processes: {ran} trials, {len(failures)} failures")
    assert (ran, len(failures), failures[:3]) == (_FIRST_OPEN_TRIALS, 0, [])


# ------------------------------------------------------------------------------------------- faults


def _error_with(code: int) -> sqlite3.Error:
    error = sqlite3.OperationalError("synthetic")
    error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize(
    ("code", "fault"),
    [
        (5, StoreFault.BUSY),
        (6, StoreFault.BUSY),
        (5 | (2 << 8), StoreFault.BUSY),
        (13, StoreFault.FULL),
        (11, StoreFault.DAMAGED),
        (11 | (1 << 8), StoreFault.DAMAGED),
        (26, StoreFault.DAMAGED),
        (8, StoreFault.OTHER),
        (1, StoreFault.OTHER),
    ],
)
def test_fault_of_reads_the_primary_result_code(code: int, fault: StoreFault) -> None:
    assert fault_of(_error_with(code)) is fault


def test_fault_of_an_error_without_a_code_is_other() -> None:
    assert fault_of(sqlite3.OperationalError("no code")) is StoreFault.OTHER


def test_a_file_that_is_no_database_reads_as_damaged(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    path.write_bytes(b"this is not an SQLite database " * 200)

    with pytest.raises(_REFUSALS) as refused:
        _open(path)

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.DAMAGED
    assert isinstance(refused.value.__cause__, sqlite3.DatabaseError)
    assert "damaged" in str(refused.value)
    assert "file is not a database" in str(refused.value)


def test_the_error_names_its_fault_and_the_databases_own_message() -> None:
    refused = WifiStoreError("database is locked", fault=StoreFault.BUSY)

    assert (refused.fault, refused.detail) == (StoreFault.BUSY, "database is locked")
    assert "busy" in str(refused)
    assert "database is locked" in str(refused)


def _drop(path: Path, table: str) -> None:
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"DROP TABLE {table}")
    connection.close()


def _write_lock_is_free(path: Path) -> bool:
    """Whether another connection takes the write lock at once (no transaction was left open)."""
    probe = sqlite3.connect(path, timeout=0, autocommit=True)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
    except sqlite3.OperationalError:
        return False
    finally:
        probe.close()
    return True


def _call_write_round(db: WatchdogDb) -> object:
    return db.write_round([_sample()])


def _call_prune(db: WatchdogDb) -> object:
    return db.prune(SPEAKER_1, before=MINUTE)


def _call_device_ids(db: WatchdogDb) -> object:
    return db.device_ids()


def _call_wifi_speakers(db: WatchdogDb) -> object:
    return db.wifi_speakers()


def _call_record_wifi_set(db: WatchdogDb) -> object:
    db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
    return None


@pytest.mark.parametrize(
    ("table", "call"),
    [
        ("sample", _call_write_round),
        ("sample", _call_prune),
        ("sample", _call_device_ids),
        ("wifi_speaker", _call_wifi_speakers),
        ("wifi_speaker", _call_record_wifi_set),
    ],
    ids=["write_round", "prune", "device_ids", "wifi_speakers", "record_wifi_set"],
)
def test_every_method_serve_calls_raises_the_domain_error_with_sqlites_as_its_cause(
    tmp_path: Path, table: str, call: Callable[[WatchdogDb], object]
) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        _drop(path, table)

        with pytest.raises(_REFUSALS) as refused:
            call(db)

        assert isinstance(refused.value, WifiStoreError), refused.value
        assert _write_lock_is_free(path)

    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert refused.value.fault is fault_of(refused.value.__cause__)
    assert f"no such table: {table}" in str(refused.value)


def test_vacuum_raises_busy_when_another_writer_holds_the_lock(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path, busy_timeout_ms=200) as db:
        holder = _hold_write_lock(path)
        started = time.monotonic()
        try:
            with pytest.raises(_REFUSALS) as refused:
                db.vacuum()
            elapsed = time.monotonic() - started
        finally:
            holder.close()

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert 0.15 <= elapsed <= 2.0


# ---------------------------------------------------------------------------------------- retention


def test_prune_deletes_only_that_devices_rows_older_than_before(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.write_round([_sample(ts=MINUTE), _sample(SPEAKER_2, ts=MINUTE)])
        db.write_round([_sample(ts=MINUTE + 60), _sample(SPEAKER_2, ts=MINUTE + 60)])

        deleted = db.prune(SPEAKER_1, before=MINUTE + 60)
        ids = db.device_ids()

    assert deleted == 1
    assert ids == (SPEAKER_1, SPEAKER_2)
    assert _rows(path, "SELECT device_id, ts FROM sample ORDER BY device_id, ts") == [
        (SPEAKER_1, MINUTE + 60),
        (SPEAKER_2, MINUTE),
        (SPEAKER_2, MINUTE + 60),
    ]


def test_device_ids_lists_exactly_what_a_distinct_scan_lists_in_its_order(tmp_path: Path) -> None:
    # The store walks the primary key from one id to the next instead of reading every row; the
    # answer must stay the plain DISTINCT one: ids that differ only in case, ids sharing a prefix,
    # one with many rows, one with a single row, and one pruned away entirely.
    path = _db_path(tmp_path)
    rows_per_id = {"F0F000000001": 40, "f0f000000001": 1, "F0F0000000011": 3, "A": 7, "Z9": 1, "GONE": 2}
    with _open(path) as db:
        assert db.device_ids() == ()
        for device_id, count in rows_per_id.items():
            db.write_round([_sample(device_id, ts=MINUTE + 60 * minute) for minute in range(count)])
        db.prune("GONE", before=MINUTE + 3600)
        ids = db.device_ids()
    distinct = tuple(row[0] for row in _rows(path, "SELECT DISTINCT device_id FROM sample ORDER BY device_id"))
    assert ids == distinct
    assert ids == ("A", "F0F000000001", "F0F0000000011", "Z9", "f0f000000001")


def test_vacuum_returns_every_free_page_after_a_large_delete(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    long_error = "e" * 200
    with _open(path) as db:
        for minute in range(40):
            db.write_round([_sample(ts=MINUTE + 60 * minute + second, error=long_error) for second in range(50)])
        db.prune(SPEAKER_1, before=MINUTE + 60 * 40)
        freed = _rows(path, "PRAGMA freelist_count")[0][0]

        db.vacuum()

        left = _rows(path, "PRAGMA freelist_count")[0][0]
    assert isinstance(freed, int)
    assert freed > 10
    assert left == 0


# ------------------------------------------------------------------------------------ report reads


def test_readings_gives_one_speakers_span_in_time_order_with_its_end_left_out(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        for ts in (MINUTE + 180, MINUTE, MINUTE + 60, MINUTE + 120):
            db.write_round([_sample(SPEAKER_1, ts), _sample(SPEAKER_2, ts)])
    reader: SampleReader = _open(path, read_only=True)
    with reader:
        read = list(reader.readings(SPEAKER_1, since=MINUTE + 60, until=MINUTE + 180))
    assert [reading.ts for reading in read] == [MINUTE + 60, MINUTE + 120]
    assert read[0] == Reading(
        ts=MINUTE + 60,
        name="Speaker 1",
        ip="192.0.2.5",
        reachable=True,
        outcome=SshOutcome.OK,
        connected=True,
        link=Link("f0:f0:00:00:00:1f", 5300),
        signal_dbm=-61,
        tx_failed=1,
        error=None,
    )


def test_readings_of_a_lost_minute_has_no_link_and_keeps_its_error(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    lost = _sample(
        reachable=False, ssh_outcome=SshOutcome.LOST, connected=None, bssid=None, freq_mhz=None, signal_dbm=None,
        tx_failed=None, error="timed out",
    )  # fmt: skip
    with _open(path) as db:
        db.write_round([lost])
        [read] = db.readings(SPEAKER_1, since=0, until=NOW * 2)
    assert (read.reachable, read.outcome, read.connected) == (False, SshOutcome.LOST, None)
    assert (read.link, read.signal_dbm) == (None, None)
    assert (read.tx_failed, read.error) == (None, "timed out")


def test_a_refusal_in_the_middle_of_readings_is_the_stores_error(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        for start in range(0, 6000, 500):
            db.write_round([_sample(ts=MINUTE + 60 * (start + i), error="x" * 190) for i in range(500)])
        db.vacuum()
    # Past the first pages: the read starts well and meets the damage on a later row.
    size = path.stat().st_size
    with path.open("r+b") as file:
        file.seek(size // 2)
        file.write(b"\xff" * (size // 4))
    with _open(path, read_only=True) as db:
        rows = db.readings(SPEAKER_1, since=0, until=NOW * 2)
        next(rows)
        with pytest.raises(_REFUSALS) as refused:
            for _ in rows:
                pass
    assert isinstance(refused.value, WifiStoreError)
    assert refused.value.fault is StoreFault.DAMAGED


#: Per column the report reads, a write SQLite takes although the column cannot mean it.
_DAMAGE = {
    "ts": "UPDATE sample SET ts = ts + 0.5 WHERE ts = ?",
    "name": "UPDATE sample SET name = x'4142' WHERE ts = ?",
    "ip": "UPDATE sample SET ip = x'4142' WHERE ts = ?",
    "reachable": "UPDATE sample SET reachable = 'yes' WHERE ts = ?",
    "ssh_outcome": "UPDATE sample SET ssh_outcome = 'gone' WHERE ts = ?",
    "connected": "UPDATE sample SET connected = 'yes' WHERE ts = ?",
    "bssid": "UPDATE sample SET bssid = x'4142' WHERE ts = ?",
    "freq_mhz": "UPDATE sample SET freq_mhz = '5300 MHz' WHERE ts = ?",
    "signal_dbm": "UPDATE sample SET signal_dbm = 'weak' WHERE ts = ?",
    "tx_failed": "UPDATE sample SET tx_failed = 'many' WHERE ts = ?",
    "error": "UPDATE sample SET error = x'4142' WHERE ts = ?",
}


@pytest.mark.parametrize("column", _DAMAGE)
def test_a_damaged_value_in_any_column_the_report_reads_is_the_stores_error(tmp_path: Path, column: str) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.write_round([_sample(ts=MINUTE - 60), _sample()])
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA ignore_check_constraints=1")
    connection.execute(_DAMAGE[column], (MINUTE,))
    connection.close()
    with _open(path, read_only=True) as db:
        rows = db.readings(SPEAKER_1, since=0, until=NOW * 2)
        next(rows)
        with pytest.raises(WifiStoreError) as refused:
            next(rows)
    assert refused.value.fault is StoreFault.DAMAGED
    assert refused.value.detail == f"a stored sample holds no valid {column}"


#: Per text column the report reads, a write of an "A", a byte that starts no character, an escape
#: sequence and a line end.
_NOT_UTF_8 = {
    "name": "UPDATE sample SET name = CAST(x'41ff1b5b324a0a' AS TEXT)",
    "ip": "UPDATE sample SET ip = CAST(x'41ff1b5b324a0a' AS TEXT)",
    "ssh_outcome": "UPDATE sample SET ssh_outcome = CAST(x'41ff1b5b324a0a' AS TEXT)",
    "bssid": "UPDATE sample SET bssid = CAST(x'41ff1b5b324a0a' AS TEXT)",
    "error": "UPDATE sample SET error = CAST(x'41ff1b5b324a0a' AS TEXT)",
}


@pytest.mark.parametrize("column", _NOT_UTF_8)
def test_a_stored_text_that_is_not_utf_8_is_damage_told_without_the_text(tmp_path: Path, column: str) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.write_round([_sample()])
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA ignore_check_constraints=1")
    connection.execute(_NOT_UTF_8[column])
    connection.close()
    with _open(path, read_only=True) as db, pytest.raises(_REFUSALS) as refused:
        list(db.readings(SPEAKER_1, since=0, until=NOW * 2))
    assert isinstance(refused.value, WifiStoreError)
    assert refused.value.fault is StoreFault.DAMAGED
    assert refused.value.detail == f"a stored text is not UTF-8: column {column}"


@pytest.mark.parametrize("stored", ["zz\x1b[2J\n", "f0:f0:00:00:00:1f\n", "f0:f0:00:00:00", "f0:f0:00:00:00:1f:20"])
def test_a_stored_radio_address_that_is_none_names_no_radio(tmp_path: Path, stored: str) -> None:
    with _open(_db_path(tmp_path)) as db:
        db.write_round([_sample(bssid=stored)])
        [read] = db.readings(SPEAKER_1, since=0, until=NOW * 2)
    assert read.link is None


def test_every_refusal_the_store_can_raise_is_one_its_readers_expect() -> None:
    known = {
        value
        for value in vars(sqlite_store).values()
        if isinstance(value, type) and issubclass(value, Exception) and value.__module__ == errors.__name__
    }
    assert known == set(WIFI_STORE_REFUSALS)


# ---------------------------------------------------------------------------------------- Wi-Fi set


def _entry(
    state: NetworkState, *, device_id: str = SPEAKER_1, ip: str = "192.0.2.5", name: str = "Speaker 1"
) -> WifiSetEntry:
    interface = Interface("wlan0") if state is NetworkState.WIFI else None
    return WifiSetEntry(device_id=device_id, name=name, address=SpeakerAddress(ip), state=state, interface=interface)


def _set_rows(path: Path) -> list[tuple[object, ...]]:
    return _rows(path, "SELECT device_id, name, ip, interface, wifi, read_at FROM wifi_speaker ORDER BY device_id")


def test_record_wifi_set_writes_wifi_and_wired_and_leaves_unclear_and_unknown_unanswered_out(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set(
            [
                _entry(NetworkState.WIFI),
                _entry(NetworkState.WIRED, device_id=SPEAKER_2, ip="192.0.2.6", name="Speaker 2"),
                _entry(NetworkState.UNCLEAR, device_id="F0F000000003"),
                _entry(NetworkState.UNANSWERED, device_id="F0F000000004"),
            ],
            read_at=NOW,
        )

    assert _set_rows(path) == [
        (SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW),
        (SPEAKER_2, "Speaker 2", "192.0.2.6", None, 0, NOW),
    ]


def test_record_wifi_set_moves_a_speaker_between_wifi_and_wired(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
        db.record_wifi_set([_entry(NetworkState.WIRED, ip="192.0.2.9")], read_at=NOW + 60)
        wired = _set_rows(path)
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW + 120)

    assert wired == [(SPEAKER_1, "Speaker 1", "192.0.2.9", None, 0, NOW + 60)]
    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW + 120)]


def test_an_unanswered_speaker_keeps_its_status_and_read_at_and_takes_the_new_address(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)

        db.record_wifi_set([_entry(NetworkState.UNANSWERED, ip="192.0.2.7", name="Speaker 1b")], read_at=NOW + 60)

    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1b", "192.0.2.7", "wlan0", 1, NOW)]


def test_an_unclear_speaker_keeps_its_row_as_it_was(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)

        db.record_wifi_set([_entry(NetworkState.UNCLEAR, ip="192.0.2.7")], read_at=NOW + 60)

    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW)]


def test_every_entry_stamps_seen_at_while_read_at_stays_the_last_answer(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    wired = {"device_id": SPEAKER_2, "ip": "192.0.2.6", "name": "Speaker 2"}
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI), _entry(NetworkState.WIRED, **wired)], read_at=NOW)
        db.record_wifi_set([_entry(NetworkState.UNANSWERED), _entry(NetworkState.UNCLEAR, **wired)], read_at=NOW + 60)
        unanswered = _rows(path, "SELECT device_id, read_at, seen_at FROM wifi_speaker ORDER BY device_id")
        db.record_wifi_set([_entry(NetworkState.WIRED, **wired)], read_at=NOW + 120)

    assert unanswered == [(SPEAKER_1, NOW, NOW + 60), (SPEAKER_2, NOW, NOW + 60)]
    assert _rows(path, "SELECT device_id, read_at, seen_at FROM wifi_speaker ORDER BY device_id") == [
        (SPEAKER_1, NOW, NOW + 60),
        (SPEAKER_2, NOW + 120, NOW + 120),
    ]


def test_wifi_speakers_returns_the_wifi_rows_parsed_and_skips_a_tampered_one(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set(
            [
                _entry(NetworkState.WIFI),
                _entry(NetworkState.WIRED, device_id=SPEAKER_2, ip="192.0.2.6"),
                _entry(NetworkState.WIFI, device_id="F0F000000003", ip="192.0.2.8", name="Speaker 3"),
                _entry(NetworkState.WIFI, device_id="F0F000000004", ip="192.0.2.10", name="Speaker 4"),
                _entry(NetworkState.WIFI, device_id="F0F000000005", ip="192.0.2.11", name="Speaker 5"),
            ],
            read_at=NOW,
        )
        tamper = sqlite3.connect(path, autocommit=True)
        tamper.execute("UPDATE wifi_speaker SET interface = 'wlan0;reboot' WHERE device_id = 'F0F000000003'")
        tamper.execute("UPDATE wifi_speaker SET ip = '-oProxyCommand=x' WHERE device_id = 'F0F000000004'")
        tamper.execute("UPDATE wifi_speaker SET interface = NULL WHERE device_id = 'F0F000000005'")
        tamper.close()

        found = db.wifi_speakers()

    assert found.speakers == (
        WifiSpeaker(
            device_id=SPEAKER_1, name="Speaker 1", address=SpeakerAddress("192.0.2.5"), interface=Interface("wlan0")
        ),
    )
    assert found.skipped == 3


def test_the_store_conforms_to_the_sampler_ports(tmp_path: Path) -> None:
    with _open(_db_path(tmp_path)) as db:
        sink: SampleSink = db
        wifi_set: WifiSetStore = db

        store: SamplerStore = db

        assert sink.device_ids() == ()
        assert wifi_set.wifi_speakers().speakers == ()
        assert store.device_ids() == ()


# ------------------------------------------------------------------------------- the pass's set store


def _in_thread(call: Callable[[], object]) -> object:
    # The pass's thread is another than the sampler's: a store holding one connection fails there.
    found: list[object] = []
    worker = threading.Thread(target=lambda: found.append(call()))
    worker.start()
    worker.join(10.0)
    return found[0]


def test_the_pass_set_store_opens_for_each_call_so_any_thread_may_call_it(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    store: WifiSetStore = PerCallWifiSet(path)
    _in_thread(lambda: store.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW))
    found = store.wifi_speakers()
    assert [speaker.device_id for speaker in found.speakers] == [SPEAKER_1]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # Closed after each call: nothing of this process holds the file, so a writer gets the lock at once.
    with _open(path, busy_timeout_ms=0) as other:
        other.record_wifi_set([_entry(NetworkState.WIRED)], read_at=NOW + 60)


def test_the_pass_set_store_leaves_a_newer_file_alone_and_raises_nothing(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _make_version_2(path)
    before = _sha256(path)
    store = PerCallWifiSet(path)
    store.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
    assert store.wifi_speakers().speakers == ()
    assert _sha256(path) == before
    assert _set_rows(path) == []


def test_the_pass_set_store_raises_the_store_error_of_a_damaged_file(tmp_path: Path) -> None:
    # Busy, full and damaged stay WifiStoreError, so the pass warns (record_wifi_set) and goes on.
    path = _db_path(tmp_path)
    path.write_bytes(b"not a database" * 512)
    with pytest.raises(_REFUSALS) as refused:
        PerCallWifiSet(path).record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
    assert isinstance(refused.value, WifiStoreError)
    assert refused.value.fault is StoreFault.DAMAGED


# --- the schema's outcome list and SshOutcome: one set --------------------------------------------


def test_the_schemas_outcome_check_lists_exactly_the_ssh_outcomes() -> None:
    # A member added to SshOutcome without a migration would fail every round's write at the CHECK.
    listed = re.search(r"CHECK \(ssh_outcome IN \(([^)]*)\)\)", SCHEMA_V1)
    assert listed is not None
    assert set(re.findall(r"'([^']*)'", listed.group(1))) == {outcome.value for outcome in SshOutcome}


def test_a_sample_of_every_outcome_is_stored(tmp_path: Path) -> None:
    samples = [
        _sample(device_id=f"F0F00000000{number}", ssh_outcome=outcome)
        for number, outcome in enumerate(SshOutcome, start=1)
    ]
    path = _db_path(tmp_path)
    with _open(path) as db:
        assert db.write_round(samples) == RoundWritten(inserted=len(SshOutcome), ignored=0)
    stored = {row[0] for row in _rows(path, "SELECT ssh_outcome FROM sample")}
    assert stored == {outcome.value for outcome in SshOutcome}
