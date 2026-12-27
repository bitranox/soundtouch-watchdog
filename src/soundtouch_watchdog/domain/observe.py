"""Which alert keys one pass can speak for.

The alert policy clears a key only when a pass observed it and found nothing. A key the pass could
not see keeps its streak. This module computes that set from the reading itself, never from a
missing finding: a speaker that did not answer yields no ``short`` finding, and reading that as
"not short" would reset a real fault's streak every time the speaker also dropped off the network.

It answers only whether an ABSENT finding clears a key. A finding that is present always counts,
covered or not: ``fell-off`` is held while the service is down (its device-list cause cannot be
seen), yet a speaker whose account URL points at the Bose cloud has fallen off all the same.

The rules follow :func:`.classify.classify_speaker`'s order, since each rule that stops
classification also stops what the reading can speak for, with one departure (``fell-off``):

1. No answer, or no ``/info``: only ``unreachable``.
2. ``clock-reset`` when the clock was read.
3. Radio source not READY: presets are not judged, so nothing further.
4. ``wedged`` is judged; a wedged box's presets are not trusted, so nothing further.
5. ``fell-off`` while the service is up. Classify raises it earlier, from the account URL, but it
   is one key with three causes: that URL, "no longer in the device list" (only a read device list
   can clear it) and the account binding against last-known-good (judged only from a settled
   speaker). Its absence clears it only where all three were judged.
6. ``absolute-location`` and ``unregistered`` are judged; the stored-copy kinds only for a
   speaker with an account whose stored rows the service returned.

The service is read on every pass; its device list only while it is up (which judges every
``device-entry:`` key and ``no-speakers``: a pass with the service down holds them, as
``service-down`` speaks for that pass), and its BMX registry only when that answered too and the
reading can judge it (:func:`~.classify.registry_judged`: an unreadable registry, or one read with
no non-cloud speaker margeURL heard and no match against ``service_url`` alone, judges nothing, so
``registry-foreign`` is held). ``registry-entry-missing`` is known on every pass that read the
registry, and ``registry-unreadable`` on every pass that asked for it (the service was up); a pass
with the service down holds both. A notifier's health is in the state on every pass, so a
``notifier-failing`` key a pass does not find has cleared. A station pass speaks for every stream
it probed, and, once the device list was read, for a stream no preset holds any more unless a
speaker whose presets it could not see last held it (the presets recorded on that speaker's latest
trusted reading, :func:`last_seen_presets`; not its last-known-good, which a fault freezes). A
speaker that stays unplugged but listed then pins only its own streams rather than every retired
one; one never seen pins them all. Two readings of one device id (a stale IP beside the live one)
speak only for what both of them can. The site-wide ``unreachable`` key (``unreachable_scope =
"site"``) is known only on a pass that read every expected speaker: only then does finding none
unreachable mean that every speaker answered.

Every reading is first keyed by the id the speaker gives for itself
(:meth:`.SpeakerReading.resolved`). A reading that identifies itself also speaks for its address,
under which a speaker the device list named only by address had its faults filed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .classify import registry_judged
from .findings import SITE_SUBJECT, FindingKind, station_subject
from .readings import ServiceStatus

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .readings import Preset, SiteReading, SpeakerReading
    from .watch import AlertKey

__all__ = ["Observed", "last_seen_presets", "observe"]

_K = FindingKind
_STORED_COPY_KINDS = frozenset({_K.SHORT, _K.ACCOUNT_SHORT, _K.DISAGREES})
_NOTHING: frozenset[FindingKind] = frozenset()
# The service is read on every pass, and every pass knows each notifier's health from the state.
_ALWAYS_KNOWN = frozenset({_K.SERVICE_DOWN, _K.NOTIFIER_FAILING})
# Known on every pass the service answered: judged from the device list it then returned, or, for
# registry-unreadable, from asking it for its registry, which every such pass does.
_SERVICE_UP_KINDS = frozenset({_K.DEVICE_ENTRY_UNREADABLE, _K.NO_SPEAKERS, _K.REGISTRY_UNREADABLE})


@dataclass(frozen=True, slots=True)
class Observed:
    """The keys one pass can speak for.

    Attributes:
        speakers: The kinds each speaker's reading can speak for, by device id. A speaker the
            pass did not read has no entry and speaks for nothing.
        device_list: The service's device list was read, so every ``device-entry:`` key and the
            ``no-speakers`` key are known.
        registry: The service's BMX registry was read and can be judged against the speakers'
            addresses, so ``registry-foreign`` is known.
        registry_read: The service's BMX registry was read, so ``registry-entry-missing`` is known
            whether or not a speaker was heard.
        stations: The ``station:`` subjects the pass probed.
        pinned: The ``station:`` subjects a speaker whose presets the pass did not see may still
            hold, from the presets it held when last seen. Every other ``station:`` key the pass
            did not probe is a stream no preset holds any more. ``None`` when the pass cannot
            tell which streams those are: it probed no stations, the device list was not read,
            or an unseen speaker was never seen, so any stream may still be on it.
        all_speakers_read: The pass read every expected speaker (at least one), so a pass that
            found none unreachable says every speaker answered: the site-wide ``unreachable`` key
            (``SITE_SUBJECT``) is known. A pass with nothing expected knows nothing about it.
        good_links: The speakers whose Wi-Fi link is certainly not bad, from the stored samples or
            because the speaker was read as wired: a ``wifi-link`` key of any other speaker is held.
        bad_links: The speakers whose Wi-Fi link this pass found bad. Only these can hold their
            ``unreachable`` alert back.
    """

    speakers: Mapping[str, frozenset[FindingKind]]
    device_list: bool
    registry: bool
    registry_read: bool
    stations: frozenset[str]
    pinned: frozenset[str] | None
    all_speakers_read: bool
    good_links: frozenset[str] = frozenset()
    bad_links: frozenset[str] = frozenset()

    def covers(self, key: AlertKey) -> bool:
        """Whether the ABSENCE of a finding for ``key`` in this pass clears it.

        A finding that is present counts towards its streak whatever this returns.
        """
        service = self._service_covers(key.kind)
        if service is not None:
            return service
        if key.kind is _K.STATION_DEAD:
            return key.subject in self.stations or (self.pinned is not None and key.subject not in self.pinned)
        if key.kind is _K.WIFI_LINK:
            return key.subject in self.good_links
        if key.subject == SITE_SUBJECT:
            return key.kind is _K.UNREACHABLE and self.all_speakers_read
        return key.kind in self.speakers.get(key.subject, _NOTHING)

    def _service_covers(self, kind: FindingKind) -> bool | None:
        # The kinds judged from what the service answered; None for every other kind.
        if kind in _ALWAYS_KNOWN:
            return True
        if kind in _SERVICE_UP_KINDS:
            return self.device_list
        if kind is _K.REGISTRY_FOREIGN:
            return self.registry
        if kind is _K.REGISTRY_ENTRY_MISSING:
            return self.registry_read
        return None


def observe(
    site: SiteReading,
    *,
    expected: frozenset[str],
    last_seen: Mapping[str, tuple[Preset, ...]],
    stations_probed: bool,
) -> Observed:
    """Work out which keys ``site`` can speak for.

    Args:
        site: One pass's reading.
        expected: Device ids of every speaker the pass should have read (the service's device
            list plus every speaker with a last-known-good).
        last_seen: The presets each speaker held on its latest trusted reading, by device id
            and by the address it answered at (:func:`last_seen_presets`). They say which
            streams a speaker the pass could not see may still hold. Pass the record AFTER
            ``last_seen_presets(prior, site)`` for this same ``site``: a speaker read twice,
            once trusted and once not, is unseen, and only the updated record holds what its
            trusted reading just showed.
        stations_probed: Whether this pass probed the preset streams.

    Returns:
        What the pass observed.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, ServiceReading, SiteReading, SpeakerReading
        >>> from soundtouch_watchdog.domain.watch import AlertKey
        >>> gone = SpeakerReading(DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"), reachable=False)
        >>> site = SiteReading(ServiceReading(ServiceStatus.UP), (gone,))
        >>> observed = observe(site, expected=frozenset({"F0F000000001"}), last_seen={}, stations_probed=False)
        >>> observed.covers(AlertKey(FindingKind.UNREACHABLE, "F0F000000001"))
        True
        >>> observed.covers(AlertKey(FindingKind.SHORT, "F0F000000001"))
        False
    """
    service_up = site.service.status is ServiceStatus.UP
    readings = tuple(r.resolved() for r in site.speakers)
    speakers: dict[str, frozenset[FindingKind]] = {}
    for reading in readings:
        kinds = _speaker_kinds(reading, service_up=service_up)
        for subject in _subjects(reading):
            speakers[subject] = speakers.get(subject, kinds) & kinds
    return Observed(
        speakers=speakers,
        device_list=service_up,
        registry=service_up and registry_judged(site),
        registry_read=service_up and site.service.registry is not None,
        stations=frozenset(station_subject(s.stream) for s in site.stations) if stations_probed else frozenset(),
        pinned=_pinned(readings, expected, last_seen) if stations_probed and service_up else None,
        all_speakers_read=bool(expected) and expected <= speakers.keys(),
    )


def _subjects(reading: SpeakerReading) -> tuple[str, ...]:
    # A speaker the device list once named only by its address had its faults filed under that
    # address. Once it answers with its own id the address-keyed subject is observed too, or a
    # fault filed there would be held with no reading ever carrying that subject again.
    if reading.info is not None and reading.device.device_id != reading.device.ip:
        return (reading.device.device_id, reading.device.ip)
    return (reading.device.device_id,)


def _speaker_kinds(reading: SpeakerReading, *, service_up: bool) -> frozenset[FindingKind]:
    info = reading.info
    if not reading.reachable or info is None:
        return frozenset({_K.UNREACHABLE})
    kinds = {_K.UNREACHABLE}
    if reading.clock_epoch is not None:
        kinds.add(_K.CLOCK_RESET)
    if not reading.radio_ready:
        return frozenset(kinds)
    kinds.add(_K.WEDGED)
    if reading.wedged:
        return frozenset(kinds)
    # The last-known-good judges the account binding only from a settled speaker, and fell-off
    # is one key whichever way it was raised, so only a settled reading can clear it.
    if service_up:
        kinds.add(_K.FELL_OFF)
    kinds |= {_K.ABSOLUTE_LOCATION, _K.UNREGISTERED}
    if info.account and reading.stored_rows is not None:
        kinds |= _STORED_COPY_KINDS
    return frozenset(kinds)


def _pinned(
    readings: tuple[SpeakerReading, ...], expected: frozenset[str], last_seen: Mapping[str, tuple[Preset, ...]]
) -> frozenset[str] | None:
    # A speaker counts as seen only when every reading of it is trusted, as with the speaker kinds.
    # Counted per observed subject, so a speaker the device list named by its address (which is
    # what `expected` then holds) is seen once a reading at that address identified itself.
    trusted: dict[str, bool] = {}
    for reading in readings:
        for subject in _subjects(reading):
            trusted[subject] = trusted.get(subject, True) and _presets_trusted(reading)
    unseen = (expected | trusted.keys()) - {device_id for device_id, ok in trusted.items() if ok}
    pinned: set[str] = set()
    for device_id in unseen:
        presets = last_seen.get(device_id)
        if presets is None:
            return None
        pinned.update(station_subject(p.stream) for p in presets if p.stream)
    return frozenset(pinned)


def _presets_trusted(reading: SpeakerReading) -> bool:
    return reading.reachable and reading.info is not None and reading.radio_ready and not reading.wedged


def last_seen_presets(prior: Mapping[str, tuple[Preset, ...]], site: SiteReading) -> Mapping[str, tuple[Preset, ...]]:
    """Record the presets every speaker held on this pass's trusted readings.

    Findings play no part, unlike the last-known-good: a speaker whose last-known-good is frozen
    by a fault still records the stream just put on it, so a later pass that cannot see the
    speaker holds that stream's key instead of clearing it. A reading that is not trusted leaves
    the record as it was, and a speaker known only by its address is never recorded. A speaker is
    recorded under the address it answered at as well as its id: once the device list names it by
    that address (the service lost its info), a pass it does not answer files it there. A speaker
    read twice in one pass records every preset either reading held, so the record does not
    depend on the order of the readings. An address key left by a speaker that moved only ever
    pins more streams, never fewer, and the next trusted reading there replaces it.

    Args:
        prior: The record as the previous pass left it.
        site: This pass's reading.

    Returns:
        The record after this pass.
    """
    held: dict[str, set[Preset]] = {}
    for reading in (r.resolved() for r in site.speakers):
        if not _presets_trusted(reading) or reading.device.device_id == reading.device.ip:
            continue
        for subject in _subjects(reading):
            held.setdefault(subject, set()).update(reading.presets)
    return {**prior, **{subject: tuple(sorted(presets, key=_preset_order)) for subject, presets in held.items()}}


def _preset_order(preset: Preset) -> tuple[int, str, str, str, str]:
    return (preset.slot, preset.stream, preset.name, preset.source, preset.location)
