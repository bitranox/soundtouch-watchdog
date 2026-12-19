"""Turn one reading into findings.

Stateless on purpose: this reports what ONE reading shows. Whether a finding is worth an alert
(streaks, thresholds, cooldowns) and whether it differs from the last known good state are the
alert policy's questions, not this module's.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass

from .findings import SERVICE_SUBJECT, Finding, FindingKind, station_subject
from .locations import comparison_key, is_absolute_orion, is_cloud_host
from .readings import (
    RADIO_SOURCE,
    Preset,
    RowVerdict,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StationReading,
    StoredRow,
)
from .registry import foreign_services, missing_services

__all__ = [
    "StoredComparison",
    "classify_site",
    "classify_speaker",
    "compare_stored",
    "registry_judged",
    "thin_and_unrecallable",
]

#: Row verdicts that still name a real button. ``no-slot`` and ``out-of-range`` rows belong to no
#: button, so they can never stand for one the service's copy lacks.
_NAMES_A_BUTTON = frozenset({RowVerdict.EMPTY_CONTENT, RowVerdict.UNKNOWN})


@dataclass(frozen=True, slots=True)
class StoredComparison:
    """Where a speaker's live presets and the service's stored rows differ, button by button."""

    missing_on_speaker: tuple[int, ...]
    thin_in_service: tuple[int, ...]
    differing: tuple[int, ...]
    unrecallable: int

    @property
    def clean(self) -> bool:
        """True when both sides hold the same stream on every button and every row is recallable."""
        return not (self.missing_on_speaker or self.thin_in_service or self.differing or self.unrecallable)


def classify_site(site: SiteReading, *, now: int, clock_tolerance_s: int) -> tuple[Finding, ...]:
    """Classify everything one pass read.

    Args:
        site: The pass's readings.
        now: The watchdog's clock, epoch seconds.
        clock_tolerance_s: Allowed speaker clock offset.

    Returns:
        Findings in the order service, registry, unreadable device entries, speakers, stations.
    """
    findings: list[Finding] = []
    if site.service.status is ServiceStatus.DOWN:
        findings.append(Finding(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", site.service.error))
    findings.extend(_registry_unreadable(site))
    findings.extend(_registry(site))
    findings.extend(_registry_missing(site))
    findings.extend(_unreadable_entry(entry) for entry in site.unreadable_device_entries)
    for reading in site.speakers:
        findings.extend(classify_speaker(reading, now=now, clock_tolerance_s=clock_tolerance_s))
    findings.extend(_station(station) for station in site.stations if not station.probe.verdict.playable)
    return tuple(findings)


def nothing_to_watch(site: SiteReading, *, expected: frozenset[str]) -> tuple[Finding, ...]:
    """A ``no-speakers`` finding when the service is up and there is no speaker to watch at all.

    Raised by the watched pass, never by :func:`classify_site`: only the pass knows the expected
    set (the device list plus every speaker with a last-known-good). The service must be up (a down
    service is ``service-down``'s), list nothing, hold no unreadable entry (that is
    ``device-entry-unreadable``'s), and nothing may be expected (a known speaker missing from the
    list is ``fell-off``'s): each other case already has a key of its own.

    Args:
        site: The pass's readings.
        expected: Device ids the pass should have read.

    Returns:
        The one finding, or nothing.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import ServiceReading
        >>> up = SiteReading(ServiceReading(ServiceStatus.UP), ())
        >>> [f.kind.value for f in nothing_to_watch(up, expected=frozenset())]
        ['no-speakers']
        >>> nothing_to_watch(up, expected=frozenset({"F0F000000001"}))
        ()
    """
    empty = not (site.listed or site.speakers or site.unreadable_device_entries or expected)
    if site.service.status is not ServiceStatus.UP or not empty:
        return ()
    detail = "the service is up and lists no speakers, and no last-known-good names one"
    return (Finding(FindingKind.NO_SPEAKERS, SERVICE_SUBJECT, "AfterTouch device list", detail),)


def classify_speaker(reading: SpeakerReading, *, now: int, clock_tolerance_s: int) -> tuple[Finding, ...]:
    """Classify one speaker reading, applying these rules in order.

    The reading is first keyed by the id the speaker gives for itself
    (:meth:`.SpeakerReading.resolved`): a box answering with another speaker's id counts as the
    speaker read NOT answering.

    1. No answer, or no ``/info``: ``unreachable`` and nothing else; a speaker that did not answer
       says nothing about its presets.
    2. ``fell-off`` when the account URL points at the Bose cloud; ``clock-reset`` when the clock
       is more than ``clock_tolerance_s`` off.
    3. Radio source not READY: ``unreachable`` as well, then stop. Such a speaker answers but
       cannot play, the same outage rule 1 warns about, so it feeds the same streak rather than a
       second kind that alternates with it. Presets are not judged while the source mounts.
    4. ``wedged``: stop; a wedged box's presets are not trusted.
    5. ``absolute-location`` when a radio preset holds the absolute Orion form (silent: the
       preset still plays).
    6. No account: ``unregistered``, which masks every stored-copy kind (the service reads such a
       speaker's copy under an empty account).
    7. When the service was asked for its copy: ``short``, ``account-short`` and ``disagrees``
       from :func:`compare_stored`.

    Args:
        reading: One speaker at one moment.
        now: The watchdog's clock, epoch seconds.
        clock_tolerance_s: Allowed speaker clock offset.

    Returns:
        The findings in rule order.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading
        >>> gone = SpeakerReading(DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"), reachable=False)
        >>> [f.kind.value for f in classify_speaker(gone, now=0, clock_tolerance_s=3600)]
        ['unreachable']
    """
    reading = reading.resolved()
    info = reading.info
    if not reading.reachable or info is None:
        return (_unanswered(reading),)
    found = [*_fell_off(reading, info), *_clock(reading, now=now, tolerance_s=clock_tolerance_s)]
    if not reading.radio_ready:
        detail = f"answers, but radio source {RADIO_SOURCE} is not READY"
        return (*found, _speaker(reading, FindingKind.UNREACHABLE, detail))
    if reading.wedged:
        return (
            *found,
            _speaker(reading, FindingKind.WEDGED, "answers, but /now_playing reports SETUP or EVENT_IN_WRONG_STATE"),
        )
    found.extend(_absolute_locations(reading))
    if not info.account:
        return (
            *found,
            _speaker(
                reading, FindingKind.UNREGISTERED, "/info reports no account; the service files it under 'default'"
            ),
        )
    return (*found, *_stored_copy(reading))


def compare_stored(presets: tuple[Preset, ...], rows: tuple[StoredRow, ...]) -> StoredComparison:
    """Compare live presets with the service's stored rows by button and by decoded stream.

    A location whose stream does not decode is compared by its relative Orion form, so the
    relative and the absolute spelling of one Orion location agree (upstream's
    ``CanonicalContentLocation``), and by its raw text otherwise.

    Args:
        presets: What the speaker reports now.
        rows: What the service stores for it.

    Returns:
        The buttons that differ, each in exactly one category, and the count of rows no button
        can recall. A button holds one station, so every OK row past the first at one button is
        unrecallable, and the button differs when any of its rows holds another stream than the
        speaker's. A row that is not OK is unrecallable, except the first one at a button the
        speaker holds and the service has no OK row for, when its verdict names a button at all:
        that row is what makes the button thin, one fault, not two.
    """
    theirs = {p.slot: p.stream or comparison_key(p.location) for p in presets}
    ours = _ok_streams_by_slot(rows)
    thin = set(theirs) - set(ours)
    extra_ok_rows = sum(len(streams) - 1 for streams in ours.values())
    return StoredComparison(
        missing_on_speaker=tuple(sorted(set(ours) - set(theirs))),
        thin_in_service=tuple(sorted(thin)),
        differing=tuple(sorted(s for s in set(ours) & set(theirs) if any(x != theirs[s] for x in ours[s]))),
        unrecallable=extra_ok_rows + len(_unusable_rows(rows, thin)),
    )


def thin_and_unrecallable(presets: tuple[Preset, ...], rows: tuple[StoredRow, ...]) -> tuple[int, ...]:
    """The buttons that are thin in the service's copy AND hold a row no button can recall.

    Such a button is in two kinds at once: ``account-short`` (its first broken row is what makes
    it thin) and ``disagrees`` (each broken row past that one). Derived from the same row
    accounting as :func:`compare_stored`, so the two can never disagree about which rows count.

    Args:
        presets: What the speaker reports now.
        rows: What the service stores for it.

    Returns:
        The buttons, in order.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import RowVerdict, StoredRow
        >>> held = (Preset(3, "A", "LOCAL_INTERNET_RADIO", "/station?data=x", "http://a.example/s"),)
        >>> verdicts = (RowVerdict.EMPTY_CONTENT, RowVerdict.UNKNOWN)
        >>> broken = tuple(StoredRow(i, 3, v, "", "A") for i, v in enumerate(verdicts))
        >>> thin_and_unrecallable(held, broken), thin_and_unrecallable(held, broken[:1])
        ((3,), ())
    """
    thin = set(compare_stored(presets, rows).thin_in_service)
    return tuple(sorted({row.slot for row in _unusable_rows(rows, thin) if row.slot in thin}))


def _unusable_rows(rows: tuple[StoredRow, ...], thin: set[int]) -> list[StoredRow]:
    absorbed: set[int] = set()
    unusable: list[StoredRow] = []
    for row in rows:
        if row.verdict is RowVerdict.OK:
            continue
        if row.slot in thin and row.verdict in _NAMES_A_BUTTON and row.slot not in absorbed:
            absorbed.add(row.slot)
            continue
        unusable.append(row)
    return unusable


def _ok_streams_by_slot(rows: tuple[StoredRow, ...]) -> dict[int, list[str]]:
    ours: dict[int, list[str]] = {}
    for row in rows:
        if row.verdict is RowVerdict.OK:
            ours.setdefault(row.slot, []).append(comparison_key(row.location))
    return ours


def _unanswered(reading: SpeakerReading) -> Finding:
    detail = "did not answer" if not reading.reachable else "answers, but /info could not be read"
    return _speaker(reading, FindingKind.UNREACHABLE, reading.error or detail)


def _fell_off(reading: SpeakerReading, info: SpeakerInfo) -> list[Finding]:
    if not is_cloud_host(info.marge_url):
        return []
    return [_speaker(reading, FindingKind.FELL_OFF, f"account URL points at the Bose cloud ({info.marge_url})")]


def _absolute_locations(reading: SpeakerReading) -> list[Finding]:
    slots = tuple(p.slot for p in reading.presets if p.source == RADIO_SOURCE and is_absolute_orion(p.location))
    if not slots:
        return []
    detail = f"button(s) {_buttons(slots)} hold the absolute Orion form, not the relative /station form"
    return [_speaker(reading, FindingKind.ABSOLUTE_LOCATION, detail)]


def registry_judged(site: SiteReading) -> bool:
    """Whether this pass's registry reading can judge ``registry-foreign`` (plan decision 3).

    An unreadable registry judges nothing. Otherwise, at least one non-cloud speaker margeURL
    heard this pass (one that names a host: an empty or host-less one names nothing) settles it
    either way, since the expected set then holds every address a speaker actually uses. With
    none heard, only a match against ``service_url`` alone can be trusted: a mismatch there does
    not by itself prove the registry foreign (the watchdog may legitimately reach the service by
    another name than the speakers do, see :mod:`.registry`'s module docstring), so a pass that
    hears no speaker cannot tell a foreign registry from a merely differently-named one and must
    not judge the key. Shared with :func:`~.observe.observe` so a finding and its
    ``Observed.registry`` flag never disagree.

    Args:
        site: The pass's readings.

    Returns:
        Whether ``_registry`` (or an absent registry-foreign finding) may be trusted this pass.
    """
    registry = site.service.registry
    if registry is None:
        return False
    if _speaker_marge_urls(site):
        return True
    return not foreign_services(registry, expected_urls=(site.service.url,))


def _speaker_marge_urls(site: SiteReading) -> tuple[str, ...]:
    # Only a margeURL that names an address is heard: an empty or host-less one names nothing the
    # registry could be checked against, so it vouches for no address (it must not let a registry
    # that merely does not name service_url read as foreign).
    return tuple(r.info.marge_url for r in site.speakers if r.info and _names_a_service(r.info.marge_url))


def _names_a_service(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    return bool(parts.scheme and host) and not is_cloud_host(url)


def _registry(site: SiteReading) -> list[Finding]:
    registry = site.service.registry
    if registry is None or not registry_judged(site):
        return []
    foreign = foreign_services(registry, expected_urls=(site.service.url, *_speaker_marge_urls(site)))
    if not foreign:
        return []
    # repr() for the same reason as _unreadable_entry: the base URL is whatever the service sent.
    advertised = "; ".join(f"{s.name} at {s.base_url!r}" for s in foreign)
    detail = f"advertises {advertised}, not {site.service.url!r} or a speaker's margeURL"
    return [Finding(FindingKind.REGISTRY_FOREIGN, SERVICE_SUBJECT, "AfterTouch BMX registry", detail)]


def _registry_unreadable(site: SiteReading) -> list[Finding]:
    # Only an answering service is asked for its registry; a down one is service-down's alone.
    service = site.service
    if not service.registry_unreadable:
        return []
    detail = f"the BMX registry could not be read: {service.registry_error}"
    return [Finding(FindingKind.REGISTRY_UNREADABLE, SERVICE_SUBJECT, "AfterTouch BMX registry", detail)]


def _registry_missing(site: SiteReading) -> list[Finding]:
    # Judged on every read registry, speakers heard or not: an absent entry does not depend on the
    # name the speakers reach the service by, which is all registry_judged guards against.
    registry = site.service.registry
    if registry is None:
        return []
    missing = missing_services(registry)
    if not missing:
        return []
    detail = f"has no entry for {', '.join(missing)}: a speaker reads where to fetch radio and TuneIn from these"
    return [Finding(FindingKind.REGISTRY_ENTRY_MISSING, SERVICE_SUBJECT, "AfterTouch BMX registry", detail)]


def _clock(reading: SpeakerReading, *, now: int, tolerance_s: int) -> list[Finding]:
    # Against the moment the clock was read where the reading knows it, not the pass's start.
    at = now if reading.clock_read_at is None else reading.clock_read_at
    if reading.clock_epoch is None or abs(reading.clock_epoch - at) <= tolerance_s:
        return []
    offset_h = (reading.clock_epoch - at) / 3600
    return [_speaker(reading, FindingKind.CLOCK_RESET, f"speaker clock is {offset_h:+.1f} h from the watchdog's")]


def _stored_copy(reading: SpeakerReading) -> list[Finding]:
    if reading.stored_rows is None:
        return []
    comparison = compare_stored(reading.presets, reading.stored_rows)
    found: list[Finding] = []
    if comparison.missing_on_speaker:
        found.append(
            _speaker(
                reading,
                FindingKind.SHORT,
                f"button(s) {_buttons(comparison.missing_on_speaker)} missing on the speaker",
            )
        )
    if comparison.differing or comparison.unrecallable:
        found.append(_speaker(reading, FindingKind.DISAGREES, _disagreement(comparison)))
    if comparison.thin_in_service:
        found.append(
            _speaker(
                reading,
                FindingKind.ACCOUNT_SHORT,
                f"button(s) {_buttons(comparison.thin_in_service)} missing in the service's copy",
            )
        )
    return found


def _disagreement(comparison: StoredComparison) -> str:
    parts: list[str] = []
    if comparison.differing:
        parts.append(f"button(s) {_buttons(comparison.differing)} differ")
    if comparison.unrecallable:
        parts.append(f"{comparison.unrecallable} row(s) no button can recall")
    return "; ".join(parts)


def _unreadable_entry(entry: str) -> Finding:
    # repr() escapes whatever the service's device list held (a stray newline, control bytes)
    # into one printable line; both the table and the JSON envelope carry this same detail
    # string, so escaping it here keeps both safe without the table's control-character strip
    # having to be the only thing standing between a hostile key and a broken terminal line.
    # The subject keeps the raw entry: it is a key (JSON escapes it), and one subject per entry
    # keeps two broken entries on two alert streaks.
    return Finding(
        FindingKind.DEVICE_ENTRY_UNREADABLE,
        f"device-entry:{entry}",
        "AfterTouch device list",
        f"device list entry {entry!r} is not a valid IP address",
    )


def _station(station: StationReading) -> Finding:
    holders = ", ".join(f"{h.speaker} button {h.slot}" for h in station.holders) or "no preset"
    name = station.holders[0].name if station.holders else station.stream
    detail = f"{station.probe.verdict.value} (HTTP {station.probe.status}); held by {holders}"
    return Finding(FindingKind.STATION_DEAD, station_subject(station.stream), name, detail)


def _speaker(reading: SpeakerReading, kind: FindingKind, detail: str) -> Finding:
    return Finding(kind, reading.device.device_id, reading.device.name, detail)


def _buttons(slots: tuple[int, ...]) -> str:
    return ", ".join(str(s) for s in slots)
