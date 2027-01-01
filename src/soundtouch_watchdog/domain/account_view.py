"""Which speakers make up an account, and the account as last seen whole (the quiet period's clock).

Pure. A repair must not act on the first faulty reading: a deliberate delete in the player reaches
the account's stored copy some seconds before every speaker, and in that gap it reads exactly like
the fault a repair puts right. So every pass keeps, per account with a preset fault a repair puts
right (``account-short`` or ``short``), an :class:`.AccountView`: what each speaker of the account
held when the account was last read whole, since when nothing changed (``since``), and since when each
repairable slot has been faulty (``slot_since``). The repair then waits until the account stood
unchanged for the quiet period and every slot it would write passed a confirm hold of its own. A
pass that reads only part of the account cannot take it whole, but what it did read still counts
against the view: a slot seen healthy loses its time on every speaker of the account (the service's
copy is one per account) and a speaker seen changed restarts the quiet period, so the memory of an
earlier fault never lets a later one pass.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .ahead_note import NotedTime
from .baseline import lost_on_both_sides
from .classify import compare_stored
from .findings import FindingKind
from .locations import comparison_key
from .repair import judgeable
from .repair_types import AccountView, SpeakerView

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .account_repair import AccountRepairs
    from .findings import Finding
    from .readings import DeviceRef, Preset, RowVerdict, SiteReading, SpeakerReading, StoredRow
    from .watch import Baseline, WatchState

__all__ = [
    "RepairInputs",
    "account_devices",
    "account_of",
    "account_readings",
    "merged_view",
    "observe_accounts",
    "seen_unchanged",
    "short_slots",
    "thin_in_service",
]

#: The preset faults a repair puts right, whose accounts the views are kept for.
_VIEWED = frozenset({FindingKind.ACCOUNT_SHORT, FindingKind.SHORT})


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairInputs:
    """What one pass knows when it decides on an account repair.

    Attributes:
        findings: The pass's findings (its preliminary classification is enough).
        site: What the pass read.
        watch: The streaks and every last-known-good, as the previous pass left them.
        repairs: The account repairs, the latch and the account views, as loaded.
        now: Epoch seconds of the pass.
        stuck: Speakers the looks between the passes read wedged for the whole wait
            (:mod:`.wedge_watch`): these alone may be pressed, without their alert's confirmation.
            ``None`` when nobody looks, so the alert's confirmation decides. Only the wedge step
            reads it.
    """

    findings: tuple[Finding, ...]
    site: SiteReading
    watch: WatchState
    repairs: AccountRepairs
    now: int
    stuck: frozenset[str] | None = None


def account_readings(site: SiteReading) -> dict[str, SpeakerReading]:
    """Every reading of the pass under the id the speaker gave for itself.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import ServiceReading, ServiceStatus, SiteReading
        >>> account_readings(SiteReading(ServiceReading(ServiceStatus.UP), speakers=()))
        {}
    """
    resolved = (reading.resolved() for reading in site.speakers)
    return {reading.device.device_id: reading for reading in resolved}


def account_of(subject: str, site: SiteReading, watch: WatchState) -> str | None:
    """The account a speaker belongs to: what it reports now, else what its last-known-good recorded.

    Args:
        subject: The speaker's device id.
        site: What the pass read.
        watch: Every last-known-good.

    Returns:
        The account, or ``None`` when the speaker reports none and has no last-known-good.
    """
    reading = account_readings(site).get(subject)
    if reading is not None and reading.info is not None and reading.info.account:
        return reading.info.account
    baseline = watch.baselines.get(subject)
    return baseline.account if baseline is not None and baseline.account else None


def account_devices(account: str, site: SiteReading, watch: WatchState) -> tuple[DeviceRef, ...]:
    """Every speaker of ``account``: those that report it now AND those whose last-known-good names it.

    A speaker that did not answer has no account of its own on this pass; it is known only by its
    last-known-good, and leaving it out would let a sleeping speaker pass a check that every
    speaker of the account agrees. A speaker that answered is named as it answered.

    Args:
        account: The account.
        site: What the pass read.
        watch: Every last-known-good.

    Returns:
        The speakers, in device id order.
    """
    devices = {device_id: b.device for device_id, b in watch.baselines.items() if b.account == account}
    for device_id, reading in account_readings(site).items():
        if reading.info is not None and reading.info.account == account:
            devices[device_id] = reading.device
    return tuple(devices[device_id] for device_id in sorted(devices))


def thin_in_service(reading: SpeakerReading) -> tuple[int, ...]:
    """The buttons ``reading``'s speaker holds that the account's stored copy lacks.

    The slots a repair would adopt and whose fault the account view times; none when the copy was
    not read, since nothing then shows a slot missing.

    Args:
        reading: One speaker as a pass read it.

    Returns:
        The slots, in button order.
    """
    if reading.stored_rows is None:
        return ()
    return compare_stored(reading.presets, reading.stored_rows).thin_in_service


def short_slots(reading: SpeakerReading, baseline: Baseline | None) -> tuple[int, ...]:
    """The buttons ``reading``'s speaker lacks that a short repair would store: the ``short`` slots.

    A button the account's copy holds and the speaker lacks (cause (a), stored from the speaker's
    own copy), and a button its last-known-good holds that neither holds (a loss on both sides,
    stored from its peers). None when the copy was not read, since nothing then tells the two apart.

    Args:
        reading: One speaker as a pass read it.
        baseline: Its last-known-good; ``None`` before one was taken, which finds no loss on both sides.

    Returns:
        The slots, in button order.
    """
    if reading.stored_rows is None:
        return ()
    own = compare_stored(reading.presets, reading.stored_rows).missing_on_speaker
    lost = () if baseline is None else lost_on_both_sides(reading, baseline)
    return tuple(sorted({*own, *lost}))


def observe_accounts(inputs: RepairInputs) -> AccountRepairs:
    """The account views after this pass.

    For each account with an ``account-short`` or ``short`` finding whose every speaker this pass
    read well enough to judge (:func:`~.repair.judgeable`), the view is taken when there is none,
    and replaced with ``since`` set to now when any speaker differs from it; otherwise ``since`` is kept.
    ``slot_since`` is kept apart from ``since``: a slot still faulty (thin in the copy, or a
    :func:`short_slots` slot) keeps its time, a newly faulty one gets now, a cleared one is
    dropped. An account this pass read whole and found no such
    fault in loses its view, and so does an account no speaker belongs to any more. An account it
    did not read whole keeps its speakers as last seen whole, but a slot that a speaker it did
    judge shows healthy (it holds the button and the copy an OK row for it) loses its time on every
    speaker, and a judged speaker that differs from the view sets ``since`` to now.

    Every time later than now is first noted
    (:meth:`~.account_repair.AccountRepairs.with_times_ahead_noted`), so a clock corrected
    after running ahead holds nothing for the length of the skew, and one that is behind for a
    pass moves no time for good.

    Two readings differ when, per speaker and slot, a preset's decoded stream or name differs, or
    a stored row's slot, verdict, decoded stream or name does: never by the raw location, so the
    same station respelt in another location form is no change.

    Args:
        inputs: What the pass knows.

    Returns:
        The account repairs with the views after this pass.
    """
    readings = account_readings(inputs.site)
    faulty = {
        account
        for finding in inputs.findings
        if finding.kind in _VIEWED and (account := account_of(finding.subject, inputs.site, inputs.watch)) is not None
    }
    repairs = inputs.repairs.with_times_ahead_noted(now=inputs.now)
    views = dict(repairs.views)
    for account in sorted(faulty | set(views)):
        devices = account_devices(account, inputs.site, inputs.watch)
        judged = tuple(d for d in devices if judgeable(d, readings.get(d.device_id)))
        if account not in faulty and len(judged) == len(devices):
            # Read whole without the fault, or no speaker belongs to the account any more.
            views.pop(account, None)
        elif len(judged) < len(devices):
            if account in views:
                views[account] = _partly_seen(views[account], judged, readings, now=inputs.now)
        else:
            baselines = inputs.watch.baselines
            views[account] = _observed(views.get(account), devices, readings, baselines, now=inputs.now)
    return replace(repairs, views=views)


def merged_view(seen: AccountView, stored: AccountView | None, *, now: int) -> AccountView:
    """One account's view from two takes of it: the later view, each slot with the later of its two times.

    The ``repair`` command takes the account's view at its lock-free first read and then waits; a
    pass may save a view of the account meanwhile. The later take is what the account last looked
    like (the stored one when both have one time), so its time and its speakers stand: a pass
    that saw a button healthy during the wait has dropped its time, and a read that finds it faulty
    again differs from that view, which restarts the quiet period. A slot both takes hold keeps the
    later time, so a slot that turned faulty again waits its own confirm hold. Both takes are noted
    at ``now`` first (:meth:`.AccountView.noted`), and the later of two times is the one that counts
    from later: one that lies ahead of the clock may be the older of the two.

    Args:
        seen: The view as the first read took it.
        stored: The view the state holds under the lock; ``None`` when it holds none.
        now: Epoch seconds of the read under the lock.

    Returns:
        The view the read under the lock is compared with.

    Examples:
        >>> from soundtouch_watchdog.domain.ahead_note import NotedTime
        >>> from soundtouch_watchdog.domain.repair_types import SpeakerView
        >>> def view(at: int, slots: dict[int, int]) -> AccountView:
        ...     speaker = SpeakerView((), (), slot_since={slot: NotedTime(t) for slot, t in slots.items()})
        ...     return AccountView(NotedTime(at), speakers={"F0F000000001": speaker})
        >>> merged = merged_view(view(900, {3: 100, 5: 100}), view(950, {5: 400}), now=960)
        >>> merged.quiet_since, dict(merged.slot_since("F0F000000001"))
        (950, {5: 400})
        >>> merged = merged_view(view(900, {5: 800}), view(950, {5: 400}), now=960)
        >>> merged.quiet_since, dict(merged.slot_since("F0F000000001"))
        (950, {5: 800})
        >>> merged_view(view(900, {}), None, now=960).quiet_since
        900
    """
    seen = seen.noted(now=now)
    if stored is None:
        return seen
    stored = stored.noted(now=now)
    # The one time both hold makes them one state of the account, which the stored take says.
    stored_is_later = stored.since.own == seen.since.own or stored.quiet_since >= seen.quiet_since
    later, earlier = (stored, seen) if stored_is_later else (seen, stored)
    known = {device_id: speaker.slot_since for device_id, speaker in earlier.speakers.items()}
    speakers = {
        device_id: replace(
            speaker,
            slot_since={
                slot: since.later(known.get(device_id, {}).get(slot, since))
                for slot, since in speaker.slot_since.items()
            },
        )
        for device_id, speaker in later.speakers.items()
    }
    return AccountView(later.since.later(earlier.since), speakers)


def _observed(
    view: AccountView | None,
    devices: tuple[DeviceRef, ...],
    readings: Mapping[str, SpeakerReading],
    baselines: Mapping[str, Baseline],
    *,
    now: int,
) -> AccountView:
    speakers: dict[str, SpeakerView] = {}
    for d in devices:
        reading = readings[d.device_id]
        before = None if view is None else view.speakers.get(d.device_id)
        known: Mapping[int, NotedTime] = {} if before is None else before.slot_since
        # A slot is thin in the copy or short on the speaker, never both: one map times both.
        faulty = (*thin_in_service(reading), *short_slots(reading, baselines.get(d.device_id)))
        slot_since = {slot: known.get(slot, NotedTime(now)) for slot in faulty}
        speakers[d.device_id] = SpeakerView(
            presets=reading.presets, stored=reading.stored_rows or (), slot_since=slot_since
        )
    since = NotedTime(now)
    if (
        view is not None
        and set(view.speakers) == set(speakers)
        and all(seen_unchanged(view, d, readings[d]) for d in speakers)
    ):
        since = view.since
    return AccountView(since, speakers)


def _partly_seen(
    view: AccountView, judged: tuple[DeviceRef, ...], readings: Mapping[str, SpeakerReading], *, now: int
) -> AccountView:
    # A button the speaker holds with an OK row for it in the copy: the copy, one per account,
    # holds that slot again, whatever the speakers not read this pass last showed.
    healed: set[int] = set()
    for d in judged:
        reading = readings[d.device_id]
        healed |= {p.slot for p in reading.presets} - set(thin_in_service(reading))
    speakers = {
        device_id: replace(
            speaker, slot_since={slot: since for slot, since in speaker.slot_since.items() if slot not in healed}
        )
        for device_id, speaker in view.speakers.items()
    }
    unchanged = all(seen_unchanged(view, d.device_id, readings[d.device_id]) for d in judged)
    return AccountView(view.since if unchanged else NotedTime(now), speakers)


@dataclass(frozen=True, slots=True)
class _Station:
    """One button, or one row of the service's copy, as two readings are compared.

    By the location's decoded stream, never the raw location, so the same station respelt in
    another location form is no change. A button has no verdict.
    """

    slot: int
    stream: str
    name: str
    verdict: RowVerdict | None


def seen_unchanged(view: AccountView, device_id: str, reading: SpeakerReading) -> bool:
    """Does ``reading`` hold what ``view`` last saw the speaker hold, buttons and copy alike?

    Compared station by station (decoded stream and name), with the copy's verdicts; a speaker
    the view does not hold is never unchanged.

    Args:
        view: The account as last seen whole.
        device_id: The speaker.
        reading: What it reads now.

    Returns:
        Whether nothing changed.
    """
    speaker = view.speakers.get(device_id)
    if speaker is None:
        return False
    return _stations(speaker.presets, speaker.stored) == _stations(reading.presets, reading.stored_rows or ())


def _stations(presets: tuple[Preset, ...], rows: tuple[StoredRow, ...]) -> Counter[_Station]:
    return Counter(
        [
            *(_Station(p.slot, comparison_key(p.location), p.name, None) for p in presets),
            *(_Station(r.slot, comparison_key(r.location), r.name, r.verdict) for r in rows),
        ]
    )
