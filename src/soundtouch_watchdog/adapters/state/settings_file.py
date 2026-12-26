"""``settings.json`` beside the state file: the settings changed while the watchdog runs.

It has a lock of its own, so a change never waits for a pass. It is read without the lock: a writer
replaces it in one step.

Only the user ``serve`` runs as may write it. The same command run by root would leave a file
``serve`` cannot open, so a writer first asks the state file whose it is, as ``accept`` does.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from contextlib import contextmanager
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple, cast

import pydantic_core
from filelock import FileLock, Timeout

from soundtouch_watchdog.application.settings_store import ReplacedFile, SettingsProblem, StoredSettings
from soundtouch_watchdog.domain.changeable import (
    CHANGEABLE,
    SettingValue,
    UnknownSettingError,
    ValueRefusedError,
    checked_value,
)
from soundtouch_watchdog.domain.errors import SettingsNotStoredError
from soundtouch_watchdog.domain.text import describe_exception

from .safe_file import AtomicFile
from .store import FileStateStore, StoreSeams

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from pathlib import Path

    from soundtouch_watchdog.application.ports import Clock

__all__ = ["SettingsFile"]

_NAME = "settings.json"
_FORMAT = 1
#: Far more than every setting with its longest value needs.
_MAX_BYTES = 64 * 1024
_LOCK_WAIT_S = 5.0
_KEPT = re.compile(re.escape(_NAME) + r"\.corrupt-[0-9]{1,20}(-[0-9]{1,6})?")
#: The last second a date can show.
_LAST_SECOND = 253_402_300_799

logger = logging.getLogger(__name__)


class _DamagedError(ValueError):
    """The bytes are no settings file of any version."""


class _NewerError(ValueError):
    """A newer version wrote the file."""


class _Content(NamedTuple):
    """What the file holds.

    Attributes:
        entries: Every entry as the file holds it, known or not.
        replaced: The damaged file it took the place of.
    """

    entries: Mapping[str, object]
    replaced: ReplacedFile | None = None


class SettingsFile:
    """The :class:`~soundtouch_watchdog.application.settings_store.SettingsStore` on a local file.

    Args:
        state: The state file; the settings file lies beside it.
        clock: Stamps the name a damaged file is kept under.
        seams: The replace and fsync it writes through.
        user: The user the state file must belong to for a write; the effective user when ``None``.
        lock_wait_s: How long a change waits for another one.
    """

    def __init__(
        self,
        state: Path,
        *,
        clock: Clock,
        seams: StoreSeams | None = None,
        user: int | None = None,
        lock_wait_s: float = _LOCK_WAIT_S,
    ) -> None:
        """Keep the paths and the collaborators; nothing is touched on disk yet."""
        self._path = state.with_name(_NAME)
        self._clock = clock
        self._lock_wait_s = lock_wait_s
        seams = seams if seams is not None else StoreSeams()
        self._fsync = seams.fsync
        self._fsync_directory = seams.fsync_directory
        self._file = AtomicFile(self._path, replace=seams.replace, fsync=seams.fsync)
        self._state = FileStateStore(state, clock=clock, create=False, user=user)

    def read(self) -> StoredSettings:
        """What is stored now; see the port."""
        try:
            return _judged(self._content())
        except _DamagedError:
            return StoredSettings(problem=SettingsProblem.DAMAGED)
        except _NewerError:
            return StoredSettings(problem=SettingsProblem.NEWER)

    def change(
        self, setting_id: str, value: object, *, check: Callable[[StoredSettings], None] | None = None
    ) -> StoredSettings:
        """Store or forget one change; see the port."""
        if setting_id not in CHANGEABLE:
            raise UnknownSettingError
        checked = None if value is None else checked_value(setting_id, value)
        self._state.check_path()
        with _not_stored(), self._locked():
            content = self._content_to_change()
            before = _Content({}) if content is None else content
            stored = _judged(before)
            if check is not None:
                check(stored)
            changed = {key: entry for key, entry in before.entries.items() if key != setting_id}
            if checked is not None:
                changed[setting_id] = checked
            if content is None:
                return _judged(self._replace_damaged(changed))
            # Asked for again after a lost answer: nothing to write, so nothing that can fail.
            in_place = len(changed) == len(before.entries) and stored.values.get(setting_id) == checked
            if in_place:
                return stored
            after = before._replace(entries=changed)
            self._write(after)
            return _judged(after)

    def set_aside_if_damaged(self) -> None:
        """Put an empty file in place of a damaged one; see the port."""
        if self.read().problem is not SettingsProblem.DAMAGED:
            return
        self._state.check_path()
        with _not_stored(), self._locked():
            # Read again: a change may have replaced it since.
            if self.read().problem is SettingsProblem.DAMAGED:
                self._replace_damaged({})

    def forget_replaced(self, replaced: ReplacedFile) -> None:
        """Take the record of a damaged file off; see the port."""
        self._state.check_path()
        with _not_stored(), self._locked():
            content = self._content_to_change()
            # Another one may have been found since: that one is still to be told.
            if content is not None and content.replaced == replaced:
                self._write(content._replace(replaced=None))

    @contextmanager
    def _locked(self) -> Generator[None]:
        # A lock of its own for each use: ``serve``'s pass and its socket call this from two threads,
        # and one shared lock object would let the second in.
        lock = FileLock(self._path.with_name(f"{_NAME}.lock"), mode=0o600, fallback_to_soft=False)
        try:
            lock.acquire(timeout=self._lock_wait_s)
        except Timeout:
            raise SettingsNotStoredError("another change is being stored") from None
        try:
            yield
        finally:
            lock.release()

    def _content(self) -> _Content:
        """What the file holds; nothing when there is no file."""
        try:
            with self._path.open("rb") as file:
                raw = file.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return _Content({})
        return _parsed(raw, self._path.parent)

    def _content_to_change(self) -> _Content | None:
        """What the file holds; ``None`` when it is damaged."""
        try:
            return self._content()
        except _DamagedError:
            return None
        except _NewerError:
            raise SettingsNotStoredError("a newer version of the watchdog wrote the settings file") from None

    def _replace_damaged(self, entries: Mapping[str, object]) -> _Content:
        # Copied, not moved: until the new file, which tells of the damage, is in place, the damaged
        # one stays where the next look finds it. So no failure in between can hide it.
        found_at = self._clock.now()
        kept = self._free_name(found_at)
        content = _Content(entries, ReplacedFile(moved_to=kept, found_at=found_at))
        try:
            self._copy_to(kept)
            self._write(content)
        except BaseException:
            kept.unlink(missing_ok=True)
            raise
        return content

    def _free_name(self, found_at: int) -> Path:
        stamp = f"{_NAME}.corrupt-{found_at}"
        target = self._path.with_name(stamp)
        attempt = 0
        # Two damaged files in one second must not replace each other. The lock keeps the name free.
        while target.exists():
            attempt += 1
            target = self._path.with_name(f"{stamp}-{attempt}")
        return target

    def _copy_to(self, target: Path) -> None:
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(handle, "wb") as copy, self._path.open("rb") as damaged:
            shutil.copyfileobj(damaged, copy)
            copy.flush()
            self._fsync(copy.fileno())

    def _write(self, content: _Content) -> None:
        data = _rendered(content)
        try:
            # Entries of another version are carried along as they are, and one of them can grow past
            # what the reader takes. Refused here, or the next look would find a damaged file.
            _parsed(data, self._path.parent)
        except ValueError:
            raise SettingsNotStoredError("the settings file could not be read back after this change") from None
        self._file.sweep()
        self._file.swap_in(data)
        self._sync_folder()

    def _sync_folder(self) -> None:
        # The new file is in place and is what every reader sees, so a failure here is no failed
        # change; only a power cut right now could still bring the old file back.
        try:
            self._fsync_directory(self._path.parent)
        except OSError as exc:
            logger.warning(
                "the changed settings are stored, but a power cut now could undo it: %s", describe_exception(exc)
            )


@contextmanager
def _not_stored() -> Generator[None]:
    try:
        yield
    except OSError as exc:
        raise SettingsNotStoredError(exc.strerror or type(exc).__name__) from exc


def _rendered(content: _Content) -> bytes:
    document: dict[str, object] = {"format": _FORMAT, "settings": dict(content.entries)}
    if content.replaced is not None:
        document["replaced"] = {"moved_to": content.replaced.moved_to.name, "found_at": content.replaced.found_at}
    try:
        return pydantic_core.to_json(document, indent=2) + b"\n"
    except ValueError:
        # Nested deeper than the writer goes, which on some systems is less than the reader takes.
        raise SettingsNotStoredError("the settings file cannot be written with what is in it") from None


def _parsed(raw: bytes, directory: Path) -> _Content:
    if len(raw) > _MAX_BYTES:
        raise _DamagedError
    try:
        document: object = pydantic_core.from_json(raw, allow_inf_nan=False)
    except ValueError:
        raise _DamagedError from None
    if not isinstance(document, dict):
        raise _DamagedError
    fields = cast("dict[str, object]", document)
    written_as = fields.get("format")
    if type(written_as) is not int or written_as < _FORMAT:
        raise _DamagedError
    if written_as > _FORMAT:
        raise _NewerError
    entries = fields.get("settings")
    if not isinstance(entries, dict):
        raise _DamagedError
    return _Content(cast("dict[str, object]", entries), _replaced(fields.get("replaced"), directory))


def _replaced(record: object, directory: Path) -> ReplacedFile | None:
    # A record nobody wrote so is passed over: it must not cost the settings beside it.
    if not isinstance(record, dict):
        return None
    fields = cast("dict[str, object]", record)
    name, found_at = fields.get("moved_to"), fields.get("found_at")
    if not isinstance(name, str) or _KEPT.fullmatch(name) is None:
        return None
    if type(found_at) is not int or not 0 <= found_at <= _LAST_SECOND:
        return None
    return ReplacedFile(moved_to=directory / name, found_at=found_at)


def _judged(content: _Content) -> StoredSettings:
    values: dict[str, SettingValue] = {}
    ignored: list[str] = []
    for setting_id, value in content.entries.items():
        try:
            values[setting_id] = checked_value(setting_id, value)
        except UnknownSettingError, ValueRefusedError:
            ignored.append(setting_id)
    return StoredSettings(values=MappingProxyType(values), ignored=tuple(sorted(ignored)), replaced=content.replaced)
