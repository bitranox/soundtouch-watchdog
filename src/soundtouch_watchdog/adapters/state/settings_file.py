"""``settings.json`` beside the state file: the settings changed while the watchdog runs.

It has a lock of its own, so a change never waits for a pass. It is read without the lock: a writer
replaces it in one step.

Only the user ``serve`` runs as may write it. The same command run by root would leave a file
``serve`` cannot open, so a writer first asks the state file whose it is, as ``accept`` does.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

import pydantic_core
from filelock import FileLock, Timeout

from soundtouch_watchdog.application.settings_store import SettingsProblem, StoredSettings
from soundtouch_watchdog.domain.changeable import (
    CHANGEABLE,
    SettingValue,
    UnknownSettingError,
    ValueRefusedError,
    checked_value,
)
from soundtouch_watchdog.domain.errors import SettingsNotStoredError

from .safe_file import AtomicFile, fsync_directory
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


class _DamagedError(ValueError):
    """The bytes are no settings file of any version."""


class _NewerError(ValueError):
    """A newer version wrote the file."""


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
        self._file = AtomicFile(self._path, replace=seams.replace, fsync=seams.fsync)
        self._state = FileStateStore(state, clock=clock, create=False, user=user)

    def read(self) -> StoredSettings:
        """What is stored now; see the port."""
        try:
            return _judged(self._entries())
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
            entries = self._entries_to_change()
            if check is not None:
                check(_judged(entries))
            changed = {key: entry for key, entry in entries.items() if key != setting_id}
            if checked is not None:
                changed[setting_id] = checked
            if changed != entries:
                self._write(changed)
            return _judged(changed)

    def set_aside_if_damaged(self) -> Path | None:
        """Move a damaged file out of the way; see the port."""
        if self.read().problem is not SettingsProblem.DAMAGED:
            return None
        self._state.check_path()
        with _not_stored(), self._locked():
            # Read again: a change may have replaced it since.
            return self._set_aside() if self.read().problem is SettingsProblem.DAMAGED else None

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

    def _entries(self) -> Mapping[str, object]:
        """Every entry as the file holds it, known or not; empty when there is no file."""
        try:
            with self._path.open("rb") as file:
                raw = file.read(_MAX_BYTES + 1)
        except FileNotFoundError:
            return {}
        return _parsed(raw)

    def _entries_to_change(self) -> Mapping[str, object]:
        try:
            return self._entries()
        except _DamagedError:
            self._set_aside()
            return {}
        except _NewerError:
            raise SettingsNotStoredError("a newer version of the watchdog wrote the settings file") from None

    def _set_aside(self) -> Path:
        stamp = f"{_NAME}.corrupt-{self._clock.now()}"
        target = self._path.with_name(stamp)
        attempt = 0
        # Two damaged files in one second must not replace each other. The lock keeps the name free.
        while target.exists():
            attempt += 1
            target = self._path.with_name(f"{stamp}-{attempt}")
        self._path.rename(target)
        fsync_directory(self._path.parent)
        return target

    def _write(self, entries: Mapping[str, object]) -> None:
        self._file.sweep()
        self._file.swap_in(pydantic_core.to_json({"format": _FORMAT, "settings": dict(entries)}, indent=2) + b"\n")
        fsync_directory(self._path.parent)


@contextmanager
def _not_stored() -> Generator[None]:
    try:
        yield
    except OSError as exc:
        raise SettingsNotStoredError(exc.strerror or type(exc).__name__) from exc


def _parsed(raw: bytes) -> Mapping[str, object]:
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
    return cast("dict[str, object]", entries)


def _judged(entries: Mapping[str, object]) -> StoredSettings:
    values: dict[str, SettingValue] = {}
    ignored: list[str] = []
    for setting_id, stored in entries.items():
        # A tuple is a value checked a moment ago; the file itself only gives lists.
        value = list(cast("tuple[object, ...]", stored)) if isinstance(stored, tuple) else stored
        try:
            values[setting_id] = checked_value(setting_id, value)
        except UnknownSettingError, ValueRefusedError:
            ignored.append(setting_id)
    return StoredSettings(values=MappingProxyType(values), ignored=tuple(sorted(ignored)))
