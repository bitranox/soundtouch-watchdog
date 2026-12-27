"""The watchdog's SQLite database: the Wi-Fi samples and the set of Wi-Fi speakers.

``serve`` keeps one file, ``watchdog.sqlite``, in its state directory. :meth:`WatchdogDb.open`
creates it (mode 0600, made before SQLite opens it, so its ``-wal`` and ``-shm`` files, which SQLite
gives the main file's mode, are 0600 too), sets the pragmas and runs every migration the file has
not had yet. A file a newer release wrote is refused and left untouched
(:class:`~soundtouch_watchdog.domain.errors.DatabaseNewerError`); a library older than
:data:`SQLITE_FLOOR` is refused before any file is touched.

Connections: each thread opens its own (``sqlite3`` refuses a connection used from another thread).
The sampler holds one on its own thread for its run; a pass records the Wi-Fi set through
:class:`PerCallWifiSet`, which opens one for each call and closes it after.
Every connection runs with ``autocommit=True``, so no transaction stays open between two queries: a
reader left inside one would keep its snapshot, never see a new sample, and stop the WAL checkpoint.
Every write that spans statements runs in ``BEGIN IMMEDIATE``, which takes the write lock first and
waits ``busy_timeout`` for it; a deferred transaction that has read takes a snapshot, and its first
write then fails busy at once when another writer holds the lock.

Errors: every refusal SQLite reports, in :meth:`WatchdogDb.open` and in every method, is raised as
:class:`~soundtouch_watchdog.domain.errors.WifiStoreError` naming its
:class:`~soundtouch_watchdog.domain.errors.StoreFault` (:func:`fault_of`), with SQLite's error as its
``__cause__``; a caller never needs ``sqlite3``. A misuse of the connection (used after
:meth:`WatchdogDb.close`, or from another thread) is a bug, not a fault of the store, and stays
``sqlite3.ProgrammingError``.

Damage: :func:`set_aside_if_damaged` runs SQLite's ``quick_check`` over the file at ``serve``'s
start and moves a damaged file aside, with its ``-wal`` and ``-shm``, so :meth:`WatchdogDb.open`
creates a new one. A file that is only busy is no damage: it is left for the open to report.

Memory: :meth:`WatchdogDb.write_round` holds the one round it is given and the readings of it that
did not fit (at most one per whole-number column of each sample), :meth:`WatchdogDb.record_wifi_set`
the one set; :meth:`WatchdogDb.wifi_speakers` and :meth:`WatchdogDb.device_ids` hold one entry per
speaker, bounded by the speakers sampled within the retention window.
:meth:`WatchdogDb.readings` holds one row at a time, whatever the span asked for. Retention and vacuum run
inside SQLite and load nothing. SQLite's page cache is capped at 2 MB per connection
(``cache_size=-2000``), and ``serve`` holds two at most: the sampler's, and a pass's while it writes
the set. Nothing grows with the number of stored samples. On disk, the ``-wal`` may grow while a
reader holds back the checkpoint; a writer cuts it back to :data:`WAL_SIZE_LIMIT` when it restarts
it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from types import MappingProxyType, UnionType
from typing import TYPE_CHECKING, Any, Final, Self, get_type_hints

from ...domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from ...domain.shell import SpeakerAddress
from ...domain.text import exception_text, strip_control_characters
from ...domain.wifi import (
    SET_RETIRE_AFTER_PASSES,
    SET_RETIRE_AFTER_S,
    Interface,
    NetworkState,
    RoundWritten,
    Sample,
    SshOutcome,
    StoredWifiSet,
    UnstoredReading,
    WifiSpeaker,
)
from ...domain.wifi_report import Reading, radio_link

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Mapping, Sequence
    from pathlib import Path
    from types import TracebackType

    from ...domain.wifi import WifiSetEntry

__all__ = [
    "BUSY_TIMEOUT_MS",
    "DB_FILE_NAME",
    "MIGRATIONS",
    "SCHEMA_V1",
    "SQLITE_FLOOR",
    "WAL_SIZE_LIMIT",
    "PerCallWifiSet",
    "WatchdogDb",
    "fault_of",
    "require_sqlite",
    "set_aside_if_damaged",
]

#: The database's file name in ``serve``'s state directory.
DB_FILE_NAME = "watchdog.sqlite"

#: The oldest SQLite the store is built for (design section 7.1).
SQLITE_FLOOR: tuple[int, int, int] = (3, 30, 0)

#: Schema version 1 (design section 7.2).
SCHEMA_V1 = """
CREATE TABLE schema_version (
    version    INTEGER NOT NULL,
    applied_at INTEGER NOT NULL           -- epoch seconds
);
CREATE TABLE sample (
    device_id TEXT NOT NULL, ts INTEGER NOT NULL,
    name TEXT NOT NULL, ip TEXT NOT NULL,
    reachable INTEGER NOT NULL,
    ssh_outcome TEXT NOT NULL CHECK (ssh_outcome IN ('ok', 'lost', 'hostkey', 'refused', 'unusable')),
    connected INTEGER, bssid TEXT, ssid TEXT, freq_mhz INTEGER,
    signal_dbm INTEGER, signal_avg_dbm INTEGER,
    tx_bitrate_mbit REAL, rx_bitrate_mbit REAL,
    tx_retries INTEGER, tx_failed INTEGER, tx_packets INTEGER, rx_packets INTEGER,
    inactive_ms INTEGER, error TEXT, took_ms INTEGER,
    PRIMARY KEY (device_id, ts)
) WITHOUT ROWID;
CREATE TABLE wifi_speaker (
    device_id TEXT PRIMARY KEY, name TEXT NOT NULL, ip TEXT NOT NULL,
    interface TEXT, wifi INTEGER NOT NULL, read_at INTEGER NOT NULL,
    seen_at INTEGER NOT NULL,             -- the last pass that saw the speaker, epoch seconds
    unseen_passes INTEGER NOT NULL DEFAULT 0  -- the passes in a row since then that did not see it
);
CREATE TABLE import_done (
    source TEXT PRIMARY KEY, imported_at INTEGER NOT NULL,
    rows INTEGER NOT NULL, skipped INTEGER NOT NULL
);
"""

#: Every schema version and the SQL that makes it, oldest first; each runs in its own transaction.
MIGRATIONS: tuple[tuple[int, str], ...] = ((1, SCHEMA_V1),)

_NEWEST = MIGRATIONS[-1][0]
#: The distinct device ids of ``sample`` in key order, one index search per id (``device_ids``).
_DEVICE_IDS = """
WITH RECURSIVE ids(id) AS (
    SELECT min(device_id) FROM sample
    UNION ALL
    SELECT (SELECT min(device_id) FROM sample WHERE device_id > ids.id) FROM ids WHERE ids.id IS NOT NULL
)
SELECT id FROM ids WHERE id IS NOT NULL
"""
_PRIVATE_FILE = 0o600
_INCREMENTAL = 2
#: The size a writer cuts the ``-wal`` back to when it restarts it after a checkpoint: one default
#: autocheckpoint, 1000 pages of 4 KiB.
WAL_SIZE_LIMIT = 4 * 1024 * 1024
#: How long a connection waits for a lock another connection holds, in milliseconds (design 7.1).
BUSY_TIMEOUT_MS = 5000
#: Every connection's page cache: 2000 KiB at most. ``serve`` holds two, and each question about the
#: Wi-Fi on the status socket opens one more while it is answered, up to ``max_connections``: about
#: 20 MiB by default.
_CACHE_SIZE = "PRAGMA cache_size=-2000"
_WAL = "PRAGMA journal_mode=WAL"
#: How long a first open waits before it asks for WAL again after SQLite answered it busy (D-32).
_WAL_RETRY_S = 0.01
_WRITER_PRAGMAS = (
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    _CACHE_SIZE,
    # serve keeps the sampler's connection open for weeks, and without a limit the -wal stays at
    # its high-water mark (a long reader holding back the checkpoint, the first prune after a gap)
    # for as long as that connection lives. Set per connection, never stored in the file.
    f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}",
)

# The columns in schema order, which is the order of Sample's fields (a test pins the two together).
_SAMPLE_FIELDS = tuple(field.name for field in dataclasses.fields(Sample))
#: SQLite's INTEGER, a signed 64-bit integer: Python's int has no bound, and sqlite3 refuses a
#: larger one with an ``OverflowError`` that would roll back the whole round.
_SQLITE_INTEGER = range(-(2**63), 2**63)
#: The sample's whole-number readings, the numbers a speaker prints: a row may hold any of them absent.
_INTEGER_READINGS = frozenset(name for name, hint in get_type_hints(Sample).items() if hint == int | None)
#: One speaker's samples of a span in time order: a range of the primary key, so nothing is sorted.
_READINGS = (
    "SELECT ts, name, ip, reachable, ssh_outcome, connected, bssid, freq_mhz, signal_dbm, tx_failed, error "
    "FROM sample WHERE device_id = ? AND ts >= ? AND ts < ? ORDER BY ts"
)
#: What each column of :data:`_READINGS` holds, in its order. SQLite keeps a text in a number column,
#: so a damaged row is found only by looking.
_READING_COLUMNS: Final[Mapping[str, type | UnionType]] = MappingProxyType(
    {
        "ts": int,
        "name": str,
        "ip": str,
        "reachable": int,
        "ssh_outcome": str,
        "connected": int | None,
        "bssid": str | None,
        "freq_mhz": int | None,
        "signal_dbm": int | None,
        "tx_failed": int | None,
        "error": str | None,
    }
)
_INSERT_SAMPLE = "INSERT OR IGNORE INTO sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
# seen_at is set on insert only because the column is NOT NULL; _MARK_SEEN stamps every entry's row.
_UPSERT_SPEAKER = (
    "INSERT INTO wifi_speaker (device_id, name, ip, interface, wifi, read_at, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (device_id) DO UPDATE SET name = excluded.name, ip = excluded.ip, "
    "interface = excluded.interface, wifi = excluded.wifi, read_at = excluded.read_at"
)
_REFRESH_ADDRESS = "UPDATE wifi_speaker SET name = ?, ip = ? WHERE device_id = ?"
_COUNT_MISSED = "UPDATE wifi_speaker SET unseen_passes = unseen_passes + 1"
_MARK_SEEN = "UPDATE wifi_speaker SET seen_at = ?, unseen_passes = 0 WHERE device_id = ?"
# A row an answer of this set wrote carries this set's read_at; every other row at that address is stale.
_RETIRE_AT_ADDRESS = "DELETE FROM wifi_speaker WHERE ip = ? AND read_at <> ?"
_RETIRE_UNSEEN = "DELETE FROM wifi_speaker WHERE seen_at < ? AND unseen_passes >= ?"
_SELECT_WIFI = "SELECT device_id, name, ip, interface FROM wifi_speaker WHERE wifi = 1 ORDER BY device_id"
#: The ids alone: a speaker whose row does not parse has not left the set.
_SELECT_WIFI_IDS = "SELECT device_id FROM wifi_speaker WHERE wifi = 1"


#: SQLite's primary result codes the store names a fault for; every other code is ``OTHER``.
_FAULTS: Final[Mapping[int, StoreFault]] = MappingProxyType(
    {
        sqlite3.SQLITE_BUSY: StoreFault.BUSY,
        sqlite3.SQLITE_LOCKED: StoreFault.BUSY,
        sqlite3.SQLITE_FULL: StoreFault.FULL,
        sqlite3.SQLITE_CORRUPT: StoreFault.DAMAGED,
        sqlite3.SQLITE_NOTADB: StoreFault.DAMAGED,
    }
)


def fault_of(error: sqlite3.Error) -> StoreFault:
    """Name the kind of fault an ``sqlite3`` error reports.

    Args:
        error: The error ``sqlite3`` raised.

    Returns:
        The fault of its primary result code (the low byte of an extended code); ``OTHER`` for an
        error that carries no code.

    Examples:
        >>> fault_of(sqlite3.OperationalError("no code"))
        <StoreFault.OTHER: 'other'>
    """
    code = getattr(error, "sqlite_errorcode", None)
    if not isinstance(code, int):
        return StoreFault.OTHER
    return _FAULTS.get(code & 0xFF, StoreFault.OTHER)


#: How ``sqlite3`` starts its refusal of a text it cannot decode. The text itself follows, and the
#: error carries no result code.
_UNDECODED = re.compile(r"Could not decode to UTF-8 column '(\w+)'")


@contextmanager
def _translated() -> Generator[None]:
    """Raise every ``sqlite3`` refusal in the block as :class:`WifiStoreError` naming its fault.

    Raises:
        WifiStoreError: SQLite refused; its ``__cause__`` is SQLite's error. A stored text that is
            not UTF-8 is damage, told by its column alone and without that error, which quotes the text.
        sqlite3.ProgrammingError: The connection was misused (closed, another thread): a bug that
            no warning counter should absorb, so it is not translated.
    """
    try:
        yield
    except sqlite3.ProgrammingError:
        raise
    except sqlite3.Error as error:
        said = exception_text(error)
        if undecoded := _UNDECODED.match(said):
            detail = f"a stored text is not UTF-8: column {undecoded[1]}"
            raise WifiStoreError(detail, fault=StoreFault.DAMAGED) from None
        raise WifiStoreError(strip_control_characters(said), fault=fault_of(error)) from error


def set_aside_if_damaged(path: Path, *, now: int, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> Path | None:
    """Move the database aside, with its ``-wal`` and ``-shm``, when SQLite's ``quick_check`` finds it damaged.

    The check opens the file that is there and never creates one. Damage is a first ``quick_check``
    row other than ``ok``, or an open or check that SQLite refuses as no database or a corrupt one
    (:attr:`~soundtouch_watchdog.domain.errors.StoreFault.DAMAGED`). A lock held past
    ``busy_timeout_ms``, a missing file and every other refusal are no damage: the file stays, and
    the open after the check reports what is wrong. The connection is closed before anything moves,
    and its close writes nothing into the file: a ``-wal`` stays as it was, beside a sound file too
    (the next open reads it).

    The damaged file goes to ``<name>.corrupt-<now>`` as the state file's copy is named (``-1``,
    ``-2`` ... after it when that name is taken), and its ``-wal`` and ``-shm`` to the same name with
    their own suffix after it, since SQLite pairs a database with its ``-wal`` by name alone.

    Memory: one ``quick_check`` row, whatever the file's size.

    Args:
        path: The database file.
        now: Epoch seconds the moved file's name carries.
        busy_timeout_ms: How long the check waits for a lock another connection holds.

    Returns:
        Where the damaged file now lies; ``None`` when nothing was moved.

    Raises:
        OSError: A rename was refused; whatever moved before it stays moved.
    """
    if not _damaged(path, timeout_s=busy_timeout_ms / 1000):
        return None
    return _moved_aside(path, found_at=now)


def _damaged(path: Path, *, timeout_s: float) -> bool:
    """SQLite's ``quick_check`` finds ``path`` damaged; ``False`` for a file it could not judge."""
    # as_uri() percent-encodes the path; mode=rw opens only the file that is there.
    uri = f"{path.resolve().as_uri()}?mode=rw"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=timeout_s, autocommit=True)) as connection:
            # The last connection's close would checkpoint the -wal into the file and delete it, a
            # damaged one's too: the -wal must reach the moved-aside name as it was.
            # setconfig() switches the option on unless told otherwise.
            connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE)
            row = connection.execute("PRAGMA quick_check").fetchone()
    except sqlite3.Error as error:
        return fault_of(error) is StoreFault.DAMAGED
    return row is None or row[0] != "ok"


_COMPANIONS = ("-wal", "-shm")


def _moved_aside(path: Path, *, found_at: int) -> Path:
    """Move ``path`` and whichever of its ``-wal`` and ``-shm`` exist to one free ``.corrupt-`` name."""
    target = _free_name(path, found_at=found_at)
    # The -wal first: SQLite would replay a -wal left beside the new file into it, and an
    # interrupted move must leave the damaged file without its -wal, never a new file with it.
    for suffix in _COMPANIONS:
        with contextlib.suppress(FileNotFoundError):
            path.with_name(path.name + suffix).rename(target.with_name(target.name + suffix))
    path.rename(target)
    return target


def _free_name(path: Path, *, found_at: int) -> Path:
    """The first ``.corrupt-`` name under which neither the file nor its ``-wal`` or ``-shm`` exist."""
    # A rename overwrites what it lands on: a second damage within the second must not replace the first.
    stamp = f"{path.name}.corrupt-{found_at}"
    target = path.with_name(stamp)
    attempt = 0
    while _taken(target):
        attempt += 1
        target = path.with_name(f"{stamp}-{attempt}")
    return target


def _taken(target: Path) -> bool:
    names = (target.name, *(target.name + suffix for suffix in _COMPANIONS))
    return any(os.path.lexists(target.with_name(name)) for name in names)


def require_sqlite(version_info: tuple[int, int, int]) -> None:
    """Refuse an SQLite library older than :data:`SQLITE_FLOOR`.

    Args:
        version_info: The linked library's version, as ``sqlite3.sqlite_version_info`` gives it.

    Raises:
        SqliteTooOldError: The library is older than the floor.

    Examples:
        >>> require_sqlite((3, 30, 0))
        >>> require_sqlite((3, 29, 9))
        Traceback (most recent call last):
        ...
        soundtouch_watchdog.domain.errors.SqliteTooOldError: SQLite 3.29.9 is linked, but ...
    """
    if version_info < SQLITE_FLOOR:
        raise SqliteTooOldError(version_info, floor=SQLITE_FLOOR)


def _epoch_now() -> int:
    return int(time.time())


@contextmanager
def _immediate(connection: sqlite3.Connection) -> Generator[None]:
    """Run the block in one ``BEGIN IMMEDIATE`` transaction: commit after it, roll back if it raises."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        # A failed COMMIT (a full disk) can leave the transaction open; a busy one always does.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _stored_version(connection: sqlite3.Connection) -> int:
    """Read the file's schema version: 0 for a file no migration has run on."""
    present = connection.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()[0]
    if not present:
        return 0
    version = connection.execute("SELECT max(version) FROM schema_version").fetchone()[0]
    return int(version) if version is not None else 0


def _auto_vacuum(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA auto_vacuum").fetchone()[0])


def _make_incremental(connection: sqlite3.Connection) -> None:
    """Turn on incremental auto-vacuum on a file that has no table yet.

    The pragma applies only while the file has no page 1. A file left between its first
    ``journal_mode`` write and its first table already has one: there only ``VACUUM`` applies the
    setting, and on a file with no table it costs nothing. The pragma is set only when it differs,
    since setting it on such a file writes, and so waits for a lock another writer may hold.
    """
    if _auto_vacuum(connection) == _INCREMENTAL:
        return
    connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
    if _auto_vacuum(connection) != _INCREMENTAL:
        connection.execute("VACUUM")


def _migrate(connection: sqlite3.Connection, *, stored: int, now: Callable[[], int]) -> None:
    """Run every migration above ``stored``, each in its own transaction with its version row.

    The version is read again inside the transaction: two processes opening a new file at once
    both read 0 before either migrates, and the second must then find the work done.
    """
    for version, script in MIGRATIONS:
        if version <= stored:
            continue
        with _immediate(connection):
            if _stored_version(connection) >= version:
                continue
            # With autocommit=True, executescript issues no COMMIT of its own: the script stays
            # inside this transaction.
            connection.executescript(script)
            connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, ?)", (version, now()))


def _create_private(path: Path) -> None:
    """Create ``path`` empty and 0600 unless it exists, before SQLite opens it.

    SQLite would create it 0644 less the umask; made here first, the file is 0600, and SQLite gives
    the ``-wal`` and ``-shm`` files it makes later the main file's mode.
    """
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, _PRIVATE_FILE)
    except FileExistsError:
        return
    os.close(descriptor)


def _enter_wal(connection: sqlite3.Connection) -> None:
    """Switch the file to WAL, asking again while SQLite answers busy, up to the connection's busy timeout.

    Two connections creating one new file at once (``serve``'s first start: the sampler's open and
    the first pass's set write) both ask for WAL, and SQLite answers one of them busy at once,
    without waiting for its busy handler (measured without this retry, with the two connections'
    statements drifting apart by up to a millisecond: from one pair in 11 to one in 1000 per run of
    a thousand; none of 2000 pairs started in lockstep). Asked again,
    it finds the file in WAL. An open that waited out the busy timeout is not asked again.
    """
    timeout_ms = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            connection.execute(_WAL)
        except sqlite3.OperationalError as error:
            if fault_of(error) is not StoreFault.BUSY or time.monotonic() >= deadline:
                raise
        else:
            return
        time.sleep(_WAL_RETRY_S)


def _prepare_writer(connection: sqlite3.Connection, path: Path, *, now: Callable[[], int]) -> None:
    """Refuse a newer file before writing anything, then set the pragmas and migrate."""
    stored = _stored_version(connection)
    if stored > _NEWEST:
        raise DatabaseNewerError(path, stored=stored, known=_NEWEST)
    if stored == 0:
        _make_incremental(connection)
    _enter_wal(connection)
    for pragma in _WRITER_PRAGMAS:
        connection.execute(pragma)
    _migrate(connection, stored=stored, now=now)


def _prepare_reader(connection: sqlite3.Connection, path: Path) -> None:
    """Cap the page cache and refuse any schema version but the newest known."""
    connection.execute(_CACHE_SIZE)
    stored = _stored_version(connection)
    if stored == _NEWEST:
        return
    if stored < _NEWEST:
        raise DatabaseOlderError(path, stored=stored, known=_NEWEST)
    raise DatabaseNewerError(path, stored=stored, known=_NEWEST)


def _prepare(connection: sqlite3.Connection, path: Path, *, read_only: bool, now: Callable[[], int]) -> None:
    """Prepare a reader or a writer, as ``read_only`` says."""
    if read_only:
        _prepare_reader(connection, path)
    else:
        _prepare_writer(connection, path, now=now)


def _connect(path: Path, *, read_only: bool, timeout_s: float) -> sqlite3.Connection:
    """Open one connection; ``timeout_s`` is the busy timeout every lock wait is bounded by."""
    if not read_only:
        _create_private(path)
        return sqlite3.connect(path, timeout=timeout_s, autocommit=True)
    if not path.exists():
        raise DatabaseMissingError(path)
    # as_uri() percent-encodes the path, so a '?' or '#' in a directory name stays part of it.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", timeout=timeout_s, uri=True, autocommit=True)


def _unstorable(sample: Sample) -> tuple[str, ...]:
    """The whole-number readings of ``sample`` past SQLite's INTEGER, in column order."""
    readings = ((name, getattr(sample, name)) for name in _SAMPLE_FIELDS if name in _INTEGER_READINGS)
    return tuple(name for name, value in readings if value is not None and value not in _SQLITE_INTEGER)


def _row(sample: Sample, *, absent: Collection[str]) -> tuple[object, ...]:
    """The sample's row, the columns ``absent`` names stored as NULL."""
    return tuple(None if name in absent else getattr(sample, name) for name in _SAMPLE_FIELDS)


def _unstored_reading(sample: Sample, column: str) -> UnstoredReading:
    return UnstoredReading(device_id=sample.device_id, name=sample.name, ip=sample.ip, column=column)


def _parsed_speaker(row: tuple[object, ...]) -> WifiSpeaker | None:
    """Build a probed speaker from a set row, or None when its address or interface does not parse."""
    device_id, name, ip, interface = row
    if not (isinstance(device_id, str) and isinstance(name, str) and isinstance(ip, str)):
        return None
    if not isinstance(interface, str):
        return None
    try:
        return WifiSpeaker(device_id=device_id, name=name, address=SpeakerAddress(ip), interface=Interface(interface))
    except ValueError:
        return None


def _reading(row: tuple[Any, ...]) -> Reading:
    """One row of :data:`_READINGS`.

    Raises:
        WifiStoreError: A value is of another kind than its column's; it names the column alone,
            since the value is whatever the damage left.
    """
    for (column, kind), value in zip(_READING_COLUMNS.items(), row, strict=True):
        if not isinstance(value, kind):
            raise _damaged_sample(column)
    ts, name, ip, reachable, outcome, connected, bssid, freq_mhz, signal_dbm, tx_failed, error = row
    return Reading(
        ts=ts,
        name=name,
        ip=ip,
        reachable=bool(reachable),
        outcome=_outcome(outcome),
        connected=None if connected is None else bool(connected),
        link=radio_link(bssid, freq_mhz),
        signal_dbm=signal_dbm,
        tx_failed=tx_failed,
        error=error,
    )


def _outcome(stored: str) -> SshOutcome:
    try:
        return SshOutcome(stored)
    except ValueError:
        raise _damaged_sample("ssh_outcome") from None


def _damaged_sample(column: str) -> WifiStoreError:
    return WifiStoreError(f"a stored sample holds no valid {column}", fault=StoreFault.DAMAGED)


def _record_entry(connection: sqlite3.Connection, entry: WifiSetEntry, *, read_at: int) -> None:
    """Write one speaker's line of the set, as its state says."""
    address = entry.address.text
    match entry.state:
        case NetworkState.WIFI | NetworkState.WIRED:
            # The entry carries an interface exactly when it is Wi-Fi (WifiSetEntry refuses the rest).
            interface = None if entry.interface is None else entry.interface.name
            wifi = int(entry.state is NetworkState.WIFI)
            connection.execute(
                _UPSERT_SPEAKER, (entry.device_id, entry.name, address, interface, wifi, read_at, read_at)
            )
        case NetworkState.UNANSWERED:
            # Keeps the Wi-Fi status and its read time from the last good read; refreshes a row only.
            connection.execute(_REFRESH_ADDRESS, (entry.name, address, entry.device_id))
        case NetworkState.UNCLEAR:
            pass


def _retire(connection: sqlite3.Connection, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
    """Count the pass as missed by every row, mark every entry's speaker seen, then retire rows.

    A speaker that answered (``WIFI`` or ``WIRED``) takes its address from every row of another
    speaker there: the sampler would log in at that address and read another box. A row no pass saw
    for :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S` and that
    :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_PASSES` passes in a row missed goes:
    its speaker left the site.
    """
    connection.execute(_COUNT_MISSED)
    connection.executemany(_MARK_SEEN, ((read_at, entry.device_id) for entry in entries))
    answered = (entry for entry in entries if entry.state in {NetworkState.WIFI, NetworkState.WIRED})
    connection.executemany(_RETIRE_AT_ADDRESS, ((entry.address.text, read_at) for entry in answered))
    connection.execute(_RETIRE_UNSEEN, (read_at - SET_RETIRE_AFTER_S, SET_RETIRE_AFTER_PASSES))


class WatchdogDb:
    """One connection to the watchdog's database; a thread opens its own.

    Use it as a context manager, or call :meth:`close`.
    """

    __slots__ = ("_connection",)

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap an open connection; :meth:`open` is the way to get one."""
        self._connection = connection

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        read_only: bool = False,
        busy_timeout_ms: int = BUSY_TIMEOUT_MS,
        now: Callable[[], int] = _epoch_now,
    ) -> Self:
        """Open the database, creating and migrating it unless ``read_only``.

        Args:
            path: The database file.
            read_only: Open for reading only: nothing is created or migrated.
            busy_timeout_ms: How long a statement waits for a lock another connection holds.
            now: The clock a migration stamps its ``applied_at`` with, epoch seconds.

        Returns:
            The open database.

        Raises:
            SqliteTooOldError: The linked SQLite is older than :data:`SQLITE_FLOOR`.
            DatabaseNewerError: The file's schema is newer than this release knows; it is left untouched.
            DatabaseMissingError: ``read_only`` and the file does not exist.
            DatabaseOlderError: ``read_only`` and the file is not migrated to the newest version yet.
            WifiStoreError: SQLite refused (a lock held past the timeout: ``BUSY``; a damaged file or
                one that is no database: ``DAMAGED``), so the caller never needs ``sqlite3``.
        """
        require_sqlite(sqlite3.sqlite_version_info)
        with _translated():
            connection = _connect(path, read_only=read_only, timeout_s=busy_timeout_ms / 1000)
            try:
                _prepare(connection, path, read_only=read_only, now=now)
            except BaseException:
                connection.close()
                raise
        return cls(connection)

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()

    def __enter__(self) -> Self:
        """Return the open database."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Close the connection."""
        self.close()

    def write_round(self, samples: Sequence[Sample]) -> RoundWritten:
        """Store one round in one transaction; a minute already stored keeps its first row.

        A whole-number reading past SQLite's INTEGER (a speaker printing a counter no driver keeps)
        is stored absent, and named in the answer; the sample's other fields and the round's other
        samples are stored as given.

        Args:
            samples: The round's samples.

        Returns:
            How many were stored, how many collided with a stored speaker and minute, and the
            readings of the stored samples stored absent.

        Raises:
            WifiStoreError: The write was refused (busy past the timeout, a full disk, damage);
                nothing of the round is stored.
        """
        inserted = 0
        unstored: list[UnstoredReading] = []
        with _translated(), _immediate(self._connection):
            for sample in samples:
                absent = _unstorable(sample)
                stored = self._connection.execute(_INSERT_SAMPLE, _row(sample, absent=absent)).rowcount
                inserted += stored
                if stored:
                    unstored.extend(_unstored_reading(sample, column) for column in absent)
        return RoundWritten(inserted=inserted, ignored=len(samples) - inserted, unstored=tuple(unstored))

    def prune(self, device_id: str, *, before: int) -> int:
        """Delete one speaker's samples older than ``before`` (served by the primary key).

        Args:
            device_id: The speaker.
            before: The first minute kept, epoch seconds.

        Returns:
            The rows deleted.

        Raises:
            WifiStoreError: The delete was refused; nothing is deleted.
        """
        deleting = "DELETE FROM sample WHERE device_id = ? AND ts < ?"
        with _translated():
            return self._connection.execute(deleting, (device_id, before)).rowcount

    def vacuum(self) -> None:
        """Return the free pages of earlier deletes to the file system.

        Raises:
            WifiStoreError: The vacuum was refused (it takes the write lock, so busy as a write is).
        """
        # Each step of the pragma frees one page: fetchall() runs it to the end.
        with _translated():
            self._connection.execute("PRAGMA incremental_vacuum").fetchall()

    def device_ids(self) -> tuple[str, ...]:
        """List the speakers that have samples, for retention.

        A skip scan: each step asks the primary key for the smallest id above the last one, so the
        read costs one index search per speaker, where ``SELECT DISTINCT`` walks every row of the
        table (a ``WITHOUT ROWID`` table is its primary-key B-tree), the whole file once an hour.

        Returns:
            The distinct device ids, sorted as ``SELECT DISTINCT ... ORDER BY device_id`` sorts them.

        Raises:
            WifiStoreError: The read was refused.
        """
        with _translated():
            rows = self._connection.execute(_DEVICE_IDS)
            return tuple(str(row[0]) for row in rows)

    def readings(self, device_id: str, *, since: int, until: int) -> Generator[Reading]:
        """Read one speaker's samples of a span, oldest first, one row at a time.

        The read runs while the caller iterates and keeps its snapshot of the file until the caller
        is done, which holds back the ``-wal`` checkpoint: a caller finishes one speaker before it
        does anything slow.

        Args:
            device_id: The speaker.
            since: The first minute wanted, epoch seconds.
            until: The first minute no longer wanted.

        Yields:
            What the daily report takes from each sample.

        Raises:
            WifiStoreError: The read was refused, at its start or on a later row, or a row is damaged.
        """
        with _translated():
            for row in self._connection.execute(_READINGS, (device_id, since, until)):
                yield _reading(row)

    def wifi_speakers(self) -> StoredWifiSet:
        """Read the speakers the set marks Wi-Fi, parsed through the domain's address and interface.

        Returns:
            The speakers, and how many rows were skipped because they do not parse.

        Raises:
            WifiStoreError: The read was refused.
        """
        with _translated():
            parsed = [_parsed_speaker(tuple(row)) for row in self._connection.execute(_SELECT_WIFI)]
        speakers = tuple(speaker for speaker in parsed if speaker is not None)
        return StoredWifiSet(speakers=speakers, skipped=len(parsed) - len(speakers))

    def wifi_set_ids(self) -> frozenset[str]:
        """Read which speakers the set marks Wi-Fi, a row that does not parse included.

        Raises:
            WifiStoreError: The read was refused, or an id is no text.
        """
        with _translated():
            ids: list[object] = [row[0] for row in self._connection.execute(_SELECT_WIFI_IDS)]
        texts = frozenset(each for each in ids if isinstance(each, str))
        if len(texts) != len(ids):
            raise WifiStoreError("a stored speaker holds no valid device_id", fault=StoreFault.DAMAGED)
        return texts

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Write a site pass's view of the set in one transaction.

        ``WIFI`` stores the speaker as Wi-Fi with its interface, ``WIRED`` as not Wi-Fi; both stamp
        ``read_at``. ``UNANSWERED`` refreshes the name and address of a speaker the set holds and
        keeps the rest; ``UNCLEAR`` changes nothing. Every entry stamps its row's ``seen_at`` and
        clears its count of missed passes; every other row counts this pass as missed. Then an
        answer (``WIFI``, ``WIRED``) retires every row of another speaker at its address, and every
        row whose ``seen_at`` is older than ``read_at`` less
        :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S` and that
        :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_PASSES` passes in a row missed is
        retired; its samples stay for retention to age out.

        Args:
            entries: One entry per speaker the pass saw.
            read_at: The pass's time, epoch seconds.

        Raises:
            WifiStoreError: The write was refused; nothing of the set is written.
        """
        with _translated(), _immediate(self._connection):
            for entry in entries:
                _record_entry(self._connection, entry, read_at=read_at)
            _retire(self._connection, entries, read_at=read_at)


class PerCallWifiSet:
    """The Wi-Fi set as a pass records it: each call opens the database, runs, and closes it.

    A pass runs on ``serve``'s own thread every ``site_pass_s`` and writes the set in one short
    transaction, so a connection held between passes would buy nothing and would tie the file to
    that thread. A file a newer release wrote, or a library older than the floor, is no store this
    release may use: the sampler's own open names it in its error line and sampling stays off, so
    here the set is neither read nor written (nothing is raised, so the passes run on) and the
    file is not opened again until ``serve`` restarts.

    Args:
        path: The database file; created by the first call, as :meth:`WatchdogDb.open` does.
        busy_timeout_ms: How long a call waits for a lock the sampler holds.
    """

    __slots__ = ("_busy_timeout_ms", "_path", "_refused")

    def __init__(self, path: Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> None:
        """Keep the path; nothing is opened until a call."""
        self._path = path
        self._busy_timeout_ms = busy_timeout_ms
        self._refused = False

    def wifi_speakers(self) -> StoredWifiSet:
        """Read the set, as :meth:`WatchdogDb.wifi_speakers`; empty once the file was refused.

        Raises:
            WifiStoreError: The open or the read was refused.
        """
        with self._opened() as db:
            return StoredWifiSet(speakers=(), skipped=0) if db is None else db.wifi_speakers()

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Write a pass's view of the set, as :meth:`WatchdogDb.record_wifi_set`; nothing once refused.

        Raises:
            WifiStoreError: The open or the write was refused; nothing of the set is written.
        """
        with self._opened() as db:
            if db is not None:
                db.record_wifi_set(entries, read_at=read_at)

    @contextmanager
    def _opened(self) -> Generator[WatchdogDb | None]:
        """The database open for one call, or None once this release may not use the file."""
        if self._refused:
            yield None
            return
        try:
            db = WatchdogDb.open(self._path, busy_timeout_ms=self._busy_timeout_ms)
        except DatabaseNewerError, SqliteTooOldError:
            self._refused = True
            yield None
            return
        with db:
            yield db
