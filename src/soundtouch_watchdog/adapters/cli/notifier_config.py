"""The notifiers the configuration makes, asked the same way by every command that alerts or checks.

``serve`` refuses to start without one, ``test-alert`` sends through each and ``self-check`` says
whether there is one: all three first need the ``[email]`` section parsed, and refuse a section
that cannot be parsed the same way (one ``Error:`` line per problem, an ok:false envelope under
``--json``, exit 78). Each asks :func:`notifier_problems` among its settings checks, so that
refusal is judged with the settings (and named beside an unanswered lookup), and
:func:`configured_notifiers_or_exit` afterwards for the notifiers themselves. Whether NO notifier
is an error stays each command's own decision; what is said then (:data:`NO_NOTIFIER`) names
configuration keys, so it lives here, beside the parse.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.watchdog import message_routing
from soundtouch_watchdog.adapters.email.config import describe_validation_error
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart

from .exit_codes import ExitCode
from .refusal import refuse
from .watchdog_settings import ERROR_KIND_CONFIG

if TYPE_CHECKING:
    import rich_click as click

    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
    from soundtouch_watchdog.application.ports import Notifier

    from .context import CLIContext

__all__ = [
    "ACCOUNT_SHORT_UNROUTED",
    "NO_NOTIFIER",
    "SENDS_NOTHING",
    "WEDGED_UNROUTED",
    "configured_notifiers_or_exit",
    "notifier_problems",
    "notifiers_or_problems",
    "unrouted_repair_problems",
]

#: Why ``serve`` would refuse to start; ``serve``, ``test-alert`` and ``self-check`` say the same.
NO_NOTIFIER = (
    "no notifier is configured: set [email] smtp_hosts, from_address and recipients, "
    "or watchdog.ntfy.topic (a watchdog that cannot alert must not run)"
)

#: Every message is switched off for every notifier: ``self-check`` says so, ``serve`` warns.
SENDS_NOTHING = (
    "every message is switched off for every configured notifier ([watchdog.messages.<notifier>]): "
    "serve would send nothing"
)

#: Why ``serve`` and ``self-check`` refuse an account repair whose alert or report reaches nobody.
ACCOUNT_SHORT_UNROUTED = (
    "repair.enabled with account-short in repair.kinds needs one configured notifier that carries both the "
    "account-short alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, account-short "
    "not in muted_kinds, and repairs on): no account is repaired without an alert, and whoever gets that alert "
    "must also be told of a repair that failed, so without both on one notifier a failed preset repair could go "
    "unreported"
)

#: Why ``serve`` and ``self-check`` refuse a short repair whose alert or report reaches nobody.
SHORT_UNROUTED = (
    "repair.enabled with short in repair.kinds needs one configured notifier that carries both the short "
    "alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, short not in muted_kinds, and "
    "repairs on): no button is stored without an alert, and whoever gets that alert must also be told of a "
    "store that failed, so without both on one notifier a failed preset store could go unreported"
)

#: Why ``serve`` and ``self-check`` refuse a wedge repair whose alert or report reaches nobody.
WEDGED_UNROUTED = (
    "repair.enabled with wedged in repair.kinds needs one configured notifier that carries both the wedged "
    "alert and the repair reports ([watchdog.messages.<notifier>]: alerts on, wedged not in muted_kinds, and "
    "repairs on): no speaker is pressed without an alert, and whoever gets that alert must also be told of a "
    "press that failed, so without both on one notifier a failed POWER press could go unreported"
)


def notifiers_or_problems(
    cli_ctx: CLIContext, settings: WatchdogSettings
) -> tuple[tuple[Notifier, ...], tuple[str, ...]]:
    """The configured notifiers (possibly none) and no problems, or none and every ``[email]`` problem.

    Args:
        cli_ctx: The CLI state.
        settings: The validated ``[watchdog]`` settings.

    Returns:
        The notifiers, email first, and no problems; or no notifiers and one line per problem,
        each naming the key as the config file spells it (``email.timeout``, never the model's
        ``smtp_timeout``).
    """
    try:
        email = cli_ctx.services.load_email_config_from_dict(cli_ctx.config.as_dict())
    except ValidationError as exc:
        return (), tuple(describe_validation_error(exc))
    return cli_ctx.services.configured_notifiers(email=email, settings=settings), ()


def notifier_problems(cli_ctx: CLIContext, settings: WatchdogSettings, *, required: bool) -> tuple[str, ...]:
    """A settings check (:data:`~.watchdog_settings.RunCheck`): what keeps the notifiers from being made.

    Args:
        cli_ctx: The CLI state.
        settings: The validated ``[watchdog]`` settings.
        required: The command refuses to run without a notifier (``serve``, ``test-alert``).

    Returns:
        Every ``[email]`` problem; else :data:`NO_NOTIFIER` when one is required and none is
        configured; else none.
    """
    notifiers, problems = notifiers_or_problems(cli_ctx, settings)
    if problems:
        return problems
    return (NO_NOTIFIER,) if required and not notifiers else ()


def unrouted_repair_problems(cli_ctx: CLIContext, settings: WatchdogSettings) -> tuple[str, ...]:
    """A settings check (:data:`~.watchdog_settings.RunCheck`): account repair on, no notifier with alert and report.

    The account repair acts only on a fault whose alert went out, so with ``account-short``
    routed to no configured notifier it would never run. What a repair that failed did is told by
    its report, so a notifier with the alert but its ``repairs`` switch off would never get that
    report. A repair that held is no reason: at ``on_error`` nobody is told of it. One notifier must
    therefore carry both; the alert on one notifier and the reports on another leaves the first
    one uninformed. A dry run is held to the same rule. No notifier at all is refused too:
    elsewhere it is only reported, here it starves the repair. What keeps the notifiers from
    being made is :func:`notifier_problems`' to say.

    Args:
        cli_ctx: The CLI state.
        settings: The validated ``[watchdog]`` settings.

    The wedge repair is held to the same rule for the ``wedged`` alert (:data:`WEDGED_UNROUTED`),
    and the short repair for the ``short`` alert (:data:`SHORT_UNROUTED`).

    Returns:
        :data:`ACCOUNT_SHORT_UNROUTED` when repair is on for ``account-short`` and no configured
        notifier carries both its alert and the repair reports, :data:`SHORT_UNROUTED` and
        :data:`WEDGED_UNROUTED` likewise for ``short`` and ``wedged``; else none.
    """
    repair = settings.repair
    listed = {
        FindingKind.ACCOUNT_SHORT: (repair.repairs_accounts, ACCOUNT_SHORT_UNROUTED),
        FindingKind.SHORT: (repair.repairs_shorts, SHORT_UNROUTED),
        FindingKind.WEDGED: (repair.repairs_wedges, WEDGED_UNROUTED),
    }
    if not any(on for on, _ in listed.values()):
        return ()
    notifiers, problems = notifiers_or_problems(cli_ctx, settings)
    if problems:
        return ()
    routing = message_routing(settings, notifiers=tuple(notifier.name for notifier in notifiers))
    switches = tuple(routing.by_notifier.values())
    return tuple(
        problem
        for kind, (on, problem) in listed.items()
        if on and not any(s.carries_alert(kind) and s.carries(MessagePart.REPAIRS) for s in switches)
    )


def configured_notifiers_or_exit(
    ctx: click.Context, cli_ctx: CLIContext, settings: WatchdogSettings, *, command: str, as_json: bool
) -> tuple[Notifier, ...]:
    """The configured notifiers (possibly none), or every ``[email]`` problem reported and exit 78.

    Args:
        ctx: The command's click context.
        cli_ctx: The CLI state.
        settings: The validated ``[watchdog]`` settings.
        command: The command name the envelope reports.
        as_json: Also print one ok:false envelope on stdout.

    Returns:
        The notifiers, email first; empty when the configuration makes none.
    """
    notifiers, problems = notifiers_or_problems(cli_ctx, settings)
    if problems:
        refuse(ctx, *problems, kind=ERROR_KIND_CONFIG, code=ExitCode.CONFIG_ERROR, as_json=as_json, command=command)
    return notifiers
