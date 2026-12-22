"""The state file: one JSON document, written atomically, read and written only under an OS lock.

The lock is ``filelock.FileLock`` on ``<state file>.lock`` with ``fallback_to_soft=False``: the
kernel releases it when its holder dies, so there is never a stale lock to break, and a file
system without ``flock`` fails closed rather than degrading to a lock a crash would leave behind.
It is never taken on the state file itself, whose inode every save swaps (``os.replace``).

``serve`` and every other command that saves (``accept``) must run as the same user, which
``install-service`` sets up: a save swaps in a 0o600 file owned by whoever saved it, and a lock
file is made 0o600 by whoever locks first, so a command run as another user (root via sudo) would
leave a file ``serve`` can no longer open. A store that may not create the state file therefore
refuses, before it takes the lock, a state file that is missing, that another user owns
(:class:`~soundtouch_watchdog.domain.errors.StateFileForeignOwnerError`), or that this user may
not reach at all, as ``serve``'s private directory refuses any other user, that is a directory,
whose name the system refuses (a NUL, a name over its limit), whose path runs through a loop of
symbolic links or a link that leads nowhere, or that can never exist because a part of its path
is a file (:class:`~soundtouch_watchdog.domain.errors.StateFileUnreadableError`); ``serve``'s store
refuses those last ones too, since no store could use such a path.

``load`` and ``save`` happen under the lock. A caller that saves nothing (``accept --dry-run``)
still takes it exactly like a saving caller, since what it reads decides what it would save. The
one reader without the lock is :meth:`FileStateStore.snapshot` (``self-check``, M3's ``repair``
before its quiet wait): it reads what the file holds now and changes nothing, so it must not wait
for a pass, sweep a temporary file or move a corrupt file aside. ``accept`` that finds no lock file
simply takes one, and leaves it exactly as any holder does: the lock file stays after a release.

A lock-free reader never stands in the WRITER's way: the one write ``serve``'s store makes on the
state file itself, its ``os.replace`` onto the file (a save, and the fresh state written over a
corrupt file), swaps the directory entry, which a reader holding the old file open does not stop.
Nothing else ``serve`` writes is a file a lock-free reader opens: a save's temporary file, the copy
of a corrupt file and the sweep of leftover temporary files use names no reader looks at, and a
reader meets the lock file only by taking the lock, which ``serve`` then waits for as for any holder.

One ``serve`` runs per state file: it holds a second lock, ``<state file>.serve.lock``
(:func:`serve_instance_lock`, taken without waiting), for its whole run, and a second ``serve``
refuses to start. No other command takes it, so ``accept`` and ``self-check`` run beside ``serve``
as before.

A corrupt state file is never renamed away. Its bytes are copied to a new file beside it
(``<state file>.corrupt-<epoch>``), and only then does the fresh state replace it in one step, so
the state path always holds the corrupt document or the fresh one: a reader in between finds the
corrupt file, never no file.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import os
import pwd
import re
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pydantic_core
from filelock import FileLock, Timeout
from pydantic import ValidationError

from soundtouch_watchdog.application.state import CorruptNotice, StoredState
from soundtouch_watchdog.domain.account_repair import AccountRepairs
from soundtouch_watchdog.domain.errors import (
    ServeAlreadyRunsError,
    StateFileCorruptError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
    StateLockNotHeldError,
    StateLockTimeoutError,
    StateUnreadableReason,
)

from ..config.watchdog import state_file
from ..site_access import SystemClock
from .document import StateDocument, document_of, state_of

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from soundtouch_watchdog.application.ports import Clock, OpenStateStore, StateStore

    from ..config.watchdog import WatchdogSettings

__all__ = [
    "MKSTEMP_RANDOM",
    "FileStateStore",
    "StoreSeams",
    "check_serve_instance",
    "serve_instance_lock",
    "state_store_opener",
]

_PRIVATE_DIRECTORY = 0o700
_PRIVATE_FILE = 0o600
_WAIT_FOREVER = -1
_TEMPORARY_SUFFIX = ".tmp"
#: What ``tempfile.mkstemp`` puts between the prefix and the suffix (a regular expression): a
#: sweep matches its own names by it, never a file someone else made.
MKSTEMP_RANDOM = "[a-z0-9_]+"


@dataclass(frozen=True, slots=True, kw_only=True)
class StoreSeams:
    """Where the store meets the operating system in a way a test substitutes.

    Attributes:
        replace: Swaps the written temporary file in; ``os.replace``. A test injects one that
            fails, to crash a save between writing and replacing.
        stat: Looks at the state file before anything else touches it; ``os.stat``. A test
            injects a refusal the real file system would give only on a broken disk or an odd name.
        lstat: Looks at the state file's own name without following a link it may be; ``os.lstat``.
            Told apart from a blocked ancestor: a test injects a refusal here to fabricate an
            ancestor this user truly cannot even list, and a symbolic link's own stat result to
            fabricate a link whose target lies behind a directory this user cannot enter.
        fsync: Makes a written file durable; ``os.fsync``. A test injects a full disk, which a
            write meets here at the latest.
    """

    replace: Callable[[str, Path], None] = os.replace
    stat: Callable[[Path], os.stat_result] = os.stat
    lstat: Callable[[Path], os.stat_result] = os.lstat
    fsync: Callable[[int], None] = os.fsync


class FileStateStore:
    """The :class:`~soundtouch_watchdog.application.ports.StateStore` on a local file.

    Args:
        path: The state file.
        clock: Stamps the name a corrupt file's bytes are kept under.
        create: This store is ``serve``'s and may create the directory (0o700) and the file.
        seams: The replace, stat and fsync it acts through (:class:`StoreSeams`).
        user: The user id the state file must be owned by when this store may not create it; the
            effective user when ``None``. A test passes another id to meet a file someone else owns.
    """

    def __init__(
        self,
        path: Path,
        *,
        clock: Clock,
        create: bool,
        seams: StoreSeams | None = None,
        user: int | None = None,
    ) -> None:
        """Keep the path and the collaborators; nothing is touched on disk yet."""
        self._path = path
        self._user = user if user is not None else os.geteuid()
        self._lock_path = path.with_name(f"{path.name}.lock")
        self._clock = clock
        self._create = create
        self._seams = seams if seams is not None else StoreSeams()
        self._file_lock = FileLock(self._lock_path, mode=_PRIVATE_FILE, fallback_to_soft=False)
        self._temporary_prefix = f".{path.name}."
        self._temporary_name = re.compile(
            re.escape(self._temporary_prefix) + MKSTEMP_RANDOM + re.escape(_TEMPORARY_SUFFIX)
        )

    @property
    def path(self) -> Path:
        """The state file."""
        return self._path

    @property
    def lock_path(self) -> Path:
        """The lock file beside it."""
        return self._lock_path

    @contextmanager
    def lock(self, *, timeout_s: float | None = None, on_wait: Callable[[Path], None] | None = None) -> Generator[None]:
        """Hold the state lock for the ``with`` block; see the port for the arguments."""
        self._ensure_place()
        self._acquire(timeout_s=timeout_s, on_wait=on_wait)
        try:
            yield
        finally:
            self._file_lock.release()

    def load(self) -> StoredState:
        """The stored state: fresh (and written) when missing or corrupt on ``serve``'s store.

        A temporary file a hard exit left mid-save is removed first; the lock rules out a save
        still writing one.

        Raises:
            StateLockNotHeldError: Called outside :meth:`lock`.
            StateFileMissingError: The file is missing and this store may not create it.
            StateFileCorruptError: The file is corrupt and this store may not replace it.
        """
        self._require_lock("load")
        self._sweep_leftover_temporaries()
        raw = self._read()
        if raw is None:
            return self._start_fresh(corrupt_notice=None)
        try:
            return _parsed(raw)
        except _NotJsonError, ValidationError:
            return self._replace_corrupt(raw)

    def snapshot(self) -> StoredState:
        """The stored state as the file holds it now, read without the lock; nothing is changed.

        It never waits for a pass and never writes: no lock (or lock file), no temporary-file
        sweep, no corrupt file copied aside or replaced, not even on ``serve``'s store. A pass holding
        the lock may be mid-way: the snapshot shows its last save.

        Raises:
            StateFileMissingError: The file (or its directory) is missing, whichever store this is.
            StateFileForeignOwnerError: Another user owns the file.
            StateFileUnreadableError: This user may not reach or read the file, it is a directory,
                or the system refuses its name.
            StateFileCorruptError: The file is not a schema v1 document; it is left as it is.
        """
        self._check_file()
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            raise StateFileMissingError(self._path) from None
        except PermissionError:
            raise StateFileUnreadableError(self._path) from None
        try:
            return _parsed(raw)
        except _NotJsonError, ValidationError:
            raise StateFileCorruptError(self._path) from None

    def save(self, state: StoredState) -> None:
        """Replace the stored state atomically.

        Raises:
            StateLockNotHeldError: Called outside :meth:`lock`.
        """
        self._require_lock("save")
        self._write(state)

    def check_path(self) -> None:
        """Refuse, touching nothing, a state path this store could never use; see the port."""
        if self._create:
            self._looked_at()
        else:
            self._check_file()

    def _ensure_place(self) -> None:
        # serve's store makes the directory; any other refuses a missing directory or file, and a
        # file another user owns, before it touches anything (a lock file included). No store gets
        # past a path none could use (a directory there, a name the system refuses).
        self.check_path()
        if self._create:
            _private_directory(self._path.parent)

    def _check_file(self) -> None:
        found = self._looked_at()
        if found is None:
            raise StateFileMissingError(self._path)
        if found.st_uid != self._user:
            raise StateFileForeignOwnerError(self._path, owner=_user_name(found.st_uid))
        # stat reads the directory, never the file, so a file this user owns but whose mode
        # forbids reading passes everything above and would fail only at the load, mid-command.
        if not os.access(self._path, os.R_OK):
            raise StateFileUnreadableError(self._path)

    def _looked_at(self) -> os.stat_result | None:
        """The state file's ``stat``; ``None`` when it (or its directory) is missing.

        Raises:
            StateFileUnreadableError: This user may not reach it, it is a directory, a part of its
                path is a file (so it can never exist), or the system refuses its name or cannot
                follow its path. ``serve``'s store (``create``), which looks before it makes
                anything, names this ``NOT_ENTERABLE`` and the directory it cannot enter, never
                the read denial: the "run it as the user serve runs as" remedy makes no sense to a
                caller already running as that user, and "may not write to" would not fix a
                directory this user cannot even enter.
        """
        try:
            found = self._seams.stat(self._path)
        except NotADirectoryError:
            raise StateFileUnreadableError(self._path, reason=StateUnreadableReason.NOT_A_DIRECTORY) from None
        except FileNotFoundError:
            self._refuse_a_path_that_can_never_exist()
            return None
        except PermissionError:
            if self._create:
                # serve's own user, refused before it has made anything: the read denial names a
                # file that may not even exist yet and tells this user to become itself, and
                # NOT_WRITABLE's "give it write access" would not fix a directory this user cannot
                # even enter. Named instead is the nearest directory on the path it cannot enter,
                # unless the state file's own name is a link into one: no ancestor on the
                # configured path is then at fault, so neither that remedy nor the sudo clause fits.
                if self._blocked_behind_its_own_link():
                    raise StateFileUnreadableError(
                        self._path, reason=StateUnreadableReason.LINK_TARGET_NOT_ENTERABLE
                    ) from None
                where = self._blocked_ancestor()
                configured = self._same_directory(where, self._path.parent)
                reason = (
                    StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE
                    if configured
                    else StateUnreadableReason.NOT_ENTERABLE
                )
                raise StateFileUnreadableError(self._path, reason=reason, where=where) from None
            raise StateFileUnreadableError(self._path) from None
        except ValueError:
            # Python's own refusal of a NUL in a path.
            raise StateFileUnreadableError(self._path, reason=StateUnreadableReason.INVALID_NAME) from None
        except OSError as exc:
            raise StateFileUnreadableError(self._path, reason=_unreadable_reason(exc)) from None
        if stat.S_ISDIR(found.st_mode):
            # Its read would fail (IsADirectoryError) as a crash, not a refusal.
            raise StateFileUnreadableError(self._path, reason=StateUnreadableReason.DIRECTORY)
        return found

    def _refuse_a_path_that_can_never_exist(self) -> None:
        """Refuse a path ``stat`` reported as not found that no command could ever use.

        "Not found" is all the errno says for two shapes. A name over the system's limit behind a
        directory that is missing: the lookup stops at the missing directory and never reaches the
        long name, which ``mkdir`` would then refuse. A broken link resolves to nothing, so stat
        reports it the same way; serve's store would meet it again at mkdir (FileExistsError, the
        link itself is there), too late to refuse cleanly. Each is told apart here, before anything
        is touched; a path that is merely missing returns.

        Raises:
            StateFileUnreadableError: The path has one of those shapes.
        """
        if _name_over_the_limit(self._path):
            raise StateFileUnreadableError(self._path, reason=StateUnreadableReason.NAME_TOO_LONG) from None
        dangling = self._dangling_symlink_ahead()
        if dangling is not None:
            raise StateFileUnreadableError(
                self._path, reason=StateUnreadableReason.DANGLING_LINK, where=dangling
            ) from None

    def _dangling_symlink_ahead(self) -> Path | None:
        # Not through the stat seam: a symbolic link that resolves nowhere is a shape of the
        # path, not a device failure a test needs to inject. The one nearest the root is named:
        # it is the one to fix first.
        for part in (*reversed(self._path.parents), self._path):
            if _is_dangling_symlink(part):
                return part
        return None

    def _blocked_ancestor(self) -> Path:
        """The nearest directory on the path this user cannot enter, met as the state file's own stat refused.

        Walked fresh from the root: ``stat`` on a directory needs search permission only on its
        own parent, so a directory this user may not enter (0o700, owned by another user) still
        stats cleanly itself; only a look *inside* it fails. The first part a look inside fails on
        names the directory at fault, which may be any ancestor, not only the immediate parent.
        A part that is a symbolic link stats only as far as its target lets it, so a refusal met
        at a link is followed into the link's target, walked the same way: the directory holding
        the link is one this user can enter. Falls back to the immediate parent if the permission
        that first refused this lookup was lifted in between (a race no retry here closes).
        """
        found = self._nearest_unenterable(self._path, hops=_MAX_LINK_HOPS)
        return self._path.parent if found is None else found

    def _nearest_unenterable(self, path: Path, *, hops: int) -> Path | None:
        checked = path.parent
        for part in (*reversed(path.parents), path):
            try:
                self._seams.stat(part)
            except OSError:
                # A second refusal here (not only PermissionError) still names a real directory
                # at fault, better than none; the caller already knows this is a permission case.
                behind = self._unenterable_behind_link(part, hops=hops)
                return checked if behind is None else behind
            checked = part
        return None

    def _unenterable_behind_link(self, part: Path, *, hops: int) -> Path | None:
        """The directory at fault inside the target of ``part``, if ``part`` is a symbolic link."""
        if hops == 0:
            return None
        try:
            if not stat.S_ISLNK(self._seams.lstat(part).st_mode):
                return None
            target = part.readlink()
        except OSError:
            return None
        # A relative target is resolved from the directory the link really lives in, as the system
        # does: from the spelling that reached it, a `..` in the target names another directory.
        # That directory always resolves: lstat on the link inside it just succeeded.
        found = self._nearest_unenterable(Path(os.path.realpath(part.parent)) / target, hops=hops - 1)
        # Past a link the configured spelling no longer applies, so the directory is named by its
        # real path; it stated cleanly, so that resolves too.
        return None if found is None else Path(os.path.realpath(found))

    def _blocked_behind_its_own_link(self) -> bool:
        """Whether the refusal met is behind the state file's own name, a symbolic link, not an ancestor.

        ``lstat`` on the state file's own name needs search permission only on its parent, the
        same as ``stat`` on a directory: if it succeeds and what it finds is a symbolic link, every
        directory on the configured path could be entered, and the earlier look that followed the
        link (into whatever the link points at) is what was refused. A second refusal here means
        the parent itself cannot even be listed, which is an ordinary blocked ancestor instead, so
        this reports ``False`` and lets :meth:`_blocked_ancestor` name the real one.
        """
        try:
            found = self._seams.lstat(self._path)
        except OSError:
            return False
        return stat.S_ISLNK(found.st_mode)

    def _same_directory(self, where: Path, configured: Path) -> bool:
        """Whether ``where`` and ``configured`` name the same directory, past a different ``..`` spelling.

        Lexical equality covers every accepted spelling but ``..``, which ``pathlib`` keeps
        literally: :meth:`_blocked_ancestor` walks the path component by component, so for a
        configured directory spelled ``<d>/state/../state`` it can stat and refuse the
        intermediate step ``<d>/state/..`` without ever stating ``configured``'s own literal
        spelling, though both name the same directory. A lexical mismatch is tried once more with
        ``os.path.realpath``; a failure there falls back to the lexical answer, since no store
        could use a path it cannot even resolve.
        """
        if where == configured:
            return True
        try:
            return os.path.realpath(where) == os.path.realpath(configured)
        except OSError, ValueError:
            return False

    def _acquire(self, *, timeout_s: float | None, on_wait: Callable[[Path], None] | None) -> None:
        try:
            self._file_lock.acquire(blocking=False)
        except Timeout:
            pass
        else:
            return
        if on_wait is not None:
            on_wait(self._lock_path)
        try:
            self._file_lock.acquire(timeout=_WAIT_FOREVER if timeout_s is None else timeout_s)
        except Timeout:
            raise StateLockTimeoutError(self._lock_path, timeout_s=timeout_s or 0) from None

    def _require_lock(self, operation: str) -> None:
        if not self._file_lock.is_locked:
            raise StateLockNotHeldError(f"state {operation} outside the state lock: {self._path}")

    def _sweep_leftover_temporaries(self) -> None:
        # Only this store's own temp names: anything else in the directory is not ours to remove.
        for entry in self._path.parent.iterdir():
            if self._temporary_name.fullmatch(entry.name) and entry.is_file():
                entry.unlink(missing_ok=True)

    def _read(self) -> bytes | None:
        """The file's bytes; ``None`` when it is missing and this store may create it."""
        try:
            return self._path.read_bytes()
        except FileNotFoundError:
            if not self._create:
                raise StateFileMissingError(self._path) from None
            return None
        except PermissionError:
            # The mode changed after check_path looked; refused as check_path would refuse it.
            if not self._create:
                raise StateFileUnreadableError(self._path) from None
            raise

    def _replace_corrupt(self, raw: bytes) -> StoredState:
        # Unreadable as schema v1: keep the bytes for a person to look at, and start over. The
        # notice is written into the fresh state, so it survives until a delivered message clears it.
        if not self._create:
            raise StateFileCorruptError(self._path)
        found_at = self._clock.now()
        kept = self._keep_aside(raw, found_at=found_at)
        fresh = self._replacement(CorruptNotice(moved_to=kept, found_at=found_at))
        try:
            self._swap_in(fresh)
        except BaseException:
            # The state file still holds these bytes, so the next pass copies them again; a copy
            # per failed pass would pile up beside one corrupt file. A cleanup that fails itself
            # must not hide why the replace failed.
            with contextlib.suppress(OSError):
                kept.unlink(missing_ok=True)
            raise
        _fsync_directory(self._path.parent)
        return fresh

    def _replacement(self, notice: CorruptNotice) -> StoredState:
        """The state written over a corrupt file: a fresh one carrying the notice."""
        return StoredState.fresh(corrupt_notice=notice)

    def _start_fresh(self, *, corrupt_notice: CorruptNotice | None) -> StoredState:
        fresh = StoredState.fresh(corrupt_notice=corrupt_notice)
        self._write(fresh)
        return fresh

    def _keep_aside(self, raw: bytes, *, found_at: int) -> Path:
        stamp = f"{self._path.name}.corrupt-{found_at}"
        target = self._path.with_name(stamp)
        attempt = 0
        # Two corruptions in one second must not overwrite the first copy.
        while not _written_as_new(target, raw, fsync=self._seams.fsync):
            attempt += 1
            target = self._path.with_name(f"{stamp}-{attempt}")
        return target

    def _write(self, state: StoredState) -> None:
        self._swap_in(state)
        _fsync_directory(self._path.parent)

    def _swap_in(self, state: StoredState) -> None:
        # The state file is replaced in one step; the directory entry is made durable by the caller.
        data = pydantic_core.to_json(document_of(state).saved_form(), indent=2, inf_nan_mode="null") + b"\n"
        # mkstemp creates the file 0o600 in the state file's own directory, so the replace is a rename.
        handle, temporary = tempfile.mkstemp(
            dir=self._path.parent, prefix=self._temporary_prefix, suffix=_TEMPORARY_SUFFIX
        )
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
                file.flush()
                self._seams.fsync(file.fileno())
            seams = self._seams
            seams.replace(temporary, self._path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _written_as_new(path: Path, data: bytes, *, fsync: Callable[[int], None]) -> bool:
    """``data`` written (and synced) to ``path`` if no file was there; ``False``, untouched, if one was.

    A write that fails (a full disk) removes the file it made, so no partial copy stays behind.
    """
    created = False
    try:
        with open(path, "xb", opener=_private) as file:
            created = True
            file.write(data)
            file.flush()
            fsync(file.fileno())
    except FileExistsError:
        return False
    except BaseException:
        if created:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
        raise
    return True


def _private(path: str, flags: int) -> int:
    # The copy of a corrupt file holds the state's private data: 0o600, as every save leaves it.
    return os.open(path, flags, _PRIVATE_FILE)


class _NotJsonError(ValueError):
    """The state file's bytes are not one JSON document."""


def _parsed(raw: bytes) -> StoredState:
    # Only the parse is caught as "not JSON": a ValueError from state_of is a defect, not a corrupt file.
    try:
        value: object = pydantic_core.from_json(raw, allow_inf_nan=False)
    except ValueError:
        raise _NotJsonError from None
    return state_of(StateDocument.model_validate(value))


def _user_name(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f"uid {uid}"


#: How many symbolic links in a row a refusal is followed through to name the directory at fault;
#: the system's own limit (40 on Linux) makes a longer chain a loop, refused elsewhere.
_MAX_LINK_HOPS = 40
#: The longest name, in bytes, the file systems serve's state lives on allow (NAME_MAX).
_NAME_MAX_BYTES = 255
_UNREADABLE_ERRNOS = {
    errno.ENAMETOOLONG: StateUnreadableReason.NAME_TOO_LONG,
    errno.ELOOP: StateUnreadableReason.LINK_LOOP,
}


def _unreadable_reason(exc: OSError) -> StateUnreadableReason:
    """Why a ``stat`` that failed with ``exc`` means no command can use the path; ``exc`` itself otherwise.

    Raises:
        OSError: ``exc``, for a failure that says nothing about the path (a disk error).
    """
    reason = _UNREADABLE_ERRNOS.get(exc.errno or 0)
    if reason is not None:
        return reason
    # A file system that refuses a character in a name (vfat, a network share) says EINVAL.
    if exc.errno == errno.EINVAL:
        return StateUnreadableReason.INVALID_NAME
    raise exc


def _name_over_the_limit(path: Path) -> bool:
    # Counted in bytes as the file system stores the name (os.fsencode keeps a surrogate-escaped
    # byte as the one byte it stands for), the unit NAME_MAX is in.
    return any(len(os.fsencode(part)) > _NAME_MAX_BYTES for part in path.parts)


def _is_dangling_symlink(path: Path) -> bool:
    """Whether ``path`` exists as a symbolic link that resolves to nothing."""
    return path.is_symlink() and not path.exists()


def _private_directory(directory: Path) -> None:
    # serve's state directory, made 0o700 when missing; one that exists is left as it is.
    if not directory.is_dir():
        directory.mkdir(mode=_PRIVATE_DIRECTORY, parents=True, exist_ok=True)
        # mkdir's mode passes through the umask; the directory this store made is private.
        directory.chmod(_PRIVATE_DIRECTORY)


def _instance_lock_refusal(path: Path, exc: OSError, *, user: int) -> StateFileUnreadableError:
    """The refusal for ``exc``, met making the state directory or opening the instance lock file.

    The part ``exc`` names (its ``filename``: the directory ``mkdir`` could not make, the lock file
    it could not open) and its errno decide the reason, so the owner reads the cause the system
    gave: a symbolic link that leads nowhere (``mkdir`` meets the link itself, ``FileExistsError``,
    which no reader-side ``stat`` meets), no write access (:func:`_write_refused`), a read-only file
    system, a name or path :func:`_unreadable_reason` names, and anything else quoted as the system
    words it. ``serve`` runs as the user that is refused here, so none of these is the read denial
    with its "another user, sudo" remedy.
    """
    failed = Path(exc.filename) if isinstance(exc.filename, str) else path.parent
    if isinstance(exc, FileExistsError):
        return StateFileUnreadableError(path, reason=StateUnreadableReason.DANGLING_LINK, where=failed)
    if isinstance(exc, PermissionError):
        return _write_refused(path, failed, user=user)
    if exc.errno == errno.EROFS:
        return StateFileUnreadableError(path, reason=StateUnreadableReason.READ_ONLY, where=failed)
    try:
        return StateFileUnreadableError(path, reason=_unreadable_reason(exc), where=failed)
    except OSError:
        cause = exc.strerror or type(exc).__name__
        return StateFileUnreadableError(path, reason=StateUnreadableReason.SYSTEM_REFUSED, where=failed, cause=cause)


def _write_refused(path: Path, failed: Path, *, user: int) -> StateFileUnreadableError:
    """The refusal for a ``PermissionError`` on ``failed``: whose lock file it is, or which directory.

    A lock file that is there already and another user owns is that user's leftover. One this user
    owns but may not write is named itself. Nothing there yet means the directory it was to be made
    in refused.
    """
    try:
        found = failed.stat()
    except OSError:
        return StateFileUnreadableError(path, reason=StateUnreadableReason.NOT_WRITABLE, where=failed.parent)
    if found.st_uid != user:
        return StateFileUnreadableError(
            path, reason=StateUnreadableReason.LOCK_FOREIGN_OWNER, where=failed, owner=_user_name(found.st_uid)
        )
    return StateFileUnreadableError(path, reason=StateUnreadableReason.NOT_WRITABLE, where=failed)


@contextmanager
def serve_instance_lock(path: Path, *, user: int | None = None) -> Generator[None]:
    """Hold ``<state file>.serve.lock`` for the ``with`` block: one ``serve`` per state file.

    Taken without waiting: a lock another process holds means another ``serve`` runs on this
    state. An OS lock like the state lock (``fallback_to_soft=False``), so a ``serve`` that died
    leaves nothing to break. The state directory is made (0o700) when missing, as ``serve``'s
    store makes it.

    Args:
        path: The state file.
        user: The user id a lock file already there must be owned by; the effective user when
            ``None``. A test passes another id to meet a lock file someone else owns.

    Raises:
        ServeAlreadyRunsError: Another process holds the lock.
        StateFileUnreadableError: The directory could not be made, or its lock file could not be
            opened (a symbolic link that leads nowhere in the way, a directory this user may not
            write to, a lock file another user left, a read-only file system, another refusal of
            the system), each with its own reason, rather than the errno escaping as the
            process's exit code.
    """
    owner = user if user is not None else os.geteuid()
    try:
        _private_directory(path.parent)
    except OSError as exc:
        raise _instance_lock_refusal(path, exc, user=owner) from None
    lock = FileLock(_instance_lock_file(path), mode=_PRIVATE_FILE, fallback_to_soft=False)
    try:
        lock.acquire(blocking=False)
    except Timeout:
        raise ServeAlreadyRunsError(path) from None
    except OSError as exc:
        raise _instance_lock_refusal(path, exc, user=owner) from None
    try:
        yield
    finally:
        lock.release()


def check_serve_instance(path: Path, *, user: int | None = None) -> None:
    """Refuse what :func:`serve_instance_lock` would refuse, making nothing on disk.

    ``serve`` asks this among its checks before it decides how it exits, and a ``serve`` refused
    for any reason (a later start included) leaves the disk as it found it: only a ``serve`` that
    starts makes the state directory and the lock file. A lock file already there is taken and let
    go at once, which opens it and makes nothing; that is how another ``serve`` holding it, or a
    lock file another user left, is met. With none there no ``serve`` can hold it, and what taking
    it would meet is the directory it is made in, or the nearest one there for the state directory
    to be made in: a read-only file system, or one this user may not write to or enter, refused
    with the reason the lock itself would give.

    Args:
        path: The state file.
        user: As for :func:`serve_instance_lock`.

    Raises:
        ServeAlreadyRunsError: Another process holds the lock.
        StateFileUnreadableError: The lock could not be set up there.
    """
    lock_file = _instance_lock_file(path)
    if os.path.lexists(lock_file):
        with serve_instance_lock(path, user=user):
            return
    target = _first_part_to_make(lock_file)
    refused = _cannot_make_in(target.parent)
    if refused is not None:
        owner = user if user is not None else os.geteuid()
        # The errno and the part it names that making it would meet, so the refusal reads as the
        # lock's own: a PermissionError for EACCES, the read-only file system for EROFS.
        raise _instance_lock_refusal(path, OSError(refused, os.strerror(refused), str(target)), user=owner)


def _instance_lock_file(path: Path) -> Path:
    return path.with_name(f"{path.name}.serve.lock")


def _first_part_to_make(lock_file: Path) -> Path:
    """The outermost part of ``lock_file``'s path not there yet: what making the lock would make first."""
    target = lock_file
    while target.parent != target and not target.parent.is_dir():
        target = target.parent
    return target


def _cannot_make_in(directory: Path) -> int | None:
    """The errno making an entry in ``directory`` would meet, or ``None`` when it would not be refused."""
    try:
        read_only = bool(os.statvfs(directory).f_flag & os.ST_RDONLY)
    except OSError:
        read_only = False
    if read_only:
        return errno.EROFS
    # The effective user's rights: serve runs as that user.
    if not os.access(directory, os.W_OK | os.X_OK, effective_ids=True):
        return errno.EACCES
    return None


def _fsync_directory(directory: Path) -> None:
    # The rename is durable only once the directory entry is.
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


class LatchingFileStateStore(FileStateStore):
    """The state store of a site with account or wedge repair on: a replaced state starts latched.

    The corrupt file moved aside may have held the latch, an interrupted repair or press, or a
    window, and none of it can be read back, so its replacement starts with automatic account and
    wedge repair latched off (``state-replaced``) until a person resets it. A missing file held nothing
    and starts unlatched. Every argument is :class:`FileStateStore`'s.
    """

    def _replacement(self, notice: CorruptNotice) -> StoredState:
        fresh = super()._replacement(notice)
        return dataclasses.replace(fresh, account_repairs=AccountRepairs.replaced(at=notice.found_at))


def state_store_opener(*, clock: Clock | None = None) -> OpenStateStore:
    """Build the ``open_state_store`` port. Tests pass a fixed clock.

    Opening touches nothing on disk; the store's first ``lock`` does.

    Examples:
        >>> from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
        >>> state_store_opener()(WatchdogSettings(), create=False).path.name
        'state.json'
    """
    real_clock: Clock = clock if clock is not None else SystemClock()

    def open_state_store(settings: WatchdogSettings, *, create: bool) -> StateStore:
        repair = settings.repair
        kind = LatchingFileStateStore if repair.repairs_accounts or repair.repairs_wedges else FileStateStore
        return kind(state_file(settings.state), clock=real_clock, create=create)

    return open_state_store
