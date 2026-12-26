"""The state file's schema v1, and its mapping to and from the state the application runs on.

Every scalar is strict and nothing unknown is accepted: a document this watchdog did not write
the way it writes it is corrupt, not guessed at. Enum members are stored by value, times as epoch
seconds, and "never alerted" or "never read" as ``null``, never as 0 or ``""``. Keys are a list
(an ``AlertKey`` is two fields), sorted, so the same state always writes the same bytes.

Growing schema v1: a field added to it carries a default, so a file written before the field
existed still loads rather than being moved aside as corrupt (and last-known-good lost with it).
The fields without a default are the ones every v1 file has. A change an old file cannot be read
under by a default is schema v2.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses, FirstPassSummary, StoredState
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    NotHeldIn,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.ahead_note import AheadNote, NotedTime
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.digest import VersionChange
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.floor import HELD_SHOWN, HeldMessage, MessageFloor
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak
from soundtouch_watchdog.domain.presence import Presence, SlotHeld
from soundtouch_watchdog.domain.readings import DeviceRef, Preset, RowVerdict, StoredRow
from soundtouch_watchdog.domain.repair_types import AccountView, RepairResult, SpeakerView, StationKey
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["SCHEMA_VERSION", "StateDocument", "document_of", "state_of"]

#: The schema this module reads and writes; any other is corrupt, never migrated in place.
SCHEMA_VERSION: Literal[1] = 1


class _Stored(BaseModel, frozen=True, extra="forbid"):
    """A part of the state file: nothing unknown, nothing left out.

    Each subclass repeats the class keywords: pyright reads them per class, not inherited.
    """


class DeviceDoc(_Stored, frozen=True, extra="forbid"):
    """A ``DeviceRef``."""

    ip: StrictStr
    device_id: StrictStr
    name: StrictStr


class PresetDoc(_Stored, frozen=True, extra="forbid"):
    """A ``Preset``."""

    slot: StrictInt
    name: StrictStr
    source: StrictStr
    location: StrictStr
    stream: StrictStr


class BaselineDoc(_Stored, frozen=True, extra="forbid"):
    """A ``Baseline``."""

    device: DeviceDoc
    account: StrictStr
    presets: tuple[PresetDoc, ...]
    taken_at: StrictInt


class KeyDoc(_Stored, frozen=True, extra="forbid"):
    """An ``AlertKey`` and its ``KeyState``, flattened into one record."""

    kind: FindingKind
    subject: StrictStr
    streak: StrictInt
    first_seen_at: StrictInt
    last_seen_at: StrictInt
    subject_name: StrictStr
    detail: StrictStr
    accept_may_fix: StrictBool
    alerted: StrictBool
    last_alert_at: StrictInt | None
    confirm_at: StrictInt | None
    cleared_at: StrictInt | None
    # A key saved before owed alerts were kept has none: nothing was owed then.
    due_at: StrictInt | None = None


class VersionChangeDoc(_Stored, frozen=True, extra="forbid"):
    """A ``VersionChange``."""

    old: StrictStr
    new: StrictStr
    at: StrictInt


class FailingPassesDoc(_Stored, frozen=True, extra="forbid"):
    """A ``FailingPasses``; a count without the start of its streak, or the reverse, is corrupt."""

    consecutive: StrictInt = Field(default=0, ge=0)
    since: StrictInt | None = None
    reported: StrictInt | None = None

    @model_validator(mode="after")
    def _a_streak_has_a_start(self) -> FailingPassesDoc:
        if (self.consecutive == 0) != (self.since is None):
            raise ValueError("failing_passes.since is set exactly while passes are failing")
        return self


class CorruptNoticeDoc(_Stored, frozen=True, extra="forbid"):
    """A ``CorruptNotice``."""

    moved_to: StrictStr
    found_at: StrictInt


class FirstPassSummaryDoc(_Stored, frozen=True, extra="forbid"):
    """A ``FirstPassSummary``."""

    due_since: StrictInt | None = None
    delivered: StrictBool = False


class NotifierStreakDoc(_Stored, frozen=True, extra="forbid"):
    """A ``NotifierStreak``; a streak of no failures is not one, so it is corrupt."""

    failures: StrictInt = Field(ge=1)
    last_reason: StrictStr


class AheadNoteDoc(_Stored, frozen=True, extra="forbid"):
    """An ``AheadNote``."""

    since: StrictInt
    seen_at: StrictInt


class ClockRepairDoc(_Stored, frozen=True, extra="forbid"):
    """A ``ClockRepairRecord``; a result this watchdog does not name is corrupt."""

    at: StrictInt
    result: ClockRepairResult
    clock_before: StrictInt | None
    source: StrictStr | None
    clock_after: StrictInt | None
    detail: StrictStr
    reported: StrictBool
    # A record saved before a fix was kept apart has none.
    fix: StrictStr | None = None
    # A record saved before not-connected repeats were rate-limited has none: its next
    # not-connected attempt is reported.
    not_connected_reported_at: StrictInt | None = None
    # Written only while there is one (StateDocument.saved_form).
    ahead: AheadNoteDoc | None = None


class HeldMessageDoc(_Stored, frozen=True, extra="forbid"):
    """A ``HeldMessage``."""

    at: StrictInt
    subject: StrictStr


class MessageFloorDoc(_Stored, frozen=True, extra="forbid"):
    """A ``MessageFloor``; a count that cannot be the messages it names is corrupt."""

    last_sent_at: StrictInt | None = None
    held_count: StrictInt = Field(default=0, ge=0)
    held: tuple[HeldMessageDoc, ...] = Field(default=(), max_length=HELD_SHOWN)
    last_held_at: StrictInt | None = None

    @model_validator(mode="after")
    def _a_count_covers_its_names(self) -> MessageFloorDoc:
        if self.held_count < len(self.held) or (self.held_count == 0) != (self.last_held_at is None):
            raise ValueError("a floor's held_count, held and last_held_at disagree")
        return self


class StoredRowDoc(_Stored, frozen=True, extra="forbid"):
    """A ``StoredRow``; a verdict this watchdog does not name is corrupt."""

    index: StrictInt
    slot: StrictInt
    verdict: RowVerdict
    location: StrictStr
    name: StrictStr


class SlotSinceDoc(_Stored, frozen=True, extra="forbid"):
    """Since when one speaker's slot has been faulty: a list, since a JSON key is a string."""

    device_id: StrictStr
    slot: StrictInt
    since: StrictInt
    # Left out of the file while None (saved_form).
    ahead: AheadNoteDoc | None = None


class AccountViewDoc(_Stored, frozen=True, extra="forbid"):
    """An ``AccountView``; one the watchdog never writes is corrupt.

    The watchdog writes each speaker's presets and stored rows together, and a slot's time once,
    only for a speaker the view holds.
    """

    at: StrictInt
    presets: dict[str, tuple[PresetDoc, ...]]
    stored: dict[str, tuple[StoredRowDoc, ...]]
    slot_since: tuple[SlotSinceDoc, ...]
    # Left out of the file while None (saved_form).
    ahead: AheadNoteDoc | None = None

    @model_validator(mode="after")
    def _as_written(self) -> AccountViewDoc:
        if set(self.presets) != set(self.stored):
            raise ValueError("an account view holds presets and stored rows for different speakers")
        pairs = [(entry.device_id, entry.slot) for entry in self.slot_since]
        if len(set(pairs)) != len(pairs):
            raise ValueError("an account view holds a slot's time twice")
        if not {device_id for device_id, _ in pairs} <= set(self.presets):
            raise ValueError("an account view holds a slot's time for a speaker it does not hold")
        return self


class WrittenSlotDoc(_Stored, frozen=True, extra="forbid"):
    """A ``WrittenSlot``: the button, and its station as the name and what the location compares as."""

    slot: StrictInt
    name: StrictStr
    compares_as: StrictStr


class AccountRepairRecordDoc(_Stored, frozen=True, extra="forbid"):
    """An ``AccountRepairRecord``; a result this watchdog does not name, or a record it never writes, is corrupt.

    Never written: a refusal, and any shape ``AccountRepairRecord`` refuses to be built with (a
    speaker pending twice, or pending without its presets from before the write; a speaker pending
    after any result but ``not-verified``; writes on a dry run; presets before or after on a repair
    still in progress; an alert held for a repair that wrote nothing). ``looked_at``, ``reported``,
    ``holds_alert`` and ``account_speakers`` have defaults: records were written before they were
    kept, and such a record loads as never looked at, its report owed, no alert held, and, for a
    write-ahead record, no speakers named.
    """

    at: StrictInt
    result: RepairResult
    target: StrictStr
    writes: tuple[WrittenSlotDoc, ...]
    before: dict[str, tuple[PresetDoc, ...]]
    after: dict[str, tuple[PresetDoc, ...]]
    pending_verify: tuple[StrictStr, ...]
    detail: StrictStr
    looked_at: StrictInt | None = None
    reported: StrictBool = False
    holds_alert: StrictBool = False
    account_speakers: tuple[StrictStr, ...] = ()
    # Left out of the file for account-short (saved_form), so a file holding only adopts still
    # loads in the build before the short repair.
    kind: FindingKind = FindingKind.ACCOUNT_SHORT
    # Left out of the file while empty (saved_form): only a store that did not hold names any.
    not_held: dict[str, NotHeldIn] = Field(default_factory=lambda: {})
    # Left out of the file while None (saved_form).
    ahead: AheadNoteDoc | None = None

    @model_validator(mode="after")
    def _as_recorded(self) -> AccountRepairRecordDoc:
        if self.result is RepairResult.REFUSED:
            raise ValueError("a refused repair is never recorded")
        # The record's own rules are the ones a stored record is held to: building it here turns a
        # shape it refuses into this document's refusal, so the load moves the file aside instead
        # of failing on the conversion after it.
        _record(self)
        return self


class RepairLatchDoc(_Stored, frozen=True, extra="forbid"):
    """A ``RepairLatch``; a reason this watchdog does not name is corrupt."""

    since: StrictInt
    reason: LatchReason
    detail: StrictStr


class WedgeRecordDoc(_Stored, frozen=True, extra="forbid"):
    """A ``WedgeRecord``; a result this watchdog does not name, or a record it never writes, is corrupt."""

    at: StrictInt
    name: StrictStr
    account: StrictStr | None
    result: WedgeResult
    after: AfterPress | None
    playing_device: StrictStr
    detail: StrictStr
    reported: StrictBool
    released: StrictBool
    dry_reads: StrictBool
    # Left out of the file while None (saved_form).
    ahead: AheadNoteDoc | None = None

    @model_validator(mode="after")
    def _as_recorded(self) -> WedgeRecordDoc:
        # The record's own rules are the ones a stored record is held to, as for an account repair.
        _wedge(self)
        return self


class SlotHeldDoc(_Stored, frozen=True, extra="forbid"):
    """One button's last held pass of one speaker: a list entry, since a JSON key is a string."""

    slot: StrictInt
    at: StrictInt
    matched: StrictBool


class PresenceDoc(_Stored, frozen=True, extra="forbid"):
    """A ``Presence``; a button held twice is corrupt."""

    last_held: tuple[SlotHeldDoc, ...]
    answering_since: StrictInt | None

    @model_validator(mode="after")
    def _one_pass_per_button(self) -> PresenceDoc:
        slots = [entry.slot for entry in self.last_held]
        if len(set(slots)) != len(slots):
            raise ValueError("a presence holds a button's pass twice")
        return self


class AccountRepairsDoc(_Stored, frozen=True, extra="forbid"):
    """The ``AccountRepairs``: every account's last repair, every account view, the latch, every press and presence."""

    records: dict[str, AccountRepairRecordDoc] = Field(default_factory=lambda: {})
    views: dict[str, AccountViewDoc] = Field(default_factory=lambda: {})
    latch: RepairLatchDoc | None = None
    # A file saved before the wedge repair existed has none: no speaker was pressed.
    wedges: dict[str, WedgeRecordDoc] = Field(default_factory=lambda: {})
    # A file saved before the short repair existed has none: no speaker was watched for it.
    presence: dict[str, PresenceDoc] = Field(default_factory=lambda: {})


#: Nothing repaired, nothing seen, not latched: the default a file without the key loads with.
_NO_ACCOUNT_REPAIRS = AccountRepairsDoc()


class StateDocument(_Stored, frozen=True, extra="forbid"):
    """The whole state file."""

    schema_version: Literal[1]
    last_pass_at: StrictInt | None
    service_version: StrictStr | None
    version_change: VersionChangeDoc | None
    keys: tuple[KeyDoc, ...]
    baselines: dict[str, BaselineDoc]
    last_seen: dict[str, tuple[PresetDoc, ...]]
    failing_passes: FailingPassesDoc = FailingPassesDoc()
    corrupt_notice: CorruptNoticeDoc | None = None
    first_pass_summary: FirstPassSummaryDoc = FirstPassSummaryDoc()
    notifier_health: dict[str, NotifierStreakDoc] = Field(default_factory=lambda: {})
    clock_repairs: dict[str, ClockRepairDoc] = Field(default_factory=lambda: {})
    # A file saved before the hourly floor existed has none: every notifier's floor is open.
    message_floors: dict[str, MessageFloorDoc] = Field(default_factory=lambda: {})
    # A file saved before account repair existed has none: nothing repaired, nothing seen, not latched.
    account_repairs: AccountRepairsDoc = _NO_ACCOUNT_REPAIRS
    # A file saved before the Wi-Fi sample database was checked has none: none was moved aside.
    db_corrupt_notice: CorruptNoticeDoc | None = None
    # A file saved before settings could be changed at run time has none: none was moved aside.
    settings_corrupt_notice: CorruptNoticeDoc | None = None
    # A file saved before the start message had a floor of its own has none: every start floor is open.
    start_floors: dict[str, MessageFloorDoc] = Field(default_factory=lambda: {})
    # A file saved before the daily Wi-Fi report existed has none: no day was settled.
    wifi_reported_day: date | None = None

    def saved_form(self) -> dict[str, Any]:
        """The JSON object the state file holds for this document.

        ``db_corrupt_notice`` is left out while no damaged database waits to be reported,
        ``settings_corrupt_notice`` while no damaged settings file does,
        ``start_floors`` while no notifier was sent or held a start message, ``wifi_reported_day``
        while no pass ever ran with Wi-Fi sampling on,
        ``account_repairs`` while it holds nothing, its ``wedges`` while no speaker was pressed,
        its ``presence`` while the short repair keeps none, a record's ``kind`` while it is
        ``account-short`` and its ``not_held`` while it names no speaker, and the ``ahead`` of a
        clock repair, a record, a wedge or a view while no pass has seen it dated after the host's
        clock. The builds before
        each of them read the file with ``extra="forbid"``, so a file carrying such a key, even
        empty, would be set aside as corrupt after a rollback to them; loading supplies the default
        again. The keys are excluded by name: ``exclude_defaults`` would also drop the defaulted
        fields those builds always write.

        Returns:
            The document dumped in JSON mode, without each key above while it is empty.

        Examples:
            >>> saved = document_of(StoredState.fresh()).saved_form()
            >>> "account_repairs" in saved, "db_corrupt_notice" in saved, "start_floors" in saved
            (False, False, False)
            >>> sorted(saved)[:3]
            ['baselines', 'clock_repairs', 'corrupt_notice']
        """
        left_out: dict[str, Any] = {"db_corrupt_notice": True} if self.db_corrupt_notice is None else {}
        if self.settings_corrupt_notice is None:
            left_out["settings_corrupt_notice"] = True
        if not self.start_floors:
            left_out["start_floors"] = True
        if self.wifi_reported_day is None:
            left_out["wifi_reported_day"] = True
        left_out["clock_repairs"] = {
            device_id: {"ahead"} for device_id, doc in self.clock_repairs.items() if doc.ahead is None
        }
        left_out["account_repairs"] = _repairs_left_out(self.account_repairs)
        return self.model_dump(mode="json", exclude=left_out)

    @field_validator("wifi_reported_day", mode="before")
    @classmethod
    def _a_day_as_written(cls, value: object) -> object:
        # A plain date field also takes a number of days or seconds, which this file never holds.
        if value is None or isinstance(value, date):
            return value
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError('must be a day as "YYYY-MM-DD"')
        return date.fromisoformat(value)

    @model_validator(mode="after")
    def _one_record_per_key(self) -> StateDocument:
        keys = [(key.kind, key.subject) for key in self.keys]
        if len(set(keys)) != len(keys):
            raise ValueError("a key is recorded twice")
        return self

    @model_validator(mode="after")
    def _each_baseline_under_its_own_speaker(self) -> StateDocument:
        misfiled = sorted(device_id for device_id, doc in self.baselines.items() if doc.device.device_id != device_id)
        if misfiled:
            raise ValueError(f"a baseline is filed under another speaker's device id: {misfiled}")
        return self


def _repairs_left_out(repairs: AccountRepairsDoc) -> dict[str, Any] | bool:
    """What of ``account_repairs`` the saved form leaves out: all of it while it is empty."""
    if repairs == _NO_ACCOUNT_REPAIRS:
        return True
    left_out: dict[str, Any] = {
        key: True for key, held in (("wedges", repairs.wedges), ("presence", repairs.presence)) if not held
    }
    left_out["records"] = {account: _left_out_of(record) for account, record in repairs.records.items()}
    left_out["views"] = {account: _left_out_of_view(view) for account, view in repairs.views.items()}
    if repairs.wedges:
        left_out["wedges"] = {device_id: {"ahead"} for device_id, w in repairs.wedges.items() if w.ahead is None}
    return left_out


def _left_out_of_view(view: AccountViewDoc) -> dict[str, Any]:
    left_out: dict[str, Any] = {
        "slot_since": {index: {"ahead"} for index, entry in enumerate(view.slot_since) if entry.ahead is None}
    }
    if view.ahead is None:
        left_out["ahead"] = True
    return left_out


def document_of(state: StoredState) -> StateDocument:
    """The document that stores ``state``.

    Examples:
        >>> document_of(StoredState.fresh()).model_dump()["keys"]
        ()
    """
    watch = state.watch
    change = state.version_change
    failing = state.failing_passes
    summary = state.first_pass_summary
    return StateDocument(
        schema_version=SCHEMA_VERSION,
        last_pass_at=watch.last_pass_at,
        service_version=state.service_version,
        version_change=None if change is None else VersionChangeDoc(old=change.old, new=change.new, at=change.at),
        keys=tuple(_key_doc(key, watch.keys[key]) for key in sorted(watch.keys)),
        baselines={device_id: _baseline_doc(watch.baselines[device_id]) for device_id in sorted(watch.baselines)},
        last_seen={
            device_id: tuple(_preset_doc(p) for p in watch.last_seen[device_id])
            for device_id in sorted(watch.last_seen)
        },
        failing_passes=FailingPassesDoc(
            consecutive=failing.consecutive, since=failing.since, reported=failing.reported
        ),
        corrupt_notice=_notice_doc(state.corrupt_notice),
        first_pass_summary=FirstPassSummaryDoc(due_since=summary.due_since, delivered=summary.delivered),
        notifier_health={
            name: NotifierStreakDoc(failures=streak.failures, last_reason=streak.last_reason)
            for name, streak in state.notifier_health.streaks.items()
        },
        # StoredState keeps these three in key order already, so the file is too.
        clock_repairs={device_id: _clock_repair_doc(record) for device_id, record in state.clock_repairs.items()},
        message_floors={name: _floor_doc(floor) for name, floor in state.message_floors.items()},
        account_repairs=_account_repairs_doc(state.account_repairs),
        db_corrupt_notice=_notice_doc(state.db_corrupt_notice),
        settings_corrupt_notice=_notice_doc(state.settings_corrupt_notice),
        start_floors={name: _floor_doc(floor) for name, floor in state.start_floors.items()},
        wifi_reported_day=state.wifi_reported_day,
    )


def state_of(document: StateDocument) -> StoredState:
    """The state ``document`` stores.

    Examples:
        >>> state_of(document_of(StoredState.fresh())) == StoredState.fresh()
        True
    """
    change = document.version_change
    failing = document.failing_passes
    summary = document.first_pass_summary
    watch = WatchState(
        keys={AlertKey(doc.kind, doc.subject): _key_state(doc) for doc in document.keys},
        baselines={device_id: _baseline(doc) for device_id, doc in document.baselines.items()},
        last_seen={device_id: tuple(_preset(p) for p in presets) for device_id, presets in document.last_seen.items()},
        last_pass_at=document.last_pass_at,
    )
    return StoredState(
        watch=watch,
        service_version=document.service_version,
        version_change=None if change is None else VersionChange(old=change.old, new=change.new, at=change.at),
        failing_passes=FailingPasses(consecutive=failing.consecutive, since=failing.since, reported=failing.reported),
        corrupt_notice=_notice(document.corrupt_notice),
        first_pass_summary=FirstPassSummary(due_since=summary.due_since, delivered=summary.delivered),
        notifier_health=NotifierHealth(
            streaks={
                name: NotifierStreak(failures=doc.failures, last_reason=doc.last_reason)
                for name, doc in document.notifier_health.items()
            }
        ),
        clock_repairs={device_id: _clock_repair(doc) for device_id, doc in document.clock_repairs.items()},
        message_floors={name: _floor(doc) for name, doc in document.message_floors.items()},
        start_floors={name: _floor(doc) for name, doc in document.start_floors.items()},
        account_repairs=_account_repairs(document.account_repairs),
        db_corrupt_notice=_notice(document.db_corrupt_notice),
        settings_corrupt_notice=_notice(document.settings_corrupt_notice),
        wifi_reported_day=document.wifi_reported_day,
    )


def _key_doc(key: AlertKey, state: KeyState) -> KeyDoc:
    return KeyDoc(
        kind=key.kind,
        subject=key.subject,
        streak=state.streak,
        first_seen_at=state.first_seen_at,
        last_seen_at=state.last_seen_at,
        subject_name=state.subject_name,
        detail=state.detail,
        accept_may_fix=state.accept_may_fix,
        alerted=state.alerted,
        last_alert_at=state.last_alert_at,
        confirm_at=state.confirm_at,
        cleared_at=state.cleared_at,
        due_at=state.due_at,
    )


def _key_state(doc: KeyDoc) -> KeyState:
    return KeyState(
        streak=doc.streak,
        first_seen_at=doc.first_seen_at,
        last_seen_at=doc.last_seen_at,
        subject_name=doc.subject_name,
        detail=doc.detail,
        accept_may_fix=doc.accept_may_fix,
        alerted=doc.alerted,
        last_alert_at=doc.last_alert_at,
        confirm_at=doc.confirm_at,
        cleared_at=doc.cleared_at,
        due_at=doc.due_at,
    )


def _baseline_doc(baseline: Baseline) -> BaselineDoc:
    device = baseline.device
    return BaselineDoc(
        device=DeviceDoc(ip=device.ip, device_id=device.device_id, name=device.name),
        account=baseline.account,
        presets=tuple(_preset_doc(p) for p in baseline.presets),
        taken_at=baseline.taken_at,
    )


def _baseline(doc: BaselineDoc) -> Baseline:
    device = DeviceRef(ip=doc.device.ip, device_id=doc.device.device_id, name=doc.device.name)
    return Baseline(
        device=device, account=doc.account, presets=tuple(_preset(p) for p in doc.presets), taken_at=doc.taken_at
    )


def _preset_doc(preset: Preset) -> PresetDoc:
    return PresetDoc(
        slot=preset.slot, name=preset.name, source=preset.source, location=preset.location, stream=preset.stream
    )


def _preset(doc: PresetDoc) -> Preset:
    return Preset(slot=doc.slot, name=doc.name, source=doc.source, location=doc.location, stream=doc.stream)


def _clock_repair_doc(record: ClockRepairRecord) -> ClockRepairDoc:
    return ClockRepairDoc(
        at=record.at,
        result=record.result,
        clock_before=record.clock_before,
        source=record.source,
        clock_after=record.clock_after,
        detail=record.detail,
        reported=record.reported,
        fix=record.fix,
        not_connected_reported_at=record.not_connected_reported_at,
        ahead=_note_doc(record.ahead),
    )


def _clock_repair(doc: ClockRepairDoc) -> ClockRepairRecord:
    return ClockRepairRecord(
        at=doc.at,
        result=doc.result,
        clock_before=doc.clock_before,
        source=doc.source,
        clock_after=doc.clock_after,
        detail=doc.detail,
        reported=doc.reported,
        fix=doc.fix,
        not_connected_reported_at=doc.not_connected_reported_at,
        ahead=_note(doc.ahead),
    )


def _note_doc(note: AheadNote | None) -> AheadNoteDoc | None:
    return None if note is None else AheadNoteDoc(since=note.since, seen_at=note.seen_at)


def _note(doc: AheadNoteDoc | None) -> AheadNote | None:
    return None if doc is None else AheadNote(since=doc.since, seen_at=doc.seen_at)


def _floor_doc(floor: MessageFloor) -> MessageFloorDoc:
    return MessageFloorDoc(
        last_sent_at=floor.last_sent_at,
        held_count=floor.held_count,
        held=tuple(HeldMessageDoc(at=h.at, subject=h.subject) for h in floor.held),
        last_held_at=floor.last_held_at,
    )


def _floor(doc: MessageFloorDoc) -> MessageFloor:
    return MessageFloor(
        last_sent_at=doc.last_sent_at,
        held_count=doc.held_count,
        held=tuple(HeldMessage(at=h.at, subject=h.subject) for h in doc.held),
        last_held_at=doc.last_held_at,
    )


def _notice_doc(notice: CorruptNotice | None) -> CorruptNoticeDoc | None:
    return None if notice is None else CorruptNoticeDoc(moved_to=str(notice.moved_to), found_at=notice.found_at)


def _notice(doc: CorruptNoticeDoc | None) -> CorruptNotice | None:
    return None if doc is None else CorruptNotice(moved_to=Path(doc.moved_to), found_at=doc.found_at)


def _account_repairs_doc(repairs: AccountRepairs) -> AccountRepairsDoc:
    latch = repairs.latch
    return AccountRepairsDoc(
        records={account: _record_doc(record) for account, record in repairs.records.items()},
        views={account: _view_doc(view) for account, view in repairs.views.items()},
        latch=None if latch is None else RepairLatchDoc(since=latch.since, reason=latch.reason, detail=latch.detail),
        wedges={device_id: _wedge_doc(record) for device_id, record in repairs.wedges.items()},
        presence={device_id: _presence_doc(seen) for device_id, seen in repairs.presence.items()},
    )


def _account_repairs(doc: AccountRepairsDoc) -> AccountRepairs:
    latch = doc.latch
    return AccountRepairs(
        records={account: _record(record) for account, record in doc.records.items()},
        views={account: _view(view) for account, view in doc.views.items()},
        latch=None if latch is None else RepairLatch(since=latch.since, reason=latch.reason, detail=latch.detail),
        wedges={device_id: _wedge(record) for device_id, record in doc.wedges.items()},
        presence={device_id: _presence(seen) for device_id, seen in doc.presence.items()},
    )


def _presence_doc(seen: Presence) -> PresenceDoc:
    held = tuple(SlotHeldDoc(slot=slot, at=pair.at, matched=pair.matched) for slot, pair in seen.last_held.items())
    return PresenceDoc(last_held=held, answering_since=seen.answering_since)


def _presence(doc: PresenceDoc) -> Presence:
    held = {entry.slot: SlotHeld(at=entry.at, matched=entry.matched) for entry in doc.last_held}
    return Presence(held, doc.answering_since)


def _wedge_doc(record: WedgeRecord) -> WedgeRecordDoc:
    return WedgeRecordDoc(
        at=record.at,
        name=record.name,
        account=record.account,
        result=record.result,
        after=record.after,
        playing_device=record.playing_device,
        detail=record.detail,
        reported=record.reported,
        released=record.released,
        dry_reads=record.dry_reads,
        ahead=_note_doc(record.ahead),
    )


def _wedge(doc: WedgeRecordDoc) -> WedgeRecord:
    return WedgeRecord(
        at=doc.at,
        name=doc.name,
        account=doc.account,
        result=doc.result,
        after=doc.after,
        playing_device=doc.playing_device,
        detail=doc.detail,
        reported=doc.reported,
        released=doc.released,
        dry_reads=doc.dry_reads,
        ahead=_note(doc.ahead),
    )


def _record_doc(record: AccountRepairRecord) -> AccountRepairRecordDoc:
    return AccountRepairRecordDoc(
        at=record.at,
        result=record.result,
        target=record.target,
        writes=tuple(
            WrittenSlotDoc(slot=w.slot, name=w.station.name, compares_as=w.station.compares_as) for w in record.writes
        ),
        before=_presets_doc(record.before),
        after=_presets_doc(record.after),
        pending_verify=record.pending_verify,
        detail=record.detail,
        looked_at=record.looked_at,
        reported=record.reported,
        holds_alert=record.holds_alert,
        account_speakers=record.account_speakers,
        kind=record.kind,
        not_held=dict(record.not_held),
        ahead=_note_doc(record.ahead),
    )


def _left_out_of(record: AccountRepairRecordDoc) -> set[str]:
    # The keys a record leaves out of the file: those an adopt's record never wrote before the
    # short repair, so a file holding only adopts loads in the build before it, and the note no
    # record had before it was kept.
    left_out = {
        "kind": record.kind is FindingKind.ACCOUNT_SHORT,
        "not_held": not record.not_held,
        "ahead": record.ahead is None,
    }
    return {key for key, empty in left_out.items() if empty}


def _record(doc: AccountRepairRecordDoc) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=doc.at,
        result=doc.result,
        target=doc.target,
        writes=tuple(
            WrittenSlot(slot=w.slot, station=StationKey(compares_as=w.compares_as, name=w.name)) for w in doc.writes
        ),
        before=_presets(doc.before),
        after=_presets(doc.after),
        pending_verify=doc.pending_verify,
        detail=doc.detail,
        looked_at=doc.looked_at,
        reported=doc.reported,
        holds_alert=doc.holds_alert,
        account_speakers=doc.account_speakers,
        kind=doc.kind,
        not_held=doc.not_held,
        ahead=_note(doc.ahead),
    )


def _presets_doc(presets: Mapping[str, tuple[Preset, ...]]) -> dict[str, tuple[PresetDoc, ...]]:
    return {device_id: tuple(_preset_doc(p) for p in presets[device_id]) for device_id in sorted(presets)}


def _presets(docs: Mapping[str, tuple[PresetDoc, ...]]) -> dict[str, tuple[Preset, ...]]:
    return {device_id: tuple(_preset(p) for p in presets) for device_id, presets in docs.items()}


def _view_doc(view: AccountView) -> AccountViewDoc:
    speakers = view.speakers
    return AccountViewDoc(
        at=view.since.own,
        presets={device_id: tuple(_preset_doc(p) for p in speaker.presets) for device_id, speaker in speakers.items()},
        stored={device_id: tuple(_row_doc(r) for r in speaker.stored) for device_id, speaker in speakers.items()},
        slot_since=tuple(
            SlotSinceDoc(device_id=device_id, slot=slot, since=since.own, ahead=_note_doc(since.ahead))
            for device_id, speaker in speakers.items()
            for slot, since in speaker.slot_since.items()
        ),
        ahead=_note_doc(view.since.ahead),
    )


def _view(doc: AccountViewDoc) -> AccountView:
    slot_since: dict[str, dict[int, NotedTime]] = {}
    for entry in doc.slot_since:
        slot_since.setdefault(entry.device_id, {})[entry.slot] = NotedTime(entry.since, _note(entry.ahead))
    speakers = {
        device_id: SpeakerView(
            presets=tuple(_preset(p) for p in presets),
            stored=tuple(_row(r) for r in doc.stored[device_id]),
            slot_since=slot_since.get(device_id, {}),
        )
        for device_id, presets in doc.presets.items()
    }
    return AccountView(NotedTime(doc.at, _note(doc.ahead)), speakers)


def _row_doc(row: StoredRow) -> StoredRowDoc:
    return StoredRowDoc(index=row.index, slot=row.slot, verdict=row.verdict, location=row.location, name=row.name)


def _row(doc: StoredRowDoc) -> StoredRow:
    return StoredRow(index=doc.index, slot=doc.slot, verdict=doc.verdict, location=doc.location, name=doc.name)
