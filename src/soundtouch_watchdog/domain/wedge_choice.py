"""Choosing the one speaker a pass may press POWER on, or why it presses none.

Pure. A pass presses at most one speaker, and only for a ``wedged`` fault the alert policy
confirms on this pass (:func:`~.repair_choice.confirmed_problem`, the fold's own decision: the
streak threshold and the confirm hold) or the looks between the passes found stuck
(:mod:`.wedge_watch`; the alert's cooldown still holds such a press back), outside the site
latch, its account's preset repair and its own window
(:meth:`~.account_repair.AccountRepairs.press_problem`), on a speaker this pass read.
Whether it is pressed is decided later, by two reads right before the key
(:mod:`~soundtouch_watchdog.application.wedge_repair`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .account_view import account_of, account_readings
from .findings import FindingKind
from .repair_choice import confirmed_problem
from .repair_types import Refusal, RefusalReason

if TYPE_CHECKING:
    from .account_view import RepairInputs
    from .findings import Finding
    from .policy import AlertPolicy
    from .readings import DeviceRef
    from .wedge_repair import WedgePolicy

__all__ = ["PressChoice", "PressPlan", "choose_press"]


@dataclass(frozen=True, slots=True)
class PressPlan:
    """The speaker to press, as this pass read it.

    Attributes:
        device: The speaker, at the address it answered on this pass.
        account: Its account; ``None`` when it reports none and has no last-known-good.
    """

    device: DeviceRef
    account: str | None


@dataclass(frozen=True, slots=True)
class PressChoice:
    """The pass's press, and every ``wedged`` finding that was not planned.

    Attributes:
        plan: The one press to attempt; ``None`` when none may be made.
        refused: Every ``wedged`` finding not planned, and why, in subject order; they go into the
            pass's log line, never into a message of their own.
    """

    plan: PressPlan | None
    refused: tuple[Refusal, ...]


def choose_press(inputs: RepairInputs, *, policy: WedgePolicy, alerts: AlertPolicy) -> PressChoice:
    """Choose at most one speaker to press on this pass.

    Each ``wedged`` finding is judged in subject order, the checks refusing in this order: the
    wedge repair switched off (``DISABLED``); the site latch, the account's preset repair and the
    speaker's own hold and window (``LATCHED``, ``IN_WINDOW``, ``HELD_UNTIL_RELEASED``,
    ``REPORT_OWED``); a key the fold does not confirm on this pass (``IN_COOLDOWN``, and for a
    speaker not in ``inputs.stuck`` ``NOT_CONFIRMED``); the speaker not answering
    this pass (``NOT_ANSWERING``). Once one is planned, every later one is refused ``ONE_PER_PASS``.

    Args:
        inputs: What the pass knows.
        policy: What the owner switched on for the wedge repair.
        alerts: The alert policy the fold confirms by.

    Returns:
        The plan, if any, and every refusal.
    """
    plan: PressPlan | None = None
    refused: list[Refusal] = []
    for finding in sorted((f for f in inputs.findings if f.kind is FindingKind.WEDGED), key=_subject):
        if plan is not None:
            detail = f"one repair per pass: {plan.device.name} is pressed on this one"
            refused.append(Refusal(RefusalReason.ONE_PER_PASS, finding.subject, detail))
            continue
        chosen = _choose(finding, inputs, policy=policy, alerts=alerts)
        if isinstance(chosen, Refusal):
            refused.append(chosen)
        else:
            plan = chosen
    return PressChoice(plan=plan, refused=tuple(refused))


def _subject(finding: Finding) -> str:
    return finding.subject


def _choose(finding: Finding, inputs: RepairInputs, *, policy: WedgePolicy, alerts: AlertPolicy) -> PressPlan | Refusal:
    if not policy.enabled:
        return Refusal(RefusalReason.DISABLED, finding.subject, "wedge repair is switched off")
    account = account_of(finding.subject, inputs.site, inputs.watch)
    held = inputs.repairs.press_problem(finding.subject, account, now=inputs.now, policy=policy)
    if held is not None:
        return held
    unconfirmed = confirmed_problem(finding, inputs, alerts=alerts)
    if unconfirmed is not None and not (
        unconfirmed.reason is RefusalReason.NOT_CONFIRMED and finding.subject in inputs.stuck
    ):
        return unconfirmed
    reading = account_readings(inputs.site).get(finding.subject)
    if reading is None or not reading.reachable:
        return Refusal(RefusalReason.NOT_ANSWERING, finding.subject, "the speaker was not read this pass")
    return PressPlan(device=reading.device, account=account)
