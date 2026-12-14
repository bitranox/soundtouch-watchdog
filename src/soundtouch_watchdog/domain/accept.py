"""What ``accept`` decides: the owner's deliberate change becomes the last-known-good.

A running ``serve`` alerts on a difference against a speaker's last-known-good, and marks each
finding an owner's own change could have caused (``accept_may_fix``). After such a change (a
button deleted in the player, a speaker moved to another account, a speaker retired), the owner
runs ``accept``, and this module decides what it changes, from one reading of the site:

* Every speaker whose reading is complete (:func:`~.baseline.incomplete`, the rule
  :func:`~.baseline.promote` uses) is taken as last-known-good, even though it differs from the
  one stored: that difference is the change being accepted. Its keys that ``accept`` may settle
  are cleared without a recovery message: the owner acted, and the command's output is the
  acknowledgement. Every other key stays: an unreachable speaker, a disagreement with the
  service's copy or a stopped clock is not a difference against last-known-good.
* A key ``accept`` may settle is one fault merged from several parts
  (:func:`~.baseline.merge_findings`), and only some of them may be differences against
  last-known-good: a ``short`` both for a button gone from both sides and for one missing on the
  speaker alone, a ``fell-off`` both for a changed account and for an account URL at the Bose
  cloud. So the reading is judged again the way a pass judges it (:func:`~.classify.classify_site`
  and :func:`~.baseline.baseline_findings`, against the NEW last-known-goods), and a key that
  judgement still raises is kept as it was, with its streak, its alert and its cooldown: clearing
  it would have the next pass announce a standing fault as a new one.
* A speaker whose reading is not complete keeps its last-known-good and is named, with why.
* A speaker with a last-known-good that the service's device list no longer names is retired:
  its last-known-good and every key about it are dropped (decision 1), so it stops being watched.
  Only a device list read in this reading can say that; with the service down nothing is retired.

A reading is keyed by the id the speaker gives for itself (:meth:`.SpeakerReading.resolved`), so
no last-known-good is ever keyed by an address (decision 15).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .baseline import baseline_findings, incomplete, is_unlisted, taken_from
from .classify import classify_site
from .readings import DeviceListing, ServiceStatus
from .watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .baseline import Incomplete
    from .readings import DeviceRef, SiteReading, SpeakerReading
    from .watch import Baseline, WatchState

__all__ = ["Acceptance", "AcceptedSpeaker", "NotAccepted", "accept_site"]

# The account width for findings whose detail nobody reads.
_ANY_WIDTH = 1


@dataclass(frozen=True, slots=True)
class AcceptedSpeaker:
    """A speaker whose reading became its last-known-good.

    Attributes:
        device_id: The speaker's own id.
        before: Its last-known-good until now; ``None`` when it had none.
        after: Its last-known-good from now on.
    """

    device_id: str
    before: Baseline | None
    after: Baseline


@dataclass(frozen=True, slots=True)
class NotAccepted:
    """A speaker read but not accepted; its last-known-good, if any, stays as it was.

    Attributes:
        device: The speaker as it was read: by its own id and name where it said them.
        reason: Why its reading could not be taken.
    """

    device: DeviceRef
    reason: Incomplete


@dataclass(frozen=True, slots=True)
class Acceptance:
    """Everything one ``accept`` decided, and the watch state it leads to.

    Attributes:
        watch: The watch state with the new last-known-goods and without the cleared keys.
        accepted: Every speaker taken as last-known-good, by device id.
        not_accepted: Every speaker read whose reading could not be taken.
        retired: The last-known-good of every speaker retired, by device id.
        cleared: Every alert key dropped, in key order.
        retiring_judged: The service's device list was read whole, so retiring was decided; when
            ``False`` nothing was retired because nothing could be (the service did not answer,
            or its list held entries that are not addresses, one of which may be the speaker).
        kept: Every key of an accepted speaker that ``accept`` may settle but the reading still
            raises against the new last-known-good, in key order; each is kept as it was.
    """

    watch: WatchState
    accepted: tuple[AcceptedSpeaker, ...]
    not_accepted: tuple[NotAccepted, ...]
    retired: tuple[Baseline, ...]
    cleared: tuple[AlertKey, ...]
    retiring_judged: bool
    kept: tuple[AlertKey, ...] = ()

    @property
    def decided(self) -> bool:
        """Something changes: a speaker was accepted or retired."""
        return bool(self.accepted or self.retired)


def accept_site(watch: WatchState, site: SiteReading, *, now: int, clock_tolerance_s: int) -> Acceptance:
    """Decide what ``accept`` changes, from one reading of the site; see the module.

    Args:
        watch: The watch state as stored.
        site: This reading, the speakers with a last-known-good read at their last address
            when the device list does not name them.
        now: Epoch seconds every new last-known-good is taken at, and the watchdog's clock the
            reading is judged at.
        clock_tolerance_s: Allowed speaker clock offset, as a pass judges it.

    Returns:
        The decisions and the watch state after them.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import (
        ...     DeviceRef, ServiceReading, SiteReading, SpeakerInfo, SpeakerReading)
        >>> from soundtouch_watchdog.domain.watch import WatchState
        >>> one = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> info = SpeakerInfo(one.device_id, "Speaker 1", "1000001", "")
        >>> read = SpeakerReading(one, reachable=True, info=info, radio_ready=True, stored_rows=())
        >>> site = SiteReading(ServiceReading(ServiceStatus.UP), (read,), listed=(one,))
        >>> [a.device_id for a in accept_site(WatchState.empty(), site, now=60, clock_tolerance_s=3600).accepted]
        ['F0F000000001']
    """
    readings = tuple(r.resolved() for r in site.speakers)
    # A device list with entries that are not addresses was read only in part: the speaker may
    # be one of them, and retiring cannot be undone.
    judged = site.service.status is ServiceStatus.UP and not site.unreadable_device_entries
    retired = _retired(watch.baselines, site, readings) if judged else ()
    gone = {baseline.device.device_id for baseline in retired}
    accepted, not_accepted = _taken(watch.baselines, readings, gone=gone, now=now)
    baselines = {device_id: b for device_id, b in watch.baselines.items() if device_id not in gone}
    baselines.update((speaker.device_id, speaker.after) for speaker in accepted)
    settled = {speaker.device_id for speaker in accepted}
    settleable = {key for key, state in watch.keys.items() if key.subject in settled and state.accept_may_fix}
    kept = settleable & _still_raised(site, baselines, now=now, clock_tolerance_s=clock_tolerance_s)
    # A retired speaker is no longer watched, so nothing about it is kept; an accepted one keeps
    # every fault that is not a difference against the last-known-good it just replaced.
    cleared = tuple(sorted(key for key in watch.keys if key.subject in gone or (key in settleable - kept)))
    dropped = set(cleared)
    keys = {key: state for key, state in watch.keys.items() if key not in dropped}
    return Acceptance(
        watch=replace(watch, baselines=baselines, keys=keys),
        accepted=accepted,
        not_accepted=not_accepted,
        retired=retired,
        cleared=cleared,
        retiring_judged=judged,
        kept=tuple(sorted(kept)),
    )


def _still_raised(
    site: SiteReading, baselines: Mapping[str, Baseline], *, now: int, clock_tolerance_s: int
) -> set[AlertKey]:
    # The keys a pass over this reading would raise once the new last-known-goods are taken.
    listing = DeviceListing(site.listed, site.unreadable_device_entries)
    # Only the keys are read; a key holds no detail, so any account width gives the same set.
    findings = (
        *classify_site(site, now=now, clock_tolerance_s=clock_tolerance_s),
        *baseline_findings(site, baselines, listing=listing, account_ending_chars=_ANY_WIDTH),
    )
    return {AlertKey.of(finding) for finding in findings}


def _retired(
    baselines: Mapping[str, Baseline], site: SiteReading, readings: tuple[SpeakerReading, ...]
) -> tuple[Baseline, ...]:
    # The same rule baseline_findings raises "no longer in the service's device list" by.
    listing = DeviceListing(site.listed, site.unreadable_device_entries)
    return tuple(
        baseline for _, baseline in sorted(baselines.items()) if is_unlisted(baseline.device, listing, readings)
    )


def _taken(
    baselines: Mapping[str, Baseline], readings: tuple[SpeakerReading, ...], *, gone: set[str], now: int
) -> tuple[tuple[AcceptedSpeaker, ...], tuple[NotAccepted, ...]]:
    # A speaker read twice (a stale address beside the live one) is accepted when any of its
    # readings is complete; the last complete one wins, as in promote.
    taken: dict[str, AcceptedSpeaker] = {}
    refused: dict[str, NotAccepted] = {}
    for reading in readings:
        device_id = reading.device.device_id
        if device_id in gone:
            continue
        reason = incomplete(reading)
        if reason is None:
            taken[device_id] = AcceptedSpeaker(device_id, baselines.get(device_id), taken_from(reading, now=now))
        else:
            refused.setdefault(device_id, NotAccepted(_named(reading), reason))
    return (
        tuple(speaker for _, speaker in sorted(taken.items())),
        tuple(refusal for device_id, refusal in sorted(refused.items()) if device_id not in taken),
    )


def _named(reading: SpeakerReading) -> DeviceRef:
    # As the speaker calls itself when it said so; the list's or the last-known-good's name else.
    info = reading.info
    return replace(reading.device, name=info.name) if info is not None and info.name else reading.device
