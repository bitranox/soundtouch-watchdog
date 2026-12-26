"""The settings changed at run time, as ``serve`` takes them up before its start message and before each pass.

A change is made by another thread (the status socket) or another process (the command line), so the
loop asks for it at the two moments nothing is under way. Whatever goes wrong here is a warning and
never an end: ``serve`` watches on with what it last had.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.findings import FindingKind
from ..domain.text import clip, describe_exception, strip_control_characters
from .settings_store import SettingsProblem, StoredSettings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ..domain.changeable import SettingValue
    from ..domain.wifi_report_due import ReportTime
    from .serve import ServeConfig
    from .settings_store import ReplacedFile, SettingsStore

__all__ = ["Refreshed", "RunSettings", "SettingsFeed"]

logger = logging.getLogger(__name__)

#: How many ids of the file one log line names, and how much of each; a known one is shorter.
_IDS_NAMED = 10
_ID_CHARS = 60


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
        replaced: The damaged settings file the owner is still to be told of; given at each look
            until :meth:`SettingsFeed.recorded` says it is on record.
    """

    settings: RunSettings | None = None
    replaced: ReplacedFile | None = None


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
        self._logged: ReplacedFile | None = None
        self._recorded: ReplacedFile | None = None

    def refresh(self) -> Refreshed:
        """Look at the stored changes once; never raises.

        Returns:
            What changed since the last look. A file that cannot be read changes nothing. A damaged
            one is replaced by an empty one, and the configuration holds again; so it does while a
            newer version's file is there.
        """
        warnings: list[str] = []
        settings: RunSettings | None = None
        replaced: ReplacedFile | None = None
        try:
            stored = self._read(warnings)
            if stored is not None:
                replaced = self._still_to_tell(stored.replaced, warnings)
                settings = self._built(stored)
        except Exception as exc:
            warnings.append(
                f"the changed settings could not be taken up; the last ones hold: {describe_exception(exc)}"
            )
        self._warn(warnings)
        return Refreshed(settings=settings, replaced=replaced)

    def recorded(self, replaced: ReplacedFile) -> None:
        """The owner's notice of ``replaced`` is on record, so it need not be told again; never raises."""
        self._recorded = replaced
        # What fails here is tried again, and warned about, at the next look.
        self._forget(replaced, [])

    def _read(self, warnings: list[str]) -> StoredSettings | None:
        try:
            stored = self._store.read()
            if stored.problem is SettingsProblem.DAMAGED:
                self._set_aside(warnings)
                # A change made in between is a sound file again, and holds.
                stored = self._store.read()
        except OSError as exc:
            warnings.append(f"the changed settings could not be read; the last ones hold: {describe_exception(exc)}")
            return None
        if stored.problem is SettingsProblem.NEWER:
            warnings.append("a newer version wrote the changed settings; the configuration holds instead of them")
        if stored.ignored:
            warnings.append(f"changed settings this version does not take are ignored: {_ids(stored.ignored)}")
        return stored

    def _set_aside(self, warnings: list[str]) -> None:
        try:
            self._store.set_aside_if_damaged()
        except Exception as exc:
            warnings.append(
                "the file with the changed settings is damaged and could not be moved aside; "
                f"the configuration holds: {describe_exception(exc)}"
            )

    def _still_to_tell(self, replaced: ReplacedFile | None, warnings: list[str]) -> ReplacedFile | None:
        if replaced is None:
            return None
        if replaced == self._recorded:
            self._forget(replaced, warnings)
            return None
        if replaced != self._logged:
            # On record at once, should the notice for the owner not be saved.
            logger.warning(
                "the file with the changed settings was damaged and was moved aside to %s; "
                "for every setting not changed since then the configuration holds",
                replaced.moved_to,
                extra={"settings_corrupt_moved_to": str(replaced.moved_to)},
            )
            self._logged = replaced
        return replaced

    def _forget(self, replaced: ReplacedFile, warnings: list[str]) -> None:
        try:
            self._store.forget_replaced(replaced)
        except Exception as exc:
            warnings.append(
                "the settings file still names the damaged one it replaced, which is on record already: "
                f"{describe_exception(exc)}"
            )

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
            both = {FindingKind.ACCOUNT_SHORT, FindingKind.SHORT} <= set(paused)
            logger.warning(
                "repair pauses for %s: no one notifier carries both its alert and the repair reports%s",
                ", ".join(paused),
                " (short is repaired only together with account-short)" if both else "",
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


def _ids(ids: tuple[str, ...]) -> str:
    # Whoever can write the file wrote these, so they reach the log short, few and on one line.
    named = ", ".join(clip(strip_control_characters(each), _ID_CHARS) for each in ids[:_IDS_NAMED])
    more = len(ids) - _IDS_NAMED
    return f"{named} and {more} more" if more > 0 else named
