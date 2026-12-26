"""Whether ``serve`` makes the preset repairs the ``repair`` command is asked for, stored changes included.

A setting changed at run time can leave no one notifier with both a repair's alert and its report.
``serve`` then pauses that repair, and a repair the command made all the same would be judged by the
next pass and told to nobody.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.config.stored_settings import (
    LiveSettings,
    configured_values,
    live_settings,
    pausing_changes,
)
from soundtouch_watchdog.domain.findings import FindingKind

from .notifier_config import notifiers_or_problems

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.domain.changeable import SettingValue

    from .context import CLIContext
    from .watchdog_settings import RunCheck

__all__ = ["ServedRepair", "shown_value"]

#: The faults the command repairs, in one step.
_PRESET_KINDS = (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)


class ServedRepair:
    """The command's settings check: what the files refuse, else a preset repair a change has paused.

    Args:
        cli_ctx: The command's context, whose services open the changes and the notifiers.
        files: The checks of the files alone; what they refuse is said in their words only.
    """

    def __init__(self, cli_ctx: CLIContext, *, files: Sequence[RunCheck]) -> None:
        """Keep the collaborators; nothing is read yet."""
        self._cli_ctx = cli_ctx
        self._files = files

    def __call__(self, settings: WatchdogSettings) -> tuple[str, ...]:
        """One line per problem, or none; changes that cannot be read are for :meth:`live` to raise."""
        refused = tuple(problem for check in self._files for problem in check(settings))
        return refused or self.paused_now(settings)

    def live(self, settings: WatchdogSettings) -> tuple[LiveSettings, tuple[str, ...]]:
        """What ``serve`` runs on, and why it makes none of the command's repairs, if a change pauses one.

        A damaged file and a newer version's hold no change, so the files alone count, as for ``serve``.

        Raises:
            OSError: The changes are there and cannot be read. ``serve`` goes on with the ones it
                last read, so what it repairs is not known here.
        """
        notifiers, problems = notifiers_or_problems(self._cli_ctx, settings)
        if problems:
            # serve does not start with these, so there is nothing a change could have paused.
            return LiveSettings(settings=settings), ()
        names = tuple(notifier.name for notifier in notifiers)
        changes = self._cli_ctx.services.open_settings(settings).store.read().values
        live = live_settings(settings, changes, notifiers=names)
        kinds = tuple(kind for kind in _PRESET_KINDS if kind in live.paused_repairs)
        if not kinds:
            return live, ()
        behind = pausing_changes(settings, changes, notifiers=names, kinds=kinds)
        configured = configured_values(settings)
        return live, (
            _paused(kinds, {setting_id: (changes[setting_id], configured[setting_id]) for setting_id in behind}),
        )

    def paused_now(self, settings: WatchdogSettings) -> tuple[str, ...]:
        """Why a change pauses the command's repair at this moment; none while the changes cannot be read."""
        try:
            return self.live(settings)[1]
        except OSError:
            return ()


def _paused(kinds: Sequence[FindingKind], behind: Mapping[str, tuple[SettingValue, SettingValue]]) -> str:
    which = ", ".join(
        f"{setting_id} is {shown_value(value)} (the configuration says {shown_value(configured)})"
        for setting_id, (value, configured) in behind.items()
    )
    undo = " and ".join(f"`soundtouch-watchdog settings reset {setting_id}`" for setting_id in behind)
    return (
        f"the repair of {' and '.join(kinds)} is paused by a changed setting, not by the configuration files: {which}; "
        "no one notifier carries both its alert and the repair reports, so serve does not make it and nobody would be "
        "told of one that failed. While it is paused this command makes no preset repair. "
        f"`soundtouch-watchdog settings list` shows what was changed; undo it with {undo}"
    )


def shown_value(value: SettingValue) -> str:
    """A setting's value as the command line shows it and takes it.

    Examples:
        >>> shown_value(("short", "wedged")), shown_value(())
        ('short,wedged', '""')
    """
    return value if isinstance(value, str) else ",".join(value) or '""'
