"""The settings changed at run time, as the application reads and changes them."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from ..domain.changeable import SettingValue

__all__ = ["ReplacedFile", "SettingsProblem", "SettingsStore", "StoredSettings"]


class SettingsProblem(StrEnum):
    """Why nothing in the settings file holds."""

    #: It is not a settings file any version wrote.
    DAMAGED = "damaged"
    #: A newer version wrote it in a form this one does not know.
    NEWER = "newer"


def _nothing() -> Mapping[str, SettingValue]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class ReplacedFile:
    """A damaged settings file a new one took the place of.

    Attributes:
        moved_to: Where its bytes are kept.
        found_at: When it was found, in epoch seconds.
    """

    moved_to: Path
    found_at: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredSettings:
    """What was changed and not reset.

    Attributes:
        values: Each changed setting and its value.
        ignored: The ids in the file this version does not know, or whose value it refuses, in
            order. They stay in the file: a version that knows them may run again.
        problem: Why nothing in the file holds; ``None`` for a sound file, and for none.
        replaced: The damaged file this one took the place of, for as long as ``serve`` has not put
            it on record for the owner; ``None`` when there is none.
    """

    values: Mapping[str, SettingValue] = field(default_factory=_nothing)
    ignored: tuple[str, ...] = ()
    problem: SettingsProblem | None = None
    replaced: ReplacedFile | None = None


class SettingsStore(Protocol):
    """Keeps the changed settings; ``serve`` and the command line may use it at the same time."""

    def read(self) -> StoredSettings:
        """What is stored now, without waiting for a writer.

        Raises:
            OSError: The file is there and cannot be read, so what is stored is not known.
        """
        ...

    def change(
        self, setting_id: str, value: object, *, check: Callable[[StoredSettings], None] | None = None
    ) -> StoredSettings:
        """Store ``value`` for a setting, or forget its change when ``value`` is ``None``.

        Args:
            setting_id: The setting.
            value: What was asked for, of any type.
            check: Called with what is stored, while no other writer can change it; whatever it
                raises stops the change.

        Returns:
            What is stored after it.

        Raises:
            UnknownSettingError: No setting that can be changed has this id.
            ValueRefusedError: The setting does not accept the value.
            SettingsFromNewerVersionError: A newer version wrote the file, which stays as it is.
            SettingsNotStoredError: It could not be stored; the old value still holds.
            StateFileMissingError: ``serve`` never ran here.
            StateFileForeignOwnerError: This is not the user ``serve`` runs as.
            StateFileUnreadableError: This user cannot reach ``serve``'s files.
        """
        ...

    def set_aside_if_damaged(self) -> None:
        """Put an empty file in place of a damaged one, whose bytes are kept; a sound file stays.

        :attr:`StoredSettings.replaced` tells of it from then on, as it does after a change that
        met the damage first.
        """
        ...

    def forget_replaced(self, replaced: ReplacedFile) -> None:
        """Take ``replaced`` off the file: the owner is told of it from elsewhere now."""
        ...
