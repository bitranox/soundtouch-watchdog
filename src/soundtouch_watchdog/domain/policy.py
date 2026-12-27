"""The alert policy: fold one pass into every key's streak, and say what is due to send.

A single bad reading is not a fault: a speaker asleep, still booting or on flaky WiFi produces
one. What is worth waking somebody for is a STREAK of passes, counted per :class:`.AlertKey` so
that two faults never add up to an alert neither earned. One pass does one of three things to a
key:

* the pass FOUND it: the streak grows, and at the kind's threshold an alert falls due;
* it was absent and the pass OBSERVED it (:meth:`.Observed.covers`): the fault is gone. A key that
  alerted owes one recovery; one that never alerted is dropped, unless an earlier alert's
  cooldown still runs, which it then keeps;
* it was absent and NOT observed: nothing was learned, and the key is held exactly as it was. A
  fault reported two ways, or interrupted by a speaker that did not answer, keeps its evidence.

A due alert is first HELD for ``confirm_hold_s`` and sent only if a later pass still finds the
fault; a speaker that is back by then is never reported. Once an alert has fallen due it is OWED
(:attr:`.KeyState.due_at`) until a notifier takes it: a fault that clears before that, because a
notifier failed or the hourly floor (:mod:`.floor`) held the message back, is still told, its
alert and its recovery in one message. The held keys are named
(:attr:`Folded.pending`) so the loop can run the kind of pass that sees them, and such a recheck
is folded with :func:`confirm`, which moves only the held keys: the thresholds are counted in
regular passes. The fold never books anything as sent: :func:`record_delivery` records what a
notifier actually delivered, so a message nobody received neither starts the cooldown nor
settles a recovery, and stays due on the next pass of either kind.

Delivery happens outside the state lock, so ``accept`` may change the keys between the pass's
save and the delivery record. :func:`record_delivery` therefore takes the keys as they are loaded
under the lock at record time and applies only the delivery marks, and only to keys still there:
a key retired meanwhile stays retired, and every edit made meanwhile is kept.

The cooldown spans episodes, as in the owner's alarm module this ports: after its recovery went
out a key stays, quiet, until the cooldown of its last alert is over, so a fault that keeps
clearing and returning sends one alert per cooldown, and a suppressed episode owes no recovery.

``unreachable`` is keyed per speaker, or once for the whole site (:class:`UnreachableScope`), as
the owner's preset guard keys it: one streak that every pass with at least one unreachable speaker
grows, whichever speaker that is, one alert naming every speaker unreachable in the pass that
sends it, and one cooldown for all of them. Its key clears on a pass that read every expected
speaker and found none unreachable (:attr:`.Observed.all_speakers_read`). The keys of the scope not
configured are dropped as they are met, owing nothing: they were counted by a rule no longer in
force, and a recovery from them would say a speaker answers again that may still be away.

A speaker whose Wi-Fi link drops is soon unreachable as well. Its ``wifi-link`` alert says why, so while
that alert stands (delivered, or owed) and the pass still finds the link bad
(:attr:`.Observed.bad_links`), the speaker is COVERED and its ``unreachable`` alert waits. Only a link
found bad in this very pass covers: a sampler that stopped, or an hour with too many gaps, would
otherwise keep a dead speaker quiet for ever. An ``unreachable`` alert owed before stays owed.

* With a key per speaker, the key counts on while its alert waits, so a speaker that still does not
  answer once its link is good is told of on that same pass.
* With one key for the site, a pass in which only covered speakers are away does not count, and the
  alert does not name them. The count is the site's, not a speaker's: passes counted before the cover,
  and a key that was told or owed before it, stand, so another speaker can be told of on its first
  missed pass, as it can without any cover.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from .findings import SITE_SUBJECT, Finding, FindingKind
from .watch import AlertKey, KeyState

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from .observe import Observed

__all__ = [
    "AlertPolicy",
    "Folded",
    "UnreachableScope",
    "confirm",
    "cooldown_ends_at",
    "fold",
    "is_confirmed",
    "mark_delivered",
    "record_delivery",
    "withheld",
]

#: What a person calls the subject of the site-wide ``unreachable`` key, in its alert and recovery.
_SITE_SPEAKERS = "Speakers"


class UnreachableScope(StrEnum):
    """What one ``unreachable`` streak, alert and cooldown belong to.

    Attributes:
        SPEAKER: Each speaker has its own.
        SITE: The site has one: every unreachable speaker counts towards it.
    """

    SPEAKER = "speaker"
    SITE = "site"


@dataclass(frozen=True, slots=True)
class AlertPolicy:
    """How many passes make an alert, and how often one may be sent.

    Attributes:
        thresholds: Consecutive finding passes that make each kind's alert due; one per kind.
            ``notifier-failing``'s counts failed deliveries in a row instead, and is applied where
            its findings are made (:func:`~soundtouch_watchdog.domain.notify.notifier_findings`),
            not again by the fold (:attr:`.FindingKind.counted_in_passes`). The policy keeps its
            own read-only copy.
        cooldown_s: Seconds after a delivered alert before the key may alert again, whether the
            fault stood throughout or cleared and came back.
        confirm_hold_s: Seconds a due alert is held before a pass may confirm it; 0 sends at once.
        unreachable_scope: Whether ``unreachable`` is keyed per speaker or once for the site.
        unrouted: The alerting kinds no notifier carries: they are counted but never made due.
        link_masks: Whether a standing ``wifi-link`` alert holds the same speaker's ``unreachable``
            alert back. Off where a notifier would be told of neither.

    Raises:
        ValueError: A kind has no threshold, a threshold is below 1, or a duration is negative.
    """

    thresholds: Mapping[FindingKind, int]
    cooldown_s: int
    confirm_hold_s: int
    unreachable_scope: UnreachableScope
    unrouted: frozenset[FindingKind] = frozenset()
    link_masks: bool = True

    def __post_init__(self) -> None:
        """Refuse a policy that would leave a kind unalerted or alert on nothing."""
        missing = [kind.value for kind in FindingKind if kind not in self.thresholds]
        if missing:
            raise ValueError(f"no alert threshold for: {', '.join(missing)}")
        low = sorted(kind.value for kind, passes in self.thresholds.items() if passes < 1)
        if low:
            raise ValueError(f"an alert threshold must be at least 1 pass: {', '.join(low)}")
        if self.cooldown_s < 0 or self.confirm_hold_s < 0:
            raise ValueError("the cooldown and the confirm hold must not be negative")
        # Frozen means frozen: a caller editing its dict afterwards must not unset a kind.
        object.__setattr__(self, "thresholds", MappingProxyType(dict(self.thresholds)))


@dataclass(frozen=True, slots=True)
class Folded:
    """One pass folded in.

    Attributes:
        keys: Every key firing, held, pending confirmation, owed a recovery, or recovered inside
            its cooldown.
        alerts: Keys whose alert is due now, in key order.
        recoveries: Keys whose recovery is due now, in key order.
        pending: Keys whose due alert is held for confirmation, in key order; the loop reads
            their kinds to choose the pass that can see them.
        recheck_at: When the earliest held alert may be confirmed; ``None`` when no hold ends
            in the future.
    """

    keys: Mapping[AlertKey, KeyState]
    alerts: tuple[AlertKey, ...]
    recoveries: tuple[AlertKey, ...]
    pending: tuple[AlertKey, ...]
    recheck_at: int | None


@dataclass(frozen=True, slots=True)
class _Pass:
    observed: Observed
    now: int
    policy: AlertPolicy


@dataclass(frozen=True, slots=True)
class _Start:
    """The keys a pass starts from, and which of them it moves (``None``: every one)."""

    keys: Mapping[AlertKey, KeyState]
    moving: frozenset[AlertKey] | None


def fold(
    keys: Mapping[AlertKey, KeyState],
    findings: Iterable[Finding],
    observed: Observed,
    *,
    now: int,
    policy: AlertPolicy,
) -> Folded:
    """Fold one regular pass's findings into the keys, and say what is due to send.

    Args:
        keys: The keys as the previous pass left them (after its deliveries were marked).
        findings: What this pass found. Several findings for one key count once.
        observed: What this pass could speak for; decides only what an ABSENT finding means.
        now: Epoch seconds of this pass.
        policy: Thresholds, cooldown and confirm hold.

    Returns:
        The new keys and what is due. Nothing is booked as sent; see :func:`record_delivery`.

    Examples:
        >>> from soundtouch_watchdog.domain.findings import Finding
        >>> from soundtouch_watchdog.domain.observe import Observed
        >>> policy = AlertPolicy(
        ...     thresholds=dict.fromkeys(FindingKind, 1),
        ...     cooldown_s=3600,
        ...     confirm_hold_s=0,
        ...     unreachable_scope=UnreachableScope.SPEAKER,
        ... )
        >>> seen = Observed(
        ...     speakers={}, device_list=True, registry=True, registry_read=True,
        ...     stations=frozenset(), pinned=None, all_speakers_read=False,
        ... )
        >>> down = Finding(FindingKind.SERVICE_DOWN, "service", "AfterTouch service", "refused")
        >>> folded = fold({}, [down], seen, now=100, policy=policy)
        >>> [key.kind.value for key in folded.alerts]
        ['service-down']
    """
    return _fold(keys, findings, _Pass(observed, now, policy), moving=None)


def confirm(
    keys: Mapping[AlertKey, KeyState],
    findings: Iterable[Finding],
    observed: Observed,
    *,
    now: int,
    policy: AlertPolicy,
) -> Folded:
    """Fold a recheck pass: only the keys waiting on a confirm hold move.

    Every other key is carried over exactly, and a finding for it is left to the next regular
    pass, because thresholds are counted in regular passes: a recheck counting for every key would
    shorten each of them by one pass per hold.

    Args:
        keys: The keys as the previous pass left them.
        findings: What the recheck found.
        observed: What the recheck could speak for.
        now: Epoch seconds of the recheck.
        policy: Thresholds, cooldown and confirm hold.

    Returns:
        The new keys and what is due, as :func:`fold` returns them.
    """
    held = frozenset(key for key, state in keys.items() if state.confirm_at is not None)
    return _fold(keys, findings, _Pass(observed, now, policy), moving=held)


def record_delivery(
    keys: Mapping[AlertKey, KeyState],
    folded: Folded,
    *,
    alerts: Iterable[AlertKey],
    recoveries: Iterable[AlertKey],
    now: int,
) -> Mapping[AlertKey, KeyState]:
    """Record what a notifier delivered of what ``folded`` made due, over the keys as they are now.

    ``keys`` is the state loaded under the lock taken again for the record, not the pass's own
    copy: a key no longer there (retired by ``accept`` meanwhile) stays retired, and every other
    change made since the pass is kept. Only the delivery marks are applied, and only to a key
    ``folded`` made due: a delivered alert starts the cooldown and arms the recovery, a delivered
    recovery settles the key. Booking a key that was never due would start a cooldown, or owe a
    recovery, for a message that was never due. What was due but not delivered stays due.

    Args:
        keys: The keys as loaded when the delivery is recorded.
        folded: The fold whose due messages were sent.
        alerts: The alerts that were delivered.
        recoveries: The recoveries that were delivered.
        now: Epoch seconds of the delivery.

    Returns:
        ``keys`` with the deliveries recorded.

    Examples:
        >>> quiet = Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None)
        >>> record_delivery({}, quiet, alerts=(), recoveries=(), now=100)
        {}
    """
    marked = dict(keys)
    for key in set(alerts) & set(folded.alerts) & marked.keys():
        marked[key] = replace(marked[key], alerted=True, last_alert_at=now, confirm_at=None, due_at=None)
    for key in set(recoveries) & set(folded.recoveries) & marked.keys():
        marked[key] = replace(marked[key], streak=0, alerted=False, confirm_at=None, cleared_at=None)
    return marked


def mark_delivered(
    folded: Folded, *, alerts: Iterable[AlertKey], recoveries: Iterable[AlertKey], now: int
) -> Mapping[AlertKey, KeyState]:
    """Record a delivery over the fold's own keys: :func:`record_delivery` with ``folded.keys``.

    Right only where nothing can have changed the keys since the fold (a replay, a test). The
    serve loop records over the keys it loads again under the lock, with :func:`record_delivery`.

    Args:
        folded: The fold whose due messages were sent.
        alerts: The alerts that were delivered.
        recoveries: The recoveries that were delivered.
        now: Epoch seconds of the delivery.

    Returns:
        The fold's keys with the deliveries recorded.
    """
    return record_delivery(folded.keys, folded, alerts=alerts, recoveries=recoveries, now=now)


def _fold(
    keys: Mapping[AlertKey, KeyState], findings: Iterable[Finding], this: _Pass, *, moving: frozenset[AlertKey] | None
) -> Folded:
    start, seen = _Start(keys, moving), list(findings)
    return _uncovered(_folded(start, seen, this), seen, this, start)


def _folded(start: _Start, findings: Iterable[Finding], this: _Pass) -> Folded:
    scope, moving = this.policy.unreachable_scope, start.moving
    keys = {key: state for key, state in start.keys.items() if _in_scope(key, scope)}
    found: dict[AlertKey, Finding] = {}
    for finding in _scoped(findings, scope):
        found.setdefault(AlertKey.of(finding), finding)
    folded: dict[AlertKey, KeyState] = {}
    alerts: list[AlertKey] = []
    for key in sorted(keys.keys() | found.keys()):
        if moving is not None and key not in moving:
            if key in keys:
                folded[key] = keys[key]
            continue
        state, due = _step(key, keys.get(key), found.get(key), this)
        if state is not None:
            folded[key] = _owed(state, key.kind, due=due, this=this)
        if due:
            alerts.append(key)
    # A first alert no notifier took yet stays due whatever its fault does meanwhile.
    alerts += [key for key, state in folded.items() if key not in alerts and state.due_at is not None]
    alerts.sort()
    pending = tuple(k for k, s in folded.items() if s.confirm_at is not None and k not in alerts)
    return Folded(
        keys=folded,
        alerts=tuple(alerts),
        recoveries=tuple(key for key, state in folded.items() if state.cleared_at is not None),
        pending=pending,
        recheck_at=min((c for k in pending if (c := folded[k].confirm_at) is not None and c > this.now), default=None),
    )


def withheld(folded: Folded, held: Collection[AlertKey], *, prior: Mapping[AlertKey, KeyState]) -> Folded:
    """``folded`` with the due alerts of ``held`` put off to a later pass.

    A repair that may have written holds its account's alert until the first regular pass old
    enough to judge it (``verify_after_s`` after the repair); rechecks and younger regular passes
    keep holding, so the hold can span more than one pass. That pass either no longer finds the
    fault (only the repair's report goes out) or finds it still there, and its fold makes the
    alert due again, then with the repair's outcome. A held key keeps
    everything the fold gave it but the alert: its streak and its confirmation stand, and it owes
    no alert from this pass (an alert owed before this pass stays owed). It is not pending either,
    so no recheck pass is planned for it.

    Args:
        folded: This pass's fold (or confirmation).
        held: The keys whose alert waits.
        prior: The keys as the previous pass left them.

    Returns:
        The fold without the held keys' alerts.

    Examples:
        >>> short = Finding(FindingKind.ACCOUNT_SHORT, "F0F000000001", "Speaker 1", "button(s) 3")
        >>> key = AlertKey.of(short)
        >>> due = replace(KeyState.first(short, now=100), due_at=100, confirm_at=100)
        >>> folded = Folded(keys={key: due}, alerts=(key,), recoveries=(), pending=(), recheck_at=None)
        >>> held = withheld(folded, {key}, prior={})
        >>> held.alerts, held.keys[key].due_at, held.keys[key].confirm_at
        ((), None, 100)
    """
    put_off = frozenset(key for key in folded.alerts if key in held)
    if not put_off:
        return folded
    keys = dict(folded.keys)
    for key in put_off:
        before = prior.get(key)
        keys[key] = replace(keys[key], due_at=None if before is None else before.due_at)
    return replace(
        folded,
        keys=keys,
        alerts=tuple(key for key in folded.alerts if key not in put_off),
        pending=tuple(key for key in folded.pending if key not in held),
    )


def _uncovered(folded: Folded, findings: list[Finding], this: _Pass, start: _Start) -> Folded:
    """``folded`` without the ``unreachable`` alerts a standing ``wifi-link`` alert explains.

    Args:
        folded: The fold of every finding.
        findings: What the pass found.
        this: The pass.
        start: The keys the pass started from, and which of them move, for the site's shared key.
    """
    covered = _covered(folded.keys, this.observed.bad_links) if this.policy.link_masks else frozenset[str]()
    if not covered:
        return folded
    if this.policy.unreachable_scope is UnreachableScope.SPEAKER:
        return _put_off(folded, {AlertKey(FindingKind.UNREACHABLE, each) for each in covered}, prior=start.keys)
    left = [each for each in findings if each.kind is not FindingKind.UNREACHABLE or each.subject not in covered]
    if len(left) == len(findings):
        return folded
    site = start.keys.get(AlertKey(FindingKind.UNREACHABLE, SITE_SUBJECT))
    if not any(each.kind is FindingKind.UNREACHABLE for each in left):
        # Nobody but covered speakers is away. A streak nobody was told of ends here; an alert told or
        # owed stands, since the speaker it named may be one of these.
        told = site is not None and (site.alerted or site.due_at is not None)
        if site is not None and site.cleared_at is not None:
            # Its recovery is still owed, and would say that everybody answers: the key opens again.
            return _put_off(folded, {AlertKey(FindingKind.UNREACHABLE, SITE_SUBJECT)}, prior=start.keys)
        known = this.observed.all_speakers_read and not told
        return _folded(start, left, replace(this, observed=replace(this.observed, all_speakers_read=known)))
    # An alert owed from before anything was covered goes out with every speaker that is away.
    return folded if site is not None and site.due_at is not None else _folded(start, left, this)


def _covered(keys: Mapping[AlertKey, KeyState], bad_links: Collection[str]) -> frozenset[str]:
    return frozenset(
        key.subject
        for key, state in keys.items()
        if key.kind is FindingKind.WIFI_LINK
        and key.subject in bad_links
        and state.cleared_at is None
        and (state.alerted or state.due_at is not None)
    )


def _put_off(folded: Folded, keys: Collection[AlertKey], *, prior: Mapping[AlertKey, KeyState]) -> Folded:
    # An alert owed before this pass was due before anything covered it, so it still goes out.
    fresh = {key for key in keys if (before := prior.get(key)) is None or before.due_at is None}
    return withheld(folded, fresh & set(folded.alerts), prior=prior)


def _in_scope(key: AlertKey, scope: UnreachableScope) -> bool:
    if key.kind is not FindingKind.UNREACHABLE:
        return True
    return (key.subject == SITE_SUBJECT) is (scope is UnreachableScope.SITE)


def _scoped(findings: Iterable[Finding], scope: UnreachableScope) -> list[Finding]:
    if scope is UnreachableScope.SPEAKER:
        return list(findings)
    kept: list[Finding] = []
    down: list[Finding] = []
    for finding in findings:
        (down if finding.kind is FindingKind.UNREACHABLE else kept).append(finding)
    if down:
        kept.append(_site_unreachable(down))
    return kept


def _site_unreachable(down: list[Finding]) -> Finding:
    # Names first, then what each one did: a message clips a long field, and the names are what
    # an owner needs to see.
    ordered = sorted(down, key=lambda finding: (finding.subject_name, finding.subject))
    names = ", ".join(finding.subject_name for finding in ordered)
    details = "; ".join(f"{finding.subject_name}: {finding.detail}" for finding in ordered)
    return Finding(FindingKind.UNREACHABLE, SITE_SUBJECT, _SITE_SPEAKERS, f"{names} ({details})")


def _step(key: AlertKey, prior: KeyState | None, finding: Finding | None, this: _Pass) -> tuple[KeyState | None, bool]:
    if finding is not None:
        return _arm(_found(prior, finding, now=this.now), key.kind, this)
    if prior is None:
        return None, False
    return _absent(prior, covered=this.observed.covers(key), this=this), False


def _absent(prior: KeyState, *, covered: bool, this: _Pass) -> KeyState | None:
    if _quiet(prior):
        # Recovered already; it stays only to hold the cooldown of its last alert.
        return prior if _cooling(prior, this) else None
    if not covered:
        return prior
    if not prior.alerted and prior.due_at is None:
        # An episode that never alerted owes nothing, but one suppressed by an earlier alert's
        # cooldown still carries that cooldown, so it goes quiet instead of being forgotten.
        return replace(prior, streak=0, confirm_at=None) if _cooling(prior, this) else None
    # Alerted, or its alert owed: the recovery is owed too (an owed alert goes out with it).
    cleared_at = prior.cleared_at if prior.cleared_at is not None else this.now
    return replace(prior, streak=0, confirm_at=None, cleared_at=cleared_at)


def _found(prior: KeyState | None, finding: Finding, *, now: int) -> KeyState:
    if prior is None:
        return KeyState.first(finding, now=now)
    if prior.cleared_at is not None:
        # Back before its recovery went out: the owner still holds the alert (or is still owed
        # it), so this is the same episode continuing, with its start and its cooldown, not a
        # new fault.
        return replace(
            KeyState.first(finding, now=now),
            first_seen_at=prior.first_seen_at,
            alerted=prior.alerted,
            last_alert_at=prior.last_alert_at,
            due_at=prior.due_at,
        )
    if _quiet(prior):
        # A new episode after a delivered recovery: it starts over, but inside the old cooldown.
        return replace(KeyState.first(finding, now=now), last_alert_at=prior.last_alert_at)
    return replace(
        prior,
        streak=prior.streak + 1,
        last_seen_at=now,
        subject_name=finding.subject_name,
        detail=finding.detail,
        accept_may_fix=finding.accept_may_fix,
    )


def is_confirmed(prior: KeyState | None, finding: Finding, *, now: int, policy: AlertPolicy) -> bool:
    """Would the fold of a pass that finds ``finding`` at ``now`` confirm its key?

    Confirmed means the key's alert falls due on this pass (its threshold is met and, with a
    confirm hold, the hold armed on an earlier pass is over), or the key already alerted and its
    fault is still found. The fold decides "falls due" through the same ``_due``, so a caller that
    acts before the fold (a repair) can never confirm a key the fold would not. A key whose fault
    was gone on a pass that could see it (its recovery owed, not delivered) still says alerted, but
    the fault found now is a new appearance: its earlier alert does not confirm it.

    Args:
        prior: The key's state as the previous pass left it; ``None`` for a new fault.
        finding: This pass's finding for the key.
        now: Epoch seconds of this pass.
        policy: Thresholds, cooldown and confirm hold.

    Returns:
        Whether the key is confirmed on this pass.

    Examples:
        >>> policy = AlertPolicy(
        ...     thresholds=dict.fromkeys(FindingKind, 1),
        ...     cooldown_s=3600,
        ...     confirm_hold_s=300,
        ...     unreachable_scope=UnreachableScope.SPEAKER,
        ... )
        >>> short = Finding(FindingKind.ACCOUNT_SHORT, "F0F000000001", "Speaker 1", "button(s) 3")
        >>> is_confirmed(None, short, now=100, policy=policy)
        False
        >>> armed = replace(KeyState.first(short, now=100), confirm_at=400)
        >>> is_confirmed(armed, short, now=399, policy=policy), is_confirmed(armed, short, now=400, policy=policy)
        (False, True)
    """
    if prior is not None and prior.alerted and prior.cleared_at is None:
        return True
    state = _found(prior, finding, now=now)
    return _due(_armed(state, finding.kind, policy=policy, now=now), finding.kind, policy=policy, now=now)


def cooldown_ends_at(prior: KeyState | None, finding: Finding, *, now: int, policy: AlertPolicy) -> int | None:
    """When the alert cooldown that keeps ``finding``'s key from being confirmed ends, if it does.

    A fault that comes back while the cooldown of its key's last delivered alert still runs is not
    confirmed (:func:`is_confirmed`) before that cooldown is over, however long it stands: the fold
    sends no alert for it until then, and its end is known now, so a caller can say when it ends.
    The answer is ``None`` whenever the cooldown is not what holds the key back: the key is
    confirmed, it is not inside a cooldown, or its kind reaches no notifier, which no cooldown's
    end changes.

    Args:
        prior: The key's state as the previous pass left it; ``None`` for a new fault.
        finding: This pass's finding for the key.
        now: Epoch seconds of this pass.
        policy: Thresholds, cooldown, confirm hold and the kinds no notifier carries.

    Returns:
        Epoch seconds from which the cooldown no longer holds the key, or ``None``.

    Examples:
        >>> policy = AlertPolicy(
        ...     thresholds=dict.fromkeys(FindingKind, 1),
        ...     cooldown_s=3600,
        ...     confirm_hold_s=300,
        ...     unreachable_scope=UnreachableScope.SPEAKER,
        ... )
        >>> short = Finding(FindingKind.ACCOUNT_SHORT, "F0F000000001", "Speaker 1", "button(s) 3")
        >>> recovered = replace(KeyState.first(short, now=0), streak=0, last_alert_at=300)
        >>> cooldown_ends_at(recovered, short, now=900, policy=policy)
        3900
        >>> cooldown_ends_at(None, short, now=900, policy=policy) is None
        True
    """
    if finding.kind in policy.unrouted or is_confirmed(prior, finding, now=now, policy=policy):
        return None
    state = _found(prior, finding, now=now)
    last = state.last_alert_at
    if last is None or not _cooling_at(state, policy=policy, now=now):
        return None
    # _cooling_at holds exactly while now - last < cooldown_s, so the first moment it no longer
    # holds is last + cooldown_s; a clock that booked the alert ahead moves that moment with it.
    return last + policy.cooldown_s


def _arm(state: KeyState, kind: FindingKind, this: _Pass) -> tuple[KeyState, bool]:
    armed = _armed(state, kind, policy=this.policy, now=this.now)
    return armed, _due(armed, kind, policy=this.policy, now=this.now)


def _armed(state: KeyState, kind: FindingKind, *, policy: AlertPolicy, now: int) -> KeyState:
    if kind in policy.unrouted:
        # Nobody would be told: hold nothing, so no recheck pass runs for it and switching it
        # back on starts its hold afresh.
        return replace(state, confirm_at=None)
    hold = policy.confirm_hold_s
    if hold == 0 or not _may_fall_due(state, kind, policy=policy, now=now):
        return state
    # A hold armed by a clock that stood further ahead than one hold is armed again from now,
    # or a corrected clock would keep the alert waiting until that future moment.
    if state.confirm_at is None or state.confirm_at > now + hold:
        return replace(state, confirm_at=now + hold)
    return state


def _due(state: KeyState, kind: FindingKind, *, policy: AlertPolicy, now: int) -> bool:
    if kind in policy.unrouted or not _may_fall_due(state, kind, policy=policy, now=now):
        return False
    return policy.confirm_hold_s == 0 or (state.confirm_at is not None and now >= state.confirm_at)


def _may_fall_due(state: KeyState, kind: FindingKind, *, policy: AlertPolicy, now: int) -> bool:
    # A silent kind (unregistered, absolute-location) keeps its key, since unregistered masks
    # other kinds, but never alerts.
    # A kind counted outside the fold (notifier-failing) met its threshold before it was found.
    needed = policy.thresholds[kind] if kind.counted_in_passes else 1
    return kind.alerts and state.streak >= needed and not _cooling_at(state, policy=policy, now=now)


def _owed(state: KeyState, kind: FindingKind, *, due: bool, this: _Pass) -> KeyState:
    if kind in this.policy.unrouted:
        # Nobody would be told, so nothing is owed: an alert owed before its kind was switched
        # off everywhere would otherwise stay due for ever.
        return state if state.due_at is None else replace(state, due_at=None)
    if due and state.due_at is None and not state.alerted:
        # Only a first alert is owed: a repeat after the cooldown reminds an owner who holds one.
        return replace(state, due_at=this.now)
    return state


def _cooling(state: KeyState, this: _Pass) -> bool:
    return _cooling_at(state, policy=this.policy, now=this.now)


def _cooling_at(state: KeyState, *, policy: AlertPolicy, now: int) -> bool:
    last = state.last_alert_at
    if last is None:
        return False
    # An alert booked more than one cooldown in the future was booked by a clock that ran ahead;
    # honouring it would silence the key until that moment comes round.
    return now - last < policy.cooldown_s and last - now <= policy.cooldown_s


def _quiet(state: KeyState) -> bool:
    return state.streak == 0 and not state.alerted and state.cleared_at is None and state.due_at is None
