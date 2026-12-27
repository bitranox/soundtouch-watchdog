"""Load and validate the ``[watchdog]`` settings once, the same way for every command.

Every command that talks to the site needs the same answer to "is the configuration usable", and
the same way of saying no: one ``Error:`` line per problem on stderr, one ok:false envelope on
stdout under ``--json``, and exit 78. Keeping that in one place is what stops ``serve`` from
accepting an empty service URL that ``check`` refuses. Each command also hands in its own checks
(:data:`RunCheck`): what it would refuse before it runs (no notifier, a state path it cannot use,
a host it cannot install on), so those are judged here too, and what it would report as
configuration once it ran (``self-check``'s state, :data:`ReportCheck`), which only an unanswered
lookup could otherwise hide. The one exception is a configuration whose only problem, at every
level checked here, the command's own checks included, is a resolver that could not answer now:
that exits 75, which a service manager restarts, since a later start may find the resolver up. A
command that never uses the looked-up host (:attr:`SettingsChecks.needs_lookup`) runs all the same.

Each problem of a refusal keeps its own kind in the envelope (``error.problems``): ``config`` for a
value to fix, :data:`~soundtouch_watchdog.application.self_check.LOOKUP_UNANSWERED` for the
unanswered lookup, and a :data:`ReportCheck`'s own (``state-missing``), so ``install-service`` can
read a fresh install's missing state file beside an unanswered lookup as the pair it is.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.watchdog import LOOKUP_UNAVAILABLE, SettingsTryAgainError
from soundtouch_watchdog.application.self_check import LOOKUP_UNANSWERED

from .config_load import rejection_problems
from .exit_codes import ExitCode
from .refusal import ERROR_KIND_INTERNAL, RefusalProblem, refuse, refuse_crash

if TYPE_CHECKING:
    import rich_click as click

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings

    from .context import CLIContext

__all__ = [
    "ERROR_KIND_CONFIG",
    "ERROR_KIND_INTERNAL",
    "ERROR_KIND_TEMPORARY",
    "SITE_CHECKS",
    "LoadedSettings",
    "ReportCheck",
    "RunCheck",
    "SettingsChecks",
    "load_settings",
    "refuse_startup_failure",
    "service_url_problems",
    "settings_or_exit",
]

#: The ``error.kind`` of an envelope for a configuration that cannot be used.
ERROR_KIND_CONFIG = "config"
#: The ``error.kind`` of an envelope for a configuration that could not be checked now.
ERROR_KIND_TEMPORARY = "temporary"

_NO_SERVICE_URL = "watchdog.service_url is not set (the AfterTouch service's base URL)."

#: A command's own check of settings every value of which passed: one line per problem it would
#: refuse them for before it runs (each exits 78), none when it can run. It runs whether or not
#: the one name lookup answered, so a problem it finds is never hidden behind a 75.
type RunCheck = Callable[["WatchdogSettings"], Sequence[str]]
#: A check of what the command reports itself, as configuration (exit 78), once it runs: one
#: problem with the kind its report would give it (``self-check``'s ``state-missing``) per finding.
type ReportCheck = Callable[["WatchdogSettings"], Sequence[RefusalProblem]]


def service_url_problems(settings: WatchdogSettings) -> tuple[str, ...]:
    """The :data:`RunCheck` of a command that talks to the site: an unset ``service_url``.

    ``test-alert`` and ``install-service`` leave it out: they never read the site.

    Args:
        settings: Settings every value of which passed.

    Returns:
        One line when ``watchdog.service_url`` is unset, else none.
    """
    return () if settings.service_url else (_NO_SERVICE_URL,)


@dataclass(frozen=True, slots=True)
class LoadedSettings:
    """What loading the settings gave.

    Attributes:
        settings: The settings, or None when they cannot be used.
        problems: One per reason they cannot be used, each with its kind and a line naming the key.
        retry_later: The only problem is a lookup the resolver could not answer now, so a later
            start may succeed.
    """

    settings: WatchdogSettings | None
    problems: tuple[RefusalProblem, ...] = ()
    retry_later: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsChecks:
    """A command's own checks of settings every value of which passed.

    Attributes:
        refused: What the command refuses before it runs (:data:`RunCheck`), run whether or not
            the name lookup answered.
        reported: What the command reports itself, as configuration (exit 78), once it runs
            (:data:`ReportCheck`: ``self-check``'s state, each problem with the kind its report
            would give it). Run only when the lookup did not answer, which would otherwise keep
            the command from running: what they find then makes the exit 78, named beside the
            lookup, not 75.
        needs_lookup: Whether an unanswered lookup keeps the command from running; False for one
            that never uses the host the speakers reach, which then runs without a word about it.
    """

    refused: Sequence[RunCheck] = (service_url_problems,)
    reported: Sequence[ReportCheck] = ()
    needs_lookup: bool = True


#: The checks of a command that talks to the site and reports nothing as configuration itself.
SITE_CHECKS = SettingsChecks()


def load_settings(cli_ctx: CLIContext, *, checks: SettingsChecks = SITE_CHECKS) -> LoadedSettings:
    """Parse the settings, or list every reason they cannot be used.

    Args:
        cli_ctx: The CLI state; a configuration the root could not load arrives as
            ``config_error``.
        checks: The command's own checks.

    Returns:
        The settings and no problems, or no settings and every problem with its kind.
    """
    if cli_ctx.config_error:
        return LoadedSettings(None, (RefusalProblem(ERROR_KIND_CONFIG, cli_ctx.config_error),))
    try:
        settings = cli_ctx.services.load_watchdog_settings(cli_ctx.config.as_dict())
    except ValidationError as exc:
        return LoadedSettings(None, _rejected(exc))
    except SettingsTryAgainError as exc:
        if checks.needs_lookup:
            return _unanswered(exc, checks=checks)
        settings = exc.settings
    problems = _problems(settings, checks=checks.refused)
    return LoadedSettings(None, problems) if problems else LoadedSettings(settings)


def _unanswered(exc: SettingsTryAgainError, *, checks: SettingsChecks) -> LoadedSettings:
    # Every value passed; the command's own checks run on them too before a later start is
    # asked for, so a problem they find is never hidden behind the unanswered lookup.
    problems = (*_problems(exc.settings, checks=checks.refused), *_reported(exc.settings, checks=checks.reported))
    return LoadedSettings(None, (*_rejected(exc.refusal), *problems), retry_later=not problems)


def _rejected(exc: ValidationError) -> tuple[RefusalProblem, ...]:
    """Each refused value as a ``config`` problem, an unanswered lookup as :data:`LOOKUP_UNANSWERED`."""
    lines = rejection_problems(exc, section="watchdog")
    errors = exc.errors(include_input=False, include_url=False)
    kinds = (LOOKUP_UNANSWERED if error["type"] == LOOKUP_UNAVAILABLE else ERROR_KIND_CONFIG for error in errors)
    return tuple(RefusalProblem(kind, line) for kind, line in zip(kinds, lines, strict=True))


def _problems(settings: WatchdogSettings, *, checks: Sequence[RunCheck]) -> tuple[RefusalProblem, ...]:
    """What the command's own checks refuse in settings every value of which passed: each a ``config`` problem."""
    return tuple(RefusalProblem(ERROR_KIND_CONFIG, problem) for check in checks for problem in check(settings))


def _reported(settings: WatchdogSettings, *, checks: Sequence[ReportCheck]) -> tuple[RefusalProblem, ...]:
    """What the command would report as configuration once it ran, each problem with its report's kind."""
    return tuple(problem for check in checks for problem in check(settings))


def refuse_startup_failure(ctx: click.Context, cli_ctx: CLIContext, *, command: str, as_json: bool) -> None:
    """Nothing, or refuse what the root met before this command's ``--json`` was parsed, with its code.

    Args:
        ctx: The command's click context.
        cli_ctx: The CLI state the root stored.
        command: The command name the envelope reports.
        as_json: Also print one ok:false envelope on stdout.
    """
    failure = cli_ctx.startup_failure
    if failure is not None:
        refuse(ctx, failure.message, kind=failure.kind, code=failure.code, as_json=as_json, command=command)


def settings_or_exit(
    ctx: click.Context,
    cli_ctx: CLIContext,
    *,
    command: str,
    as_json: bool,
    checks: SettingsChecks = SITE_CHECKS,
) -> WatchdogSettings:
    """Return usable settings, or report every problem and exit with :data:`ExitCode.CONFIG_ERROR`.

    A configuration whose only problem is a lookup the resolver could not answer now exits with
    :data:`ExitCode.TEMPORARY_FAILURE` instead, which a service manager restarts; ``checks`` are
    run first, so a problem one of them finds makes it 78, named beside the lookup.

    The refusal is :func:`~.refusal.refuse`'s: one ``Error:`` line per problem, the envelope under
    ``--json``, the exit through ``ctx.exit``.

    Args:
        ctx: The command's click context.
        cli_ctx: The CLI state.
        command: The command name the envelope reports.
        as_json: Also print one ok:false envelope on stdout.
        checks: The command's own checks (:class:`SettingsChecks`).

    Returns:
        The validated settings.
    """
    refuse_startup_failure(ctx, cli_ctx, command=command, as_json=as_json)
    try:
        loaded = load_settings(cli_ctx, checks=checks)
    except Exception as exc:
        # C1 decision 6: a failure of loading, or of a command's own check, that is not a refused
        # value is "could not tell" (2), reported like any other crash (its traceback under
        # --traceback), never borrowing 1 (findings) or 78 (a value to fix).
        refuse_crash(ctx, exc, command=command, as_json=as_json, show_traceback=cli_ctx.traceback)
    if loaded.settings is not None:
        return loaded.settings
    if loaded.retry_later:
        refuse(
            ctx,
            *loaded.problems,
            kind=ERROR_KIND_TEMPORARY,
            code=ExitCode.TEMPORARY_FAILURE,
            as_json=as_json,
            command=command,
        )
    refuse(ctx, *loaded.problems, kind=ERROR_KIND_CONFIG, code=ExitCode.CONFIG_ERROR, as_json=as_json, command=command)
