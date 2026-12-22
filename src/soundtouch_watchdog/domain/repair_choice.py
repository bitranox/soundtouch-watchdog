"""Choosing the one preset repair a pass may make, or why it makes none.

Pure. A pass repairs at most one account, an ``account-short`` adopt or a ``short`` store, and only
a fault that the alert policy confirms on this pass (the same decision as the fold's,
:func:`~.policy.is_confirmed`), outside the account's window and the site latch, whose account was
read whole since the fault (:func:`~.account_view.observe_accounts`) and whose every slot to write
has been faulty for a confirm hold of its own. Planning itself is :func:`~.repair.plan_repair` and
:func:`~.short_repair.plan_short`. The quiet period is judged later, on the precondition re-read
right before the first write; here the account's view is only copied into the plan.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC
from typing import TYPE_CHECKING

from .account_view import account_devices, account_of, account_readings, short_slots, thin_in_service
from .baseline import shortened_account
from .digest import shown_not_before
from .findings import FindingKind
from .policy import cooldown_ends_at, is_confirmed
from .repair import RepairEvidence, RepairPlan, judgeable, plan_repair
from .repair_types import Refusal, RefusalReason
from .short_repair import plan_short
from .watch import AlertKey

if TYPE_CHECKING:
    from .account_repair import AccountRepairPolicy
    from .account_view import RepairInputs
    from .findings import Finding
    from .policy import AlertPolicy
    from .readings import SpeakerReading
    from .repair_types import AccountView
    from .watch import Baseline

__all__ = ["RepairChoice", "choose_repair", "confirmed_problem", "judged_in_order", "refusal_of"]


@dataclass(frozen=True, slots=True)
class RepairChoice:
    """The pass's account repair, and every repairable finding that was not planned.

    Attributes:
        plan: The one repair to attempt; ``None`` when none may be made.
        refused: Every ``account-short`` finding not planned, and why, in subject order, then every
            ``short`` one the same way; they go into the pass's log line, never into a message of
            their own.
    """

    plan: RepairPlan | None
    refused: tuple[Refusal, ...]


def choose_repair(
    inputs: RepairInputs,
    *,
    policy: AccountRepairPolicy,
    alerts: AlertPolicy,
    ending_width: int,
    only_account: str | None = None,
) -> RepairChoice:
    """Choose at most one preset repair for this pass.

    Each ``account-short`` finding is judged in subject order, then, while ``short`` is listed in
    the kinds, each ``short`` finding the same way: an account's copy is put right before any
    speaker's button is stored. The checks refuse in this order:
    repair switched off or no speaker-reachable service set (``DISABLED``); no account known for
    the speaker (``NO_ACCOUNT``); the site latch (``LATCHED``) and the account's window
    (``IN_WINDOW``); a key the fold does not confirm on this pass, because the fault came back inside
    the alert cooldown (``IN_COOLDOWN``, naming when it ends: :func:`~.policy.cooldown_ends_at`) or
    for any other reason (``NOT_CONFIRMED``); an account not read whole since the fault
    (``NOT_QUIET``); a slot to write (thin in the copy, or short on the speaker) that has not been
    faulty for ``alerts.confirm_hold_s``, or that
    the view has no time for (``SLOT_NOT_CONFIRMED``, which refuses the whole plan: a young slot
    beside an old one is the moment a person may be editing); the speaker not read this pass
    (``NOT_ANSWERING``); then :func:`~.repair.plan_repair` or :func:`~.short_repair.plan_short`.
    Once one finding is planned, every later one is refused ``ONE_PER_PASS``, naming the planned
    account by its ending (``ending_width``), as every message does. A ``short`` finding's refusal
    names ``short`` as its kind.

    Args:
        inputs: What the pass knows, with the account views as :func:`~.account_view.observe_accounts`
            left them.
        policy: What the owner switched on for the account repair.
        alerts: The alert policy the fold confirms by.
        ending_width: How many last characters of an account id a refusal shows: the pass's one
            width for every account it names.
        only_account: Judge only this account's findings (the ``repair`` command).

    Returns:
        The plan, if any, and every refusal.
    """
    plan: RepairPlan | None = None
    refused: list[Refusal] = []
    for finding in judged_in_order(inputs.findings, policy):
        account = account_of(finding.subject, inputs.site, inputs.watch)
        if only_account is not None and account != only_account:
            continue
        if plan is not None:
            shown = shortened_account(plan.account, width=ending_width)
            detail = f"one repair per pass: account {shown} is repaired on this one"
            refused.append(refusal_of(finding, Refusal(RefusalReason.ONE_PER_PASS, finding.subject, detail)))
            continue
        chosen = _choose(finding, account, inputs, policy=policy, alerts=alerts)
        if isinstance(chosen, Refusal):
            refused.append(refusal_of(finding, chosen))
        else:
            plan = chosen
    return RepairChoice(plan=plan, refused=tuple(refused))


def judged_in_order(findings: tuple[Finding, ...], policy: AccountRepairPolicy) -> tuple[Finding, ...]:
    """Every finding the account step judges, in the order it judges them.

    Each kind of :attr:`~.account_repair.AccountRepairPolicy.judged_kinds` in turn, by subject: a
    short finding only while short is listed, since on a site that repairs account-short alone every
    short finding would otherwise add a kind-not-enabled refusal to each pass's log. The choice and
    the pass's one-per-pass refusals both judge in this order.

    Args:
        findings: The pass's findings, of any kind.
        policy: What the owner switched on for the account repair.

    Returns:
        The findings of the judged kinds, account-short ones first.
    """
    return tuple(
        f for kind in policy.judged_kinds for f in sorted((f for f in findings if f.kind is kind), key=_subject)
    )


def refusal_of(finding: Finding, refusal: Refusal) -> Refusal:
    """``refusal`` as ``finding``'s own: a short finding's refusal names ``short`` as its kind.

    Args:
        finding: The finding refused.
        refusal: Why, as the step refused it.

    Returns:
        The refusal, its kind set for a short finding.
    """
    return replace(refusal, kind=FindingKind.SHORT) if finding.kind is FindingKind.SHORT else refusal


def _subject(finding: Finding) -> str:
    return finding.subject


def _choose(
    finding: Finding, account: str | None, inputs: RepairInputs, *, policy: AccountRepairPolicy, alerts: AlertPolicy
) -> RepairPlan | Refusal:
    settings = policy.plan
    if not policy.enabled or settings is None:
        return Refusal(RefusalReason.DISABLED, finding.subject, "account repair is switched off")
    if account is None:
        detail = "the speaker reports no account and has no last-known-good"
        return Refusal(RefusalReason.NO_ACCOUNT, finding.subject, detail)
    ready = _ready(finding, account, inputs, policy=policy, alerts=alerts)
    if isinstance(ready, Refusal):
        return ready
    baseline = inputs.watch.baselines.get(finding.subject)
    evidence = _evidence(account, ready.view, inputs)
    if finding.kind is FindingKind.SHORT:
        return plan_short(finding, ready.reading, baseline, evidence=evidence, settings=settings)
    return plan_repair(finding, ready.reading, baseline, evidence=evidence, settings=settings)


@dataclass(frozen=True, slots=True)
class _Ready:
    """What planning needs once every check before it passed: the account's view and the target's reading."""

    view: AccountView
    reading: SpeakerReading


def _ready(
    finding: Finding, account: str, inputs: RepairInputs, *, policy: AccountRepairPolicy, alerts: AlertPolicy
) -> _Ready | Refusal:
    window = inputs.repairs.window_problem(finding, account, now=inputs.now, policy=policy)
    if window is not None:
        return window
    unconfirmed = confirmed_problem(finding, inputs, alerts=alerts)
    if unconfirmed is not None:
        return unconfirmed
    view = inputs.repairs.views.get(account)
    if view is None:
        return _not_read_whole(finding, account, inputs)
    reading = account_readings(inputs.site).get(finding.subject)
    if reading is None:
        return Refusal(RefusalReason.NOT_ANSWERING, finding.subject, "the speaker was not read this pass")
    slots = _faulty(finding, reading, inputs.watch.baselines.get(finding.subject))
    young = _slot_problem(finding, slots, view, now=inputs.now, hold_s=alerts.confirm_hold_s)
    return _Ready(view=view, reading=reading) if young is None else young


def _faulty(finding: Finding, reading: SpeakerReading, baseline: Baseline | None) -> tuple[int, ...]:
    # The slots the repair of this kind would write, which the view times alike.
    if finding.kind is FindingKind.SHORT:
        return short_slots(reading.resolved(), baseline)
    return thin_in_service(reading)


def _not_read_whole(finding: Finding, account: str, inputs: RepairInputs) -> Refusal:
    # Which speakers kept the account from being read whole: the owner can look at those.
    readings = account_readings(inputs.site)
    devices = account_devices(account, inputs.site, inputs.watch)
    unread = sorted(device.name for device in devices if not judgeable(device, readings.get(device.device_id)))
    named = f" ({', '.join(unread)} not read well enough to judge)" if unread else ""
    return Refusal(RefusalReason.NOT_QUIET, finding.subject, f"the account was not read whole since the fault{named}")


def confirmed_problem(finding: Finding, inputs: RepairInputs, *, alerts: AlertPolicy) -> Refusal | None:
    """Why ``finding`` is not one a repair may act on now: the fold does not confirm its key on this pass.

    Args:
        finding: The repairable finding.
        inputs: What the pass knows; its streaks decide.
        alerts: The alert policy the fold confirms by.

    Returns:
        ``IN_COOLDOWN`` (naming when the cooldown ends) or ``NOT_CONFIRMED``; ``None`` when confirmed.
    """
    prior = inputs.watch.keys.get(AlertKey.of(finding))
    if is_confirmed(prior, finding, now=inputs.now, policy=alerts):
        return None
    ends_at = cooldown_ends_at(prior, finding, now=inputs.now, policy=alerts)
    if ends_at is None:
        return Refusal(RefusalReason.NOT_CONFIRMED, finding.subject, "the fault is not confirmed yet")
    # UTC, named as such: the refusal goes into the pass's log line, which carries no zone of its
    # own, and the seconds still to wait say it to the second as the other refusals do.
    detail = (
        f"the fault came back inside the alert cooldown, which ends at {shown_not_before(ends_at, UTC)} "
        f"(in {ends_at - inputs.now} s); a repair can come one confirm hold ({alerts.confirm_hold_s} s) after that"
    )
    return Refusal(RefusalReason.IN_COOLDOWN, finding.subject, detail)


def _slot_problem(
    finding: Finding, slots: tuple[int, ...], view: AccountView, *, now: int, hold_s: int
) -> Refusal | None:
    since = view.slot_since(finding.subject)
    young = tuple(slot for slot in slots if slot not in since or now - since[slot] < hold_s)
    if not young:
        return None
    detail = f"button(s) {', '.join(str(slot) for slot in young)} faulty for less than {hold_s} s"
    return Refusal(RefusalReason.SLOT_NOT_CONFIRMED, finding.subject, detail)


def _evidence(account: str, view: AccountView, inputs: RepairInputs) -> RepairEvidence:
    readings = account_readings(inputs.site)
    devices = account_devices(account, inputs.site, inputs.watch)
    return RepairEvidence(
        account_devices=devices,
        account_readings={d.device_id: readings[d.device_id] for d in devices if d.device_id in readings},
        quiet_view=view,
        registry=inputs.site.service.registry,
        presence=inputs.repairs.presence,
    )
