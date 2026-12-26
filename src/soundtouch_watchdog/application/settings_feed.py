"""The settings changed at run time, as ``serve`` takes them up before its start message and before each pass.

A change is made by another thread (the status socket) or another process (the command line), so the
loop asks for it at the two moments nothing is under way. Whatever goes wrong here is a warning and
never an end: ``serve`` watches on with what it last had.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.text import describe_exception
from .settings_store import SettingsProblem, StoredSettings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from ..domain.changeable import SettingValue
    from ..domain.findings import FindingKind
    from ..domain.wifi_report_due import ReportTime
    from .serve import ServeConfig
    from .settings_store import SettingsStore

__all__ = ["Refreshed", "RunSettings", "SettingsFeed"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunSettings:
    """Everything the loop takes from the settings that a change at run time can alter.

    Attributes:
        config: What the loop and its passes run on.
        report_time: When the daily Wi-Fi report is due.
        paused_repairs: The kinds not repaired because nobody would hear of it.
    """

    config: ServeConfig
    report_time: ReportTime
    paused_repairs: tuple[FindingKind, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Refreshed:
    """What one look at the stored changes gave.

    Attributes:
        settings: What to run on from now on; ``None`` when nothing changed.
        moved_to: Where a damaged settings file was moved to just now; ``None`` when none was.
    """

    settings: RunSettings | None = None
    moved_to: Path | None = None


class SettingsFeed:
    """Tells the loop what to run on whenever the stored changes differ from the last time."""

    def __init__(self, store: SettingsStore, build: Callable[[Mapping[str, SettingValue]], RunSettings]) -> None:
        """Keep the collaborators; nothing is read yet.

        Args:
            store: Where the changes are stored.
            build: Makes what the loop runs on from the stored values.
        """
        self._store = store
        self._build = build
        # What the loop was built with: the configuration without any change.
        self._values: Mapping[str, SettingValue] = {}
        self._paused: tuple[FindingKind, ...] = ()
        self._warned: frozenset[str] = frozenset()

    def refresh(self) -> Refreshed:
        """Look at the stored changes once; never raises.

        Returns:
            What changed since the last look. A file that cannot be read changes nothing. A damaged
            one is moved aside, and the configuration holds again; so it does while a newer
            version's file is there.
        """
        warnings: list[str] = []
        settings: RunSettings | None = None
        moved_to: Path | None = None
        try:
            stored, moved_to = self._read(warnings)
            settings = None if stored is None else self._built(stored)
        except Exception as exc:
            warnings.append(
                f"the changed settings could not be taken up; the last ones hold: {describe_exception(exc)}"
            )
        self._warn(warnings)
        return Refreshed(settings=settings, moved_to=moved_to)

    def _read(self, warnings: list[str]) -> tuple[StoredSettings | None, Path | None]:
        moved_to: Path | None = None
        try:
            stored = self._store.read()
            if stored.problem is SettingsProblem.DAMAGED:
                moved_to = self._set_aside(warnings)
                # A change made in between is a sound file again, and holds.
                stored = self._store.read()
        except OSError as exc:
            warnings.append(f"the changed settings could not be read; the last ones hold: {describe_exception(exc)}")
            return None, moved_to
        if stored.problem is SettingsProblem.NEWER:
            warnings.append("a newer version wrote the changed settings; the configuration holds instead of them")
        if stored.ignored:
            warnings.append(f"changed settings this version does not take are ignored: {', '.join(stored.ignored)}")
        return stored, moved_to

    def _set_aside(self, warnings: list[str]) -> Path | None:
        try:
            moved_to = self._store.set_aside_if_damaged()
        except Exception as exc:
            warnings.append(
                "the file with the changed settings is damaged and could not be moved aside; "
                f"the configuration holds: {describe_exception(exc)}"
            )
            return None
        if moved_to is not None:
            # On record at once, should the notice for the owner not be saved.
            logger.warning(
                "the file with the changed settings was damaged and was moved aside to %s; the configuration holds",
                moved_to,
                extra={"settings_corrupt_moved_to": str(moved_to)},
            )
        return moved_to

    def _built(self, stored: StoredSettings) -> RunSettings | None:
        if stored.values == self._values:
            return None
        built = self._build(stored.values)
        self._values = stored.values
        logger.info(
            "settings changed at run time now hold for: %s",
            ", ".join(sorted(stored.values)) or "none, the configuration holds",
            extra={"settings_changed": sorted(stored.values)},
        )
        self._log_paused(built.paused_repairs)
        return built

    def _log_paused(self, paused: tuple[FindingKind, ...]) -> None:
        if paused:
            logger.warning(
                "repair pauses for %s: no one notifier carries both its alert and the repair reports",
                ", ".join(paused),
                extra={"repair_paused": [kind.value for kind in paused]},
            )
        elif self._paused:
            logger.info("repair goes on for %s", ", ".join(self._paused))
        self._paused = paused

    def _warn(self, warnings: list[str]) -> None:
        # Once for as long as it lasts: a look every few minutes would fill the log with one fault.
        for warning in warnings:
            if warning not in self._warned:
                logger.warning("%s", warning)
        self._warned = frozenset(warnings)
