"""What ``serve`` knows right now, as one value another thread may read at any time.

The loop builds a :class:`LiveStatus` after each completed pass and swaps it into the
:class:`StatusBoard`. A reader takes what is there: it never waits for the state lock, never opens
the state file and never sees half a pass.

The page that shows it has no login, so nothing here is a secret: no mail address, no topic, no
text a mail server or a push service answered with, and every URL cut to its host, since a stream's
can carry a listener's key.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from ..domain.findings import FindingKind, station_subject
from ..domain.message_part import MessagePart
from ..domain.readings import ServiceStatus
from ..domain.text import clip, cut_at_url, without_url_secrets
from .state import FailingPasses

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from ..domain.account_repair import LatchReason
    from ..domain.clock_repair import ClockRepairResult
    from ..domain.readings import Preset, SiteReading, SpeakerReading
    from ..domain.repair_types import RepairResult
    from ..domain.watch import AlertKey, KeyState
    from ..domain.wedge_repair import WedgeResult
    from .state import CorruptNotice, StoredState, VersionChange
    from .watch_pass import PassConfig, PassKind, PassOutcome

__all__ = [
    "FINDINGS_SHOWN",
    "NAME_CHARS",
    "PRESETS_SHOWN",
    "TEXT_CHARS",
    "LiveFinding",
    "LiveMessages",
    "LivePreset",
    "LiveRepair",
    "LiveService",
    "LiveSpeaker",
    "LiveStatus",
    "LiveView",
    "ServedSite",
    "Standing",
    "StatusBoard",
    "WhoKnows",
    "live_status",
    "shown_name",
]

#: The most characters shown of a name, an id, an address, a source or a version, and of a text.
#: A peer chooses how much it sends, and one of them must not fill the answer for the whole site.
NAME_CHARS: Final = 100
TEXT_CHARS: Final = 300
#: The most buttons shown of one speaker. It has six.
PRESETS_SHOWN: Final = 12
#: The most faults shown. A speaker may hold any number of buttons, and each can be a dead station.
FINDINGS_SHOWN: Final = 50


class Standing(StrEnum):
    """What became of a fault's alert."""

    #: An alert went out for it.
    REPORTED = "reported"
    #: Its alert is due and no notifier has taken it yet.
    OWED = "owed"
    #: Its alert waits for a second look.
    CONFIRMING = "confirming"
    #: Seen, and not yet often enough, too soon after its last alert, or put off because the
    #: speaker's ``wifi-link`` alert already tells of it.
    WATCHED = "watched"
    #: No notifier is sent this kind.
    NOT_SENT = "not-sent"
    #: Worth showing; it never alerts.
    INFORMATION = "information"


class WhoKnows(StrEnum):
    """Who names a speaker."""

    BOTH = "both"
    #: AfterTouch does not list it; the watchdog reads it where it last answered.
    WATCHDOG_ONLY = "watchdog-only"
    #: AfterTouch lists it; the watchdog has never seen it healthy and it does not answer.
    SERVICE_ONLY = "service-only"
    #: AfterTouch's list could not be read, or was empty.
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveFinding:
    """One fault that stands now.

    Attributes:
        kind: What is wrong.
        subject: Who it is wrong with, as ``Finding.subject`` names it, a station's URL cut to its host.
        name: What a person calls the subject.
        detail: What was measured, up to the host of the first URL in it; empty where it may quote
            what a notifier's server answered.
        since: Epoch seconds of the first pass that found it.
        standing: What became of its alert.
        fix: What the owner can do about it.
    """

    kind: FindingKind
    subject: str
    name: str
    detail: str
    since: int
    standing: Standing
    fix: str


@dataclass(frozen=True, slots=True)
class LivePreset:
    """One button: its number, its station and where that plays from."""

    slot: int
    name: str
    source: str


@dataclass(frozen=True, slots=True)
class LiveRepair:
    """A repair on a speaker.

    Attributes:
        kind: The fault it was for.
        at: Epoch seconds it started.
        result: How it ended, by its own kind's words.
    """

    kind: FindingKind
    at: int
    result: RepairResult | ClockRepairResult | WedgeResult


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveSpeaker:
    """One speaker as the pass read it.

    Attributes:
        device_id: Its id; its address while nobody knows the id.
        name: Its name.
        ip: The address it was read at.
        known_by: Who names it.
        reachable: It answered.
        error: Why it did not; empty when it did.
        read_at: Epoch seconds of the reading.
        radio_ready: It can play internet radio; ``None`` when it did not answer.
        wedged: It answers and cannot play; ``None`` when it did not answer.
        source: What it plays from; ``None`` when it named nothing.
        presets: Its buttons; while it does not answer, those of its last reading that found it ready to
            play, and ``None`` when there was none.
        presets_read: The buttons are from this reading.
        clock_offset_s: Its clock less the watchdog's, in seconds; ``None`` when it was not read.
        last_good_at: Epoch seconds it was last seen healthy; ``None`` for never.
        repairs: Its last clock repair, its last power press, and the last preset repair of its
            account where that was on this speaker; newest first. The state keeps one preset
            repair for each account, so a later one, on any of its speakers, takes its place.
    """

    device_id: str
    name: str
    ip: str
    known_by: WhoKnows
    reachable: bool
    error: str
    read_at: int
    radio_ready: bool | None
    wedged: bool | None
    source: str | None
    presets: tuple[LivePreset, ...] | None
    presets_read: bool
    clock_offset_s: int | None
    last_good_at: int | None
    repairs: tuple[LiveRepair, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveService:
    """The AfterTouch service.

    Attributes:
        status: Whether it answered.
        version: The version it last named; ``None`` before one was read.
        error: Why it did not answer; empty when it did.
        changed: Its latest version change; ``None`` when none is known.
        unreadable_entries: Entries of its device list that name no address; ``None`` when it was not read.
    """

    status: ServiceStatus
    version: str | None
    error: str
    changed: VersionChange | None
    unreadable_entries: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveMessages:
    """Whether the owner is told of anything.

    Attributes:
        silent: No notifier is sent anything.
        not_sent: Kinds that would alert and that no notifier is sent, in name order.
        alerts_off: No notifier is sent an alert of any kind.
        failing_passes_off: No notifier is told when the watchdog's own passes fail.
        damaged_data_off: No notifier is told when stored data was damaged.
        failing: Notifiers whose latest deliveries failed, with how many in a row, in name order.
    """

    silent: bool
    not_sent: tuple[FindingKind, ...]
    alerts_off: bool
    failing_passes_off: bool
    damaged_data_off: bool
    failing: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveStatus:
    """What one completed pass left.

    Attributes:
        site: The site's name.
        pass_kind: The pass.
        pass_at: Epoch seconds it started.
        pass_duration_s: Seconds it took.
        site_pass_s: Seconds between two site passes.
        findings: The faults that stand, by kind and subject, at most :data:`FINDINGS_SHOWN`. When
            there are more, those of the site and of each speaker take turns.
        finding_count: How many stand in all.
        speakers: Every speaker, by name.
        service: The AfterTouch service.
        messages: Whether the owner is told.
        repairs_stopped: Why the preset and power-press repairs are stopped, and since when; ``None``
            while they are not. The clock repair goes on.
        repairs_paused: Kinds not repaired because no one notifier is sent both their alert and the
            repair reports since a setting was changed at run time.
        state_replaced_at: Epoch seconds a damaged state file was found that no message told of yet.
        samples_replaced_at: The same for the Wi-Fi sample database.
        settings_replaced_at: The same for the settings changed at run time.
    """

    site: str
    pass_kind: PassKind
    pass_at: int
    pass_duration_s: float
    site_pass_s: int
    findings: tuple[LiveFinding, ...]
    finding_count: int
    speakers: tuple[LiveSpeaker, ...]
    service: LiveService
    messages: LiveMessages
    repairs_stopped: tuple[LatchReason, int] | None
    repairs_paused: tuple[FindingKind, ...]
    state_replaced_at: int | None
    samples_replaced_at: int | None
    settings_replaced_at: int | None


def live_status(
    outcome: PassOutcome,
    state: StoredState,
    *,
    passes: PassConfig,
    site_pass_s: int,
    paused_repairs: tuple[FindingKind, ...] = (),
) -> LiveStatus:
    """What to show after a pass.

    Args:
        outcome: The pass.
        state: The state as its delivery left it, which knows whether the alerts went out;
            ``outcome.state`` is from before.
        passes: What the pass ran on: the site's name and who is sent what.
        site_pass_s: Seconds between two site passes.
        paused_repairs: The kinds not repaired because nobody would hear of it.
    """
    latch = state.account_repairs.latch
    unrouted = passes.routing.unrouted_kinds()
    # The keys, not the pass's findings: a site pass probes no station, and the fault the last
    # station pass found stands on in them. A key without a streak is kept for its cooldown alone.
    standing = [key for key, held in state.watch.keys.items() if held.streak]
    return LiveStatus(
        site=passes.site,
        pass_kind=outcome.kind,
        pass_at=outcome.now,
        pass_duration_s=outcome.duration_s,
        site_pass_s=site_pass_s,
        findings=tuple(
            _finding(key, state.watch.keys[key], unrouted) for key in _shared_out(standing, outcome.site, state)
        ),
        finding_count=len(standing),
        speakers=tuple(
            sorted(
                (_speaker(each, outcome.site, state, now=outcome.now) for each in _once(outcome.site.speakers)),
                key=lambda speaker: (speaker.name, speaker.device_id),
            )
        ),
        service=_service(outcome.site, state),
        messages=LiveMessages(
            silent=passes.routing.sends_nothing,
            not_sent=tuple(sorted(unrouted)),
            alerts_off=passes.routing.reaches_nobody(MessagePart.ALERTS),
            failing_passes_off=passes.routing.reaches_nobody(MessagePart.FAILING_PASSES),
            damaged_data_off=passes.routing.reaches_nobody(MessagePart.CORRUPT_STATE),
            failing=tuple(sorted((name, each.failures) for name, each in state.notifier_health.streaks.items())),
        ),
        repairs_stopped=None if latch is None else (latch.reason, latch.since),
        repairs_paused=tuple(sorted(paused_repairs)),
        state_replaced_at=_found_at(state.corrupt_notice),
        samples_replaced_at=_found_at(state.db_corrupt_notice),
        settings_replaced_at=_found_at(state.settings_corrupt_notice),
    )


def shown_name(text: str) -> str:
    """A name, an id, an address, a source or a version a peer gave, as a page without a login may show it.

    Args:
        text: What the peer gave.

    Returns:
        ``text`` up to the host of the first URL in it, and at most :data:`NAME_CHARS` characters.

    Examples:
        >>> shown_name("Speaker 1"), shown_name("http://radio.example/a?key=1")
        ('Speaker 1', 'http://radio.example/...')
        >>> len(shown_name("x" * 5000))
        100
    """
    return clip(cut_at_url(text), NAME_CHARS)


def _found_at(notice: CorruptNotice | None) -> int | None:
    return None if notice is None else notice.found_at


def _shared_out(keys: Iterable[AlertKey], site: SiteReading, state: StoredState) -> list[AlertKey]:
    """At most :data:`FINDINGS_SHOWN` of ``keys``, in order; the site's kinds and the speakers take turns."""
    holders = _station_holders(site, state)
    turns: Counter[str] = Counter()
    ranked: list[tuple[int, bool, AlertKey]] = []
    for key in sorted(keys, key=lambda each: (not each.kind.alerts, each)):
        speaker = key.subject if key.names_a_speaker else holders.get(key.subject)
        whose = f"kind:{key.kind}" if speaker is None else f"speaker:{speaker}"
        ranked.append((turns[whose], speaker is not None, key))
        turns[whose] += 1
    return sorted(key for _, _, key in sorted(ranked)[:FINDINGS_SHOWN])


def _station_holders(site: SiteReading, state: StoredState) -> dict[str, str]:
    """Which speaker each station's fault counts for, by the fault's subject.

    Of several that hold the station it is the one with the fewest buttons: a speaker that names its
    neighbour's stations among hundreds of its own does not take the neighbour's turns with them.
    """
    held = {each.device.device_id: _buttons(each, state) or () for each in site.speakers}
    return {
        station_subject(preset.stream): device_id
        for device_id, presets in sorted(held.items(), key=lambda item: -len(item[1]))
        for preset in presets
        if preset.stream
    }


def _finding(key: AlertKey, held: KeyState, unrouted: frozenset[FindingKind]) -> LiveFinding:
    return LiveFinding(
        kind=key.kind,
        subject=shown_name(key.subject),
        # A station no button holds is named by its URL.
        name=shown_name(held.subject_name),
        # A mail server's or a push service's answer can quote an address or a topic. The rest
        # may hold a name or an entry somebody gave, whose URL has no end to be found by.
        detail="" if key.kind is FindingKind.NOTIFIER_FAILING else clip(cut_at_url(held.detail), TEXT_CHARS),
        since=held.first_seen_at,
        standing=_standing(key.kind, held, unrouted),
        fix=key.kind.fix,
    )


def _standing(kind: FindingKind, held: KeyState, unrouted: frozenset[FindingKind]) -> Standing:
    if not kind.alerts:
        return Standing.INFORMATION
    if held.alerted:
        return Standing.REPORTED
    if kind in unrouted:
        return Standing.NOT_SENT
    if held.due_at is not None:
        return Standing.OWED
    # A fault found again once its hold was over, and still not due, is put off by something else.
    waits = held.confirm_at is not None and held.confirm_at > held.last_seen_at
    return Standing.CONFIRMING if waits else Standing.WATCHED


def _service(site: SiteReading, state: StoredState) -> LiveService:
    version, changed = site.service.version or state.service_version, state.version_change
    return LiveService(
        status=site.service.status,
        version=None if version is None else shown_name(version),
        error=clip(without_url_secrets(site.service.error), TEXT_CHARS),
        changed=None if changed is None else replace(changed, old=shown_name(changed.old), new=shown_name(changed.new)),
        unreadable_entries=len(site.unreadable_device_entries) if site.service.status is ServiceStatus.UP else None,
    )


def _once(readings: Iterable[SpeakerReading]) -> Iterable[SpeakerReading]:
    """One reading of each speaker: where the service lists it at two addresses, the one it answers at."""
    chosen: dict[str, SpeakerReading] = {}
    for reading in readings:
        held = chosen.setdefault(reading.device.device_id, reading)
        if reading.reachable and not held.reachable:
            chosen[reading.device.device_id] = reading
    return chosen.values()


def _buttons(reading: SpeakerReading, state: StoredState) -> tuple[Preset, ...] | None:
    """The buttons of a speaker; while it does not answer, those last seen, ``None`` when none ever were."""
    return reading.presets if reading.reachable else state.watch.last_seen.get(reading.device.device_id)


def _speaker(reading: SpeakerReading, site: SiteReading, state: StoredState, *, now: int) -> LiveSpeaker:
    device, buttons = reading.device, _buttons(reading, state)
    good = state.watch.baselines.get(device.device_id)
    offset = (
        None
        if reading.clock_epoch is None or reading.clock_read_at is None
        else reading.clock_epoch - reading.clock_read_at
    )
    return LiveSpeaker(
        device_id=shown_name(device.device_id),
        name=shown_name(device.name),
        ip=shown_name(device.ip),
        known_by=_known_by(reading, site, seen_healthy=good is not None),
        reachable=reading.reachable,
        error=clip(without_url_secrets(reading.error), TEXT_CHARS),
        read_at=now if reading.clock_read_at is None else reading.clock_read_at,
        radio_ready=reading.radio_ready if reading.reachable else None,
        wedged=reading.wedged if reading.reachable else None,
        source=None if reading.playing is None else shown_name(reading.playing.source),
        presets=None if buttons is None else tuple(_preset(each) for each in buttons[:PRESETS_SHOWN]),
        presets_read=reading.reachable,
        clock_offset_s=offset,
        last_good_at=None if good is None else good.taken_at,
        repairs=_repairs(device.device_id, state),
    )


def _preset(preset: Preset) -> LivePreset:
    return LivePreset(preset.slot, shown_name(preset.name), shown_name(preset.source))


def _known_by(reading: SpeakerReading, site: SiteReading, *, seen_healthy: bool) -> WhoKnows:
    if not site.listed:
        return WhoKnows.UNKNOWN
    if reading.device.device_id in site.read_at_last_known_address:
        return WhoKnows.WATCHDOG_ONLY
    return WhoKnows.BOTH if seen_healthy or reading.reachable else WhoKnows.SERVICE_ONLY


def _repairs(device_id: str, state: StoredState) -> tuple[LiveRepair, ...]:
    clock = state.clock_repairs.get(device_id)
    press = state.account_repairs.wedges.get(device_id)
    done = [
        LiveRepair(each.kind, each.at, each.result)
        for each in state.account_repairs.records.values()
        if each.target == device_id
    ]
    if clock is not None:
        done.append(LiveRepair(FindingKind.CLOCK_RESET, clock.at, clock.result))
    if press is not None:
        done.append(LiveRepair(FindingKind.WEDGED, press.at, press.result))
    return tuple(sorted(done, key=lambda repair: (-repair.at, repair.kind)))


@dataclass(frozen=True, slots=True)
class LiveView:
    """What the board shows at one moment.

    Attributes:
        status: The last completed pass; ``None`` until this process completed one.
        failing: The passes that failed since.
    """

    status: LiveStatus | None = None
    failing: FailingPasses = field(default_factory=FailingPasses)


class StatusBoard:
    """Where the loop puts its latest status and any thread reads it.

    One reference is swapped, so a reader has a whole view, the one before or the one after.
    """

    def __init__(self) -> None:
        """Start with nothing to show."""
        self._view = LiveView()

    @property
    def view(self) -> LiveView:
        """What there is to show now."""
        return self._view

    def completed(self, status: LiveStatus) -> None:
        """Show a completed pass, which ends the failures before it."""
        self._view = LiveView(status)

    def failed(self, failing: FailingPasses) -> None:
        """Show that passes fail, beside the last one that completed."""
        self._view = replace(self._view, failing=failing)


@dataclass(frozen=True, slots=True, kw_only=True)
class ServedSite:
    """What the loop gives whoever answers for it.

    Attributes:
        board: Where the loop puts what each pass left.
        state_path: The state file. Beside it lie the changed settings and the Wi-Fi samples.
        notifiers: The names of the notifiers the loop sends through.
    """

    board: StatusBoard
    state_path: Path
    notifiers: tuple[str, ...]
