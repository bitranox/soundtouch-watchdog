"""Deciding WHAT to repair: a plan, or the reason there is none.

Pure: nothing here reads or writes a speaker or the service. A repair is the one place the
watchdog writes, and one wrong write spreads to every speaker of an account through the service's
preset sharing, so planning refuses whenever any source of truth is missing or disagrees, each
check with its own reason so a test can tell which one held.

Only ``account-short`` is ever planned: the speaker still holds a button the account's stored copy
lost, and the service's per-slot adopt puts the speaker's own preset back into that copy. Stations
are compared by their decoded stream and name, never by the raw location: a relative and an
absolute spelling of one Orion location are the same station.

A watched pass reaches :func:`plan_repair` through its account step (:mod:`.repair_choice`), and so
does the ``repair`` command; both plan only when ``account-short`` is in ``[watchdog.repair] kinds``.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .classify import compare_stored, thin_and_unrecallable
from .findings import FindingKind
from .locations import ORION_BASE_PATH, data_parameter_count, decode_stream, relative_orion_location
from .readings import RADIO_SOURCE
from .repair_types import Refusal, RefusalReason, RepairAction, RepairWrite, ServiceOrigin, StationKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .findings import Finding
    from .presence import Presence
    from .readings import BmxService, DeviceRef, Preset, SpeakerReading
    from .repair_types import AccountView, RepairPlanSettings, RepairResult
    from .watch import Baseline

__all__ = [
    "RepairEvidence",
    "RepairOutcome",
    "RepairPlan",
    "judgeable",
    "plan_repair",
    "presets_trusted",
    "registry_problem",
    "shareable",
    "target_account",
]


@dataclass(frozen=True, slots=True)
class RepairPlan:
    """What one repair would write, and what it was planned from.

    Attributes:
        account: The account whose stored copy the writes change (and so every speaker of it).
        kind: The finding kind the plan repairs.
        target: The speaker whose own presets are adopted.
        writes: The requests, one per slot, sent one at a time.
        planned_from: The target's reading the plan was made from; the precondition re-read must
            still match it.
        account_devices: Every speaker of the account, the target included.
        quiet_view: The account as last seen whole, which the quiet period is measured from.
        from_peers: For a ``short`` plan, the buttons restored from the other speakers; every other
            store is from the target's own copy. Empty for an adopt.
    """

    account: str
    kind: FindingKind
    target: DeviceRef
    writes: tuple[RepairWrite, ...]
    planned_from: SpeakerReading
    account_devices: tuple[DeviceRef, ...]
    quiet_view: AccountView
    from_peers: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a plan with no write: the repair step reads how its last adopt ended.

        :func:`plan_repair` refuses ``plan-stale`` before it gets here when no button is missing.

        Raises:
            ValueError: ``writes`` is empty.
        """
        if not self.writes:
            raise ValueError("a repair plan that writes nothing is no plan")


@dataclass(frozen=True, slots=True)
class RepairEvidence:
    """What a pass knows about an account and the service that a plan is judged against.

    Bundled because every plan needs them together and they come from the same pass.

    Attributes:
        account_devices: Every speaker of the account, the target included, including those that
            did not answer (known only by their last-known-good).
        account_readings: This pass's readings of the account's speakers, by device id.
        quiet_view: The account as last seen whole, copied into the plan for the precondition.
        registry: The BMX registry as this pass read it; ``None`` when it could not be read.
        presence: Every speaker's presence (:mod:`.presence`), by device id, which a ``short``
            restore from peers is anchored to; an adopt does not read it.
    """

    account_devices: tuple[DeviceRef, ...]
    account_readings: Mapping[str, SpeakerReading]
    quiet_view: AccountView
    registry: tuple[BmxService, ...] | None
    presence: Mapping[str, Presence] = field(default_factory=dict[str, "Presence"])


@dataclass(frozen=True, slots=True)
class RepairOutcome:
    """How one repair attempt ended.

    Attributes:
        plan: The plan attempted; ``None`` when nothing was planned.
        result: How it ended.
        refusal: Why it was refused, when it was.
        sent: The writes that may have reached the service, in order; one the service refused, or
            that was never sent, wrote nothing and is left out.
        before: Every speaker of the account at the precondition re-read, by device id; empty
            for a refusal, which records nothing.
        after: Empty: nothing is verified inside the repair's own pass; a later regular pass
            judges the speakers and fills the record's ``after``.
        unverified: Device ids a later regular pass is to judge: every speaker of the account
            when a write may have reached the service, none otherwise.
        at: Epoch seconds read once the precondition re-read had answered, before any write; for
            a refusal, when it was refused.
        detail: One line for the log and the message.
    """

    plan: RepairPlan | None
    result: RepairResult
    refusal: Refusal | None
    sent: tuple[RepairWrite, ...]
    before: Mapping[str, SpeakerReading]
    after: Mapping[str, SpeakerReading]
    unverified: tuple[str, ...]
    at: int
    detail: str


def plan_repair(
    finding: Finding,
    reading: SpeakerReading,
    baseline: Baseline | None,
    *,
    evidence: RepairEvidence,
    settings: RepairPlanSettings,
) -> RepairPlan | Refusal:
    """Plan the adopts that put a speaker's presets back into its account's copy, or refuse.

    The checks run in this order, each refusing with its own reason: the target answered
    (``NOT_ANSWERING``), is not wedged (``WEDGED``), its radio source is READY
    (``RADIO_NOT_READY``) and it reports an account (``NO_ACCOUNT``); the finding is an
    ``account-short`` and ``settings.kinds`` lists it (``KIND_NOT_ENABLED``; whether repair is
    enabled at all is the caller's to decide); the reading still shows a thin button (``PLAN_STALE``)
    that is not also a ``disagrees`` button (``BOTH_KINDS``); a last-known-good holds every slot
    (``NO_SOURCE``) with the same station (``SOURCES_DISAGREE``); the location is the relative
    Orion form or the absolute one at the speaker-reachable host, with one ``data`` parameter
    that decodes to a stream (``FOREIGN_LOCATION``); the registry puts the Orion base URL at that
    host (``HOST_MISMATCH``); the account's speakers include the target and every one of them was
    read (``ACCOUNT_NOT_READ``) and holds every slot with the same station
    (``ACCOUNT_DIVERGES``). Every host is judged by scheme, host and port
    through :meth:`ServiceOrigin.of_url`, which names no origin for a URL two parsers could read
    apart, so such a location or registry refuses.

    Args:
        finding: The repairable finding, about ``reading``'s speaker.
        reading: The target speaker as this pass read it.
        baseline: The target's last-known-good; ``None`` before the first one was taken.
        evidence: The account's speakers, their readings and view, and the registry.
        settings: The speaker-reachable service and the kinds repair is on for.

    Returns:
        The plan, or why there is none.

    Raises:
        ValueError: ``finding`` or ``baseline`` is about another speaker than ``reading``. Both
            are looked up by the target's id, so a mismatch is a broken lookup in the caller,
            not a state of the speakers; refusing would hide it behind an ordinary refusal.
    """
    reading = reading.resolved()
    _require_about(reading, finding.subject, "finding")
    if baseline is not None:
        _require_about(reading, baseline.device.device_id, "last-known-good")
    account = target_account(finding, reading, settings, planned=FindingKind.ACCOUNT_SHORT)
    if isinstance(account, Refusal):
        return account
    slots = _slots_to_adopt(finding, reading)
    if isinstance(slots, Refusal):
        return slots
    held = {p.slot: p for p in reading.presets}
    for check in (
        lambda: _source_problem(finding, held, slots, baseline),
        lambda: _location_problem(finding, held, slots, settings.speaker_service),
        lambda: registry_problem(finding, evidence.registry, settings.speaker_service),
        lambda: _account_problem(finding, held, slots, evidence),
    ):
        problem = check()
        if problem is not None:
            return problem
    writes = tuple(_adopt(reading.device, held[slot]) for slot in slots)
    return RepairPlan(
        account=account,
        kind=finding.kind,
        target=reading.device,
        writes=writes,
        planned_from=reading,
        account_devices=evidence.account_devices,
        quiet_view=evidence.quiet_view,
    )


def _require_about(reading: SpeakerReading, subject: str, what: str) -> None:
    if subject != reading.device.device_id:
        msg = f"the {what} is about {subject}, the reading about {reading.device.device_id}"
        raise ValueError(msg)


def target_account(
    finding: Finding, reading: SpeakerReading, settings: RepairPlanSettings, *, planned: FindingKind
) -> Refusal | str:
    """The target's account, once it answered, is readable, reports one, and its finding's kind may be repaired.

    The checks every preset write's planner starts with, the adopt's and the store's alike.

    Args:
        finding: The repairable finding, about ``reading``'s speaker.
        reading: The target speaker as this pass read it, resolved.
        settings: The kinds repair is on for.
        planned: The kind the calling planner plans; any other is refused ``kind-not-enabled``.

    Returns:
        The account, or the refusal.
    """
    info = reading.info
    if not reading.reachable or info is None:
        return _refuse(RefusalReason.NOT_ANSWERING, finding, reading.error or "the speaker did not answer")
    # The target's own presets are what an adopt copies, so they must be as trustworthy as a
    # peer's (judgeable): classification trusts neither a wedged speaker nor one whose radio source
    # is not READY, and these are the reasons the precondition gives for the same states.
    if reading.wedged:
        return _refuse(RefusalReason.WEDGED, finding, "the speaker is wedged")
    if not reading.radio_ready:
        return _refuse(RefusalReason.RADIO_NOT_READY, finding, "the speaker's radio source is not READY")
    if not info.account:
        # Preset sharing skips a speaker reporting no account, and what an adopt does there was
        # never measured (decision 1).
        return _refuse(RefusalReason.NO_ACCOUNT, finding, "the speaker reports no account")
    if not (finding.kind is planned and finding.kind in settings.kinds):
        return _refuse(RefusalReason.KIND_NOT_ENABLED, finding, f"{finding.kind.value} is not repaired")
    return info.account


def _slots_to_adopt(finding: Finding, reading: SpeakerReading) -> Refusal | tuple[int, ...]:
    if reading.stored_rows is None:
        return _refuse(RefusalReason.ACCOUNT_NOT_READ, finding, "the service's copy for this speaker was not read")
    # A Finding carries no slot numbers: the same comparison that raised it names them again.
    slots = compare_stored(reading.presets, reading.stored_rows).thin_in_service
    if not slots:
        return _refuse(RefusalReason.PLAN_STALE, finding, "the reading shows no button missing in the service's copy")
    both = thin_and_unrecallable(reading.presets, reading.stored_rows)
    if both:
        # The extra row there is a disagreement, a person's matter; adopting would settle it too.
        return _refuse(RefusalReason.BOTH_KINDS, finding, f"button(s) {_buttons(both)} also disagree")
    return slots


def _source_problem(
    finding: Finding, held: Mapping[int, Preset], slots: tuple[int, ...], baseline: Baseline | None
) -> Refusal | None:
    if baseline is None:
        return _refuse(RefusalReason.NO_SOURCE, finding, "no last-known-good yet")
    remembered = {p.slot: p for p in baseline.presets}
    missing = tuple(slot for slot in slots if slot not in remembered)
    if missing:
        return _refuse(RefusalReason.NO_SOURCE, finding, f"the last-known-good holds no button {_buttons(missing)}")
    differ = tuple(slot for slot in slots if StationKey.of_preset(held[slot]) != StationKey.of_preset(remembered[slot]))
    if differ:
        return _refuse(
            RefusalReason.SOURCES_DISAGREE, finding, f"button(s) {_buttons(differ)} differ from the last-known-good"
        )
    return None


def _location_problem(
    finding: Finding, held: Mapping[int, Preset], slots: tuple[int, ...], origin: ServiceOrigin
) -> Refusal | None:
    foreign = tuple(slot for slot in slots if not shareable(held[slot].location, origin))
    if foreign:
        return _refuse(
            RefusalReason.FOREIGN_LOCATION,
            finding,
            f"button(s) {_buttons(foreign)} hold a location the account must not share (only the relative Orion "
            f"form, or the absolute one at {origin}, that decodes to a stream)",
        )
    return None


def shareable(location: str, origin: ServiceOrigin) -> bool:
    """Is this a location every speaker of the account may be given?

    Adopt copies it byte for byte into the account's copy, and sharing writes it to every speaker.
    A location that decodes to no stream plays nothing and no verify read could recognise it. One
    with a second ``data`` parameter holds two stations: the service serves the first, and any
    reader that took another would judge a station nobody plays.
    """
    relative = relative_orion_location(location)
    if not relative or not decode_stream(location) or data_parameter_count(location) != 1:
        return False
    if relative == location:
        return True
    # of_url names no origin when the parsers disagree on the authority, so the urllib path test
    # that made this an Orion location read the same authority the host comes from.
    return ServiceOrigin.of_url(location) == origin


def registry_problem(
    finding: Finding, registry: tuple[BmxService, ...] | None, origin: ServiceOrigin
) -> Refusal | None:
    # A relative location resolves against the Orion base URL the registry advertises, so the
    # registry decides which host every speaker of the account fetches the adopted station from.
    if registry is None:
        return _refuse(RefusalReason.HOST_MISMATCH, finding, "the BMX registry could not be read")
    radio = tuple(s for s in registry if s.name == RADIO_SOURCE)
    if not radio:
        return _refuse(RefusalReason.HOST_MISMATCH, finding, f"the BMX registry advertises no {RADIO_SOURCE} service")
    # Every entry must match: a speaker could take any of them.
    elsewhere = tuple(s.base_url for s in radio if not _orion_at(s.base_url, origin))
    if elsewhere:
        named = "; ".join(repr(url) for url in elsewhere)
        return _refuse(RefusalReason.HOST_MISMATCH, finding, f"the BMX registry puts Orion at {named}, not at {origin}")
    return None


def _orion_at(base_url: str, origin: ServiceOrigin) -> bool:
    # The host first: once of_url names an origin, urllib and pydantic read one authority, so the
    # urllib path below belongs to that host. A trailing slash names the same base: the check is
    # about where a speaker goes, and the path only says the entry is the Orion adapter.
    if ServiceOrigin.of_url(base_url) != origin:
        return False
    return urllib.parse.urlsplit(base_url).path.rstrip("/").endswith(ORION_BASE_PATH)


def _account_problem(
    finding: Finding, held: Mapping[int, Preset], slots: tuple[int, ...], evidence: RepairEvidence
) -> Refusal | None:
    # Sharing is account-wide: adopting one speaker's station where a peer holds another, or none,
    # would overwrite that peer. A peer that was not read cannot be shown to agree.
    account_devices, account_readings = evidence.account_devices, evidence.account_readings
    target = finding.subject
    if all(d.device_id != target for d in account_devices):
        # The list names the account the writes change; without the target it is not that
        # account, and the target's own reading would never be judged as a member.
        return _refuse(RefusalReason.ACCOUNT_NOT_READ, finding, "the account's speakers do not include this one")
    unread = tuple(d for d in account_devices if not judgeable(d, account_readings.get(d.device_id)))
    if unread:
        names = ", ".join(f"{d.name} ({d.device_id})" for d in unread)
        return _refuse(RefusalReason.ACCOUNT_NOT_READ, finding, f"not read this pass: {names}")
    diverging: list[str] = []
    for device in account_devices:
        theirs = {p.slot: p for p in account_readings[device.device_id].resolved().presets}
        differ = tuple(
            slot
            for slot in slots
            if slot not in theirs or StationKey.of_preset(theirs[slot]) != StationKey.of_preset(held[slot])
        )
        if differ:
            diverging.append(f"{device.name} ({device.device_id}) button(s) {_buttons(differ)}")
    if diverging:
        return _refuse(
            RefusalReason.ACCOUNT_DIVERGES, finding, f"holds another station or none: {'; '.join(diverging)}"
        )
    return None


def judgeable(device: DeviceRef, reading: SpeakerReading | None) -> bool:
    """Did this pass read the speaker well enough to judge what it holds?

    Its presets count only as classification trusts them (:func:`presets_trusted`), and the
    service's copy for it was read. Planning and the account view both judge a speaker by it, so a
    view is never taken from a reading planning would call unread.

    Args:
        device: The speaker as the account knows it.
        reading: This pass's reading of it; ``None`` when the pass did not read it.

    Returns:
        Whether the reading can be judged.
    """
    return presets_trusted(device, reading) and reading is not None and reading.resolved().stored_rows is not None


def presets_trusted(device: DeviceRef, reading: SpeakerReading | None) -> bool:
    """Do this pass's presets of the speaker say what it holds, whatever the service's copy?

    Answered as itself, radio source READY and not wedged: the presets classification trusts.
    :func:`judgeable` adds the copy; a judgement that needs only the presets asks this alone.

    Args:
        device: The speaker as the account knows it.
        reading: This pass's reading of it; ``None`` when the pass did not read it.

    Returns:
        Whether its presets can be judged.
    """
    if reading is None:
        return False
    resolved = reading.resolved()
    return (
        resolved.reachable
        and resolved.info is not None
        and resolved.device.device_id == device.device_id
        and resolved.radio_ready
        and not resolved.wedged
    )


def _adopt(device: DeviceRef, preset: Preset) -> RepairWrite:
    return RepairWrite(
        action=RepairAction.ADOPT,
        device=device,
        slot=preset.slot,
        location=preset.location,
        name=preset.name,
    )


def _refuse(reason: RefusalReason, finding: Finding, detail: str) -> Refusal:
    return Refusal(reason=reason, subject=finding.subject, detail=detail)


def _buttons(slots: tuple[int, ...]) -> str:
    return ", ".join(str(s) for s in slots)
