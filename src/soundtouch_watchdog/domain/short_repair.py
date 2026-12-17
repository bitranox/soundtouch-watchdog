"""Deciding what a ``short`` repair stores: a plan, or the reason there is none.

Pure. A ``short`` speaker lacks a button its account still has a use for, and the repair writes the
button back to that one speaker with its own ``storePreset``. Preset sharing may then copy the
write to the account's other speakers, so every check the adopt makes holds here too. Whether it
does for a speaker that lacks the button is not known: decloud documents sharing to speakers that
already hold the same presets, or none. Two shapes, each from its own source:

- the speaker's own copy still holds the button as an OK row (cause (a)): the row's bytes are
  written back, never a converted form, only when no other speaker holds another station there
  and the copy read through each holds it; another speaker lacking the button too does not block
  it, and if the share does not pass the store on, it stays its own short for a later pass;
- the button is gone from the speaker and from its copy, but its last-known-good held it (a loss on
  both sides): it is restored from the other speakers, only when every peer and every peer's copy
  hold the same entry, the speaker held the button on its last pass before the loss in a set
  matching its peers', and every peer answered on that pass and on every pass since
  (:mod:`.presence`).

Either way no copy of the account may be thin: a store fires an account sync, and such a sync once
emptied the one speaker whose copy was missing. The account repair puts the copy right first. A
slot failing any check refuses the whole plan, named per slot: a young slot beside an old one is
when a person may be editing.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from .account_view import short_slots, thin_in_service
from .classify import compare_stored
from .findings import FindingKind
from .presence import PeerRestore, answered_since, peer_restore
from .readings import RowVerdict
from .repair import RepairPlan, judgeable, registry_problem, shareable, target_account
from .repair_types import Refusal, RefusalReason, RepairAction, RepairWrite, StationKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .findings import Finding
    from .presence import SlotHeld
    from .readings import DeviceRef, SpeakerReading, StoredRow
    from .repair import RepairEvidence
    from .repair_types import RepairPlanSettings
    from .watch import Baseline

__all__ = ["plan_short"]


def plan_short(
    finding: Finding,
    reading: SpeakerReading,
    baseline: Baseline | None,
    *,
    evidence: RepairEvidence,
    settings: RepairPlanSettings,
) -> RepairPlan | Refusal:
    """Plan the stores that give a ``short`` speaker its buttons back, or refuse.

    The checks run in this order, each refusing with its own reason: the target answered, is not
    wedged, its radio source is READY, it reports an account and ``short`` is switched on (as
    :func:`~.repair.target_account`); its copy was read and the account's speakers include it and
    were all read (``ACCOUNT_NOT_READ``); a button is still short (``PLAN_STALE``); no speaker of
    the account has a thin copy (``COPY_THIN``); a button from the own copy has exactly one OK row
    there (``BOTH_KINDS``), no peer holds another station on that button and the copy read through
    every peer holds the station (``ACCOUNT_DIVERGES``; a peer lacking the button does not block:
    the share may restore it too, and if not it stays its own short); a button
    restored from the peers has at least one peer (``NO_SOURCE``), every peer holds it on the
    speaker and as one OK copy row, the same station and the same row bytes
    (``ACCOUNT_DIVERGES``), the speaker was seen holding it (``NO_SOURCE``) in a set matching its
    peers' (``SET_DIFFERED``), and every peer answered since (``PEER_MISSED_PASS``); every location
    is one the account may share (``FOREIGN_LOCATION``) at the host the registry names
    (``HOST_MISMATCH``).

    Args:
        finding: The ``short`` finding, about ``reading``'s speaker.
        reading: The target speaker as this pass read it.
        baseline: Its last-known-good; ``None`` before one was taken, when no loss on both sides
            can be told.
        evidence: The account's speakers, their readings, presences and view, and the registry.
        settings: The speaker-reachable service and the kinds repair is on for.

    Returns:
        The plan, or why there is none; a refusal names ``short`` as its kind.
    """
    planned = _plan(finding, reading.resolved(), baseline, evidence=evidence, settings=settings)
    return replace(planned, kind=FindingKind.SHORT) if isinstance(planned, Refusal) else planned


def _plan(
    finding: Finding,
    reading: SpeakerReading,
    baseline: Baseline | None,
    *,
    evidence: RepairEvidence,
    settings: RepairPlanSettings,
) -> RepairPlan | Refusal:
    account = target_account(finding, reading, settings, planned=FindingKind.SHORT)
    if isinstance(account, Refusal):
        return account
    unread = _unread(finding, reading, evidence)
    if unread is not None:
        return unread
    slots = short_slots(reading, baseline)
    if not slots:
        return _refuse(RefusalReason.PLAN_STALE, finding, "the reading shows no button short any more")
    sources = _Sources(finding, reading, slots, evidence=evidence)
    for check in (
        lambda: _thin_problem(finding, evidence),
        sources.problem,
        lambda: _location_problem(finding, sources.rows, settings),
        lambda: registry_problem(finding, evidence.registry, settings.speaker_service),
    ):
        problem = check()
        if problem is not None:
            return problem
    writes = tuple(_store(reading.device, row) for row in sources.rows)
    return RepairPlan(
        account=account,
        kind=finding.kind,
        target=reading.device,
        writes=writes,
        planned_from=reading,
        account_devices=evidence.account_devices,
        quiet_view=evidence.quiet_view,
        from_peers=sources.from_peers,
    )


def _unread(finding: Finding, reading: SpeakerReading, evidence: RepairEvidence) -> Refusal | None:
    # The target is one of the account's speakers, so its own copy unread is caught as theirs is.
    if all(d.device_id != finding.subject for d in evidence.account_devices):
        return _refuse(RefusalReason.ACCOUNT_NOT_READ, finding, "the account's speakers do not include this one")
    unread = tuple(d for d in evidence.account_devices if not judgeable(d, evidence.account_readings.get(d.device_id)))
    if unread:
        names = ", ".join(f"{d.name} ({d.device_id})" for d in unread)
        return _refuse(RefusalReason.ACCOUNT_NOT_READ, finding, f"not read this pass: {names}")
    return None


def _thin_problem(finding: Finding, evidence: RepairEvidence) -> Refusal | None:
    thin = [
        f"{d.name} ({d.device_id}) button(s) {_buttons(slots)}"
        for d in evidence.account_devices
        if (slots := thin_in_service(evidence.account_readings[d.device_id].resolved()))
    ]
    if thin:
        detail = f"a copy of the account is thin, the account repair goes first: {'; '.join(thin)}"
        return _refuse(RefusalReason.COPY_THIN, finding, detail)
    return None


class _Sources:
    """Where each short button's bytes come from, and why one of them may not be written."""

    def __init__(
        self,
        finding: Finding,
        reading: SpeakerReading,
        slots: tuple[int, ...],
        *,
        evidence: RepairEvidence,
    ) -> None:
        self._finding = finding
        # A button the own copy still holds is written from that copy, never from the peers.
        self._own = compare_stored(reading.presets, reading.stored_rows or ()).missing_on_speaker
        self._slots = slots
        self._target = reading
        self._peers = tuple(d for d in evidence.account_devices if d.device_id != finding.subject)
        self._readings = {d.device_id: evidence.account_readings[d.device_id].resolved() for d in self._peers}
        self._presence = evidence.presence
        self.rows: tuple[StoredRow, ...] = ()
        self.from_peers: tuple[int, ...] = ()

    def problem(self) -> Refusal | None:
        """The first check a short button fails, naming every button that fails it; ``None`` when all pass.

        Fills :attr:`rows` (the row each button is written from, in button order) and
        :attr:`from_peers` once every button passed.
        """
        rows: dict[int, StoredRow] = {}
        own = tuple(s for s in self._slots if s in self._own)
        lost = tuple(s for s in self._slots if s not in self._own)
        for check in (
            lambda: self._own_rows(own, rows),
            lambda: self._peers_hold(own, rows),
            lambda: self._peer_rows(lost, rows),
            lambda: self._held_before(lost),
        ):
            problem = check()
            if problem is not None:
                return problem
        self.rows = tuple(rows[slot] for slot in sorted(rows))
        self.from_peers = lost
        return None

    def _own_rows(self, slots: tuple[int, ...], rows: dict[int, StoredRow]) -> Refusal | None:
        doubled = tuple(s for s in slots if len(_ok_rows(self._target, s)) != 1)
        if doubled:
            detail = f"button(s) {_buttons(doubled)} hold more than one OK row in the speaker's own copy"
            return _refuse(RefusalReason.BOTH_KINDS, self._finding, detail)
        rows.update({s: _ok_rows(self._target, s)[0] for s in slots})
        return None

    def _peers_hold(self, slots: tuple[int, ...], rows: Mapping[int, StoredRow]) -> Refusal | None:
        # Sharing may write the stored button to the other speakers of the account: a peer holding
        # another station there could be overwritten by a write the copy alone vouched for. A peer
        # lacking the button does not block (design 4.2, owner Q1): two speakers that lost one
        # button would otherwise refuse each other for good. Whether the share passes the store on
        # to it is not known (decloud documents sharing to speakers already holding the same
        # presets, or none); if it does not, the judge leaves it out (account_repair._on_buttons)
        # and it stays its own short, planned from its own copy by a later pass. The copy read
        # through each peer must still hold the station, as the re-read asks of it.
        for differs, said in (
            (_holds_another, "holds another station"),
            (_copy_lacks, "the copy read through it does not hold the station"),
        ):
            diverging = [
                f"{d.name} ({d.device_id}) button(s) {_buttons(differ)}"
                for d in self._peers
                if (differ := tuple(s for s in slots if differs(self._readings[d.device_id], rows[s])))
            ]
            if diverging:
                return _refuse(RefusalReason.ACCOUNT_DIVERGES, self._finding, f"{said}: {'; '.join(diverging)}")
        return None

    def _peer_rows(self, slots: tuple[int, ...], rows: dict[int, StoredRow]) -> Refusal | None:
        if slots and not self._peers:
            detail = f"button(s) {_buttons(slots)} have no other speaker to restore from"
            return _refuse(RefusalReason.NO_SOURCE, self._finding, detail)
        differ = tuple(s for s in slots if _peer_row(self._peers, self._readings, s) is None)
        if differ:
            detail = f"button(s) {_buttons(differ)} are not held alike by every other speaker and its copy"
            return _refuse(RefusalReason.ACCOUNT_DIVERGES, self._finding, detail)
        for slot in slots:
            row = _peer_row(self._peers, self._readings, slot)
            if row is not None:
                rows[slot] = row
        return None

    def _held_before(self, slots: tuple[int, ...]) -> Refusal | None:
        # The presence conditions are peer_restore's, the rule self-check counts by; this names
        # every button that fails the first of them, and for a missed pass every late peer.
        seen = self._presence.get(self._finding.subject)
        peers = tuple(self._presence.get(d.device_id) for d in self._peers)
        verdicts = {s: peer_restore(seen, s, peers) for s in slots}
        for verdict, reason, said in _HELD_REFUSALS:
            failing = tuple(s for s in slots if verdicts[s] is verdict)
            if failing:
                return _refuse(reason, self._finding, f"button(s) {_buttons(failing)} {said}")
        late_slots = tuple(s for s in slots if verdicts[s] is PeerRestore.PEER_MISSED_PASS)
        held: Mapping[int, SlotHeld] = {} if seen is None else seen.last_held
        missed = [
            f"{d.name} ({d.device_id}) button(s) {_buttons(late)}"
            for d in self._peers
            if (late := tuple(s for s in late_slots if not answered_since(self._presence.get(d.device_id), held[s].at)))
        ]
        if missed:
            detail = f"did not answer on every pass since the button was last held: {'; '.join(missed)}"
            return _refuse(RefusalReason.PEER_MISSED_PASS, self._finding, detail)
        return None


#: The presence verdicts that refuse with a per-button detail, in the order they are checked; a
#: missed pass is named per peer instead. No peer is refused before (``_peer_rows``), kept here so
#: the rule holds on its own.
_HELD_REFUSALS = (
    (PeerRestore.NO_PEER, RefusalReason.NO_SOURCE, "have no other speaker to restore from"),
    (PeerRestore.NEVER_HELD, RefusalReason.NO_SOURCE, "were never seen held on this speaker"),
    (PeerRestore.SET_DIFFERED, RefusalReason.SET_DIFFERED, "were last held in a set unlike the other speakers'"),
)


def _location_problem(finding: Finding, rows: tuple[StoredRow, ...], settings: RepairPlanSettings) -> Refusal | None:
    foreign = tuple(row.slot for row in rows if not shareable(row.location, settings.speaker_service))
    if foreign:
        detail = (
            f"button(s) {_buttons(foreign)} hold a location the account must not share (only the relative Orion "
            f"form, or the absolute one at {settings.speaker_service}, that decodes to a stream)"
        )
        return _refuse(RefusalReason.FOREIGN_LOCATION, finding, detail)
    return None


def _ok_rows(reading: SpeakerReading, slot: int) -> tuple[StoredRow, ...]:
    return tuple(row for row in reading.stored_rows or () if row.slot == slot and row.verdict is RowVerdict.OK)


def _held(reading: SpeakerReading, slot: int) -> StationKey | None:
    held = [StationKey.of_preset(preset) for preset in reading.presets if preset.slot == slot]
    return held[0] if len(held) == 1 else None


def _holds_another(reading: SpeakerReading, row: StoredRow) -> bool:
    # Something at the button that is not exactly the row's station: two entries there count too.
    held = [StationKey.of_preset(preset) for preset in reading.presets if preset.slot == row.slot]
    return bool(held) and held != [StationKey.of_row(row)]


def _copy_lacks(reading: SpeakerReading, row: StoredRow) -> bool:
    return all(StationKey.of_row(kept) != StationKey.of_row(row) for kept in _ok_rows(reading, row.slot))


def _peer_row(peers: tuple[DeviceRef, ...], readings: Mapping[str, SpeakerReading], slot: int) -> StoredRow | None:
    # The bytes written must be unambiguous: every peer's copy holds one OK row there, byte-equal,
    # and every peer's speaker holds that station.
    found: set[tuple[str, str]] = set()
    for device in peers:
        reading = readings[device.device_id]
        rows = _ok_rows(reading, slot)
        if len(rows) != 1 or _held(reading, slot) != StationKey.of_row(rows[0]):
            return None
        found.add((rows[0].location, rows[0].name))
    if len(found) != 1:
        return None
    return _ok_rows(readings[peers[0].device_id], slot)[0]


def _store(device: DeviceRef, row: StoredRow) -> RepairWrite:
    return RepairWrite(action=RepairAction.STORE, device=device, slot=row.slot, location=row.location, name=row.name)


def _refuse(reason: RefusalReason, finding: Finding, detail: str) -> Refusal:
    return Refusal(reason=reason, subject=finding.subject, detail=detail)


def _buttons(slots: tuple[int, ...]) -> str:
    return ", ".join(str(s) for s in slots)
