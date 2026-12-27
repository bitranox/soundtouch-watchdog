"""Which alert keys one pass can speak for: a key the reading cannot see keeps its streak.

The alert policy clears a key only when a pass OBSERVED it and found nothing; a key the pass could
not see is held. That set is computed here, never inferred from a missing finding: a speaker that
did not answer produces no ``short`` finding, and reading that as "not short" would reset the
streak of a real fault every time the speaker also dropped off the network.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.classify import classify_site, nothing_to_watch
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, FindingKind
from soundtouch_watchdog.domain.locations import orion_location
from soundtouch_watchdog.domain.observe import last_seen_presets, observe
from soundtouch_watchdog.domain.readings import (
    RADIO_SOURCE,
    BmxService,
    DeviceRef,
    Preset,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StationReading,
    StoredRow,
    StreamProbe,
    StreamVerdict,
)
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Mapping

TOLERANCE_S = WatchdogSettings().clock_tolerance_s

K = FindingKind
UP = ServiceReading(ServiceStatus.UP, version="v0.137.1", registry=())
DOWN = ServiceReading(ServiceStatus.DOWN, error="connection refused")
ONE = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
TWO = DeviceRef("192.0.2.12", "F0F000000002", "Speaker 2")
#: The clock a healthy speaker reports.
SPEAKER_CLOCK = 1_790_519_117
SPEAKER_KINDS = (
    K.SHORT,
    K.ACCOUNT_SHORT,
    K.DISAGREES,
    K.UNREGISTERED,
    K.ABSOLUTE_LOCATION,
    K.WEDGED,
    K.UNREACHABLE,
    K.FELL_OFF,
    K.CLOCK_RESET,
)
STORED_COPY_KINDS = {K.SHORT, K.ACCOUNT_SHORT, K.DISAGREES}


def _healthy(device: DeviceRef = ONE) -> SpeakerReading:
    return SpeakerReading(
        device=device,
        reachable=True,
        info=SpeakerInfo(device.device_id, device.name, "1234567", "http://192.0.2.10:8000"),
        radio_ready=True,
        clock_epoch=SPEAKER_CLOCK,
        stored_rows=(StoredRow(0, 1, RowVerdict.OK, "", ""),),
    )


def _site(
    *speakers: SpeakerReading, service: ServiceReading = UP, stations: tuple[StationReading, ...] = ()
) -> SiteReading:
    return SiteReading(service=service, speakers=speakers, stations=stations)


def _covered(site: SiteReading, device: DeviceRef = ONE, *, expected: frozenset[str] | None = None) -> set[FindingKind]:
    observed = observe(
        site,
        expected=expected if expected is not None else frozenset({device.device_id}),
        last_seen={},
        stations_probed=False,
    )
    return {kind for kind in SPEAKER_KINDS if observed.covers(AlertKey(kind, device.device_id))}


# --- one speaker, in classify's rule order ----------------------------------------------------


def test_a_speaker_that_did_not_answer_speaks_only_for_unreachable() -> None:
    gone = SpeakerReading(device=ONE, reachable=False, error="connection refused")
    assert _covered(_site(gone)) == {K.UNREACHABLE}


def test_a_speaker_that_answered_without_info_speaks_only_for_unreachable() -> None:
    assert _covered(_site(replace(_healthy(), info=None))) == {K.UNREACHABLE}


def test_radio_not_ready_speaks_for_unreachable_and_the_hard_facts_only() -> None:
    # Presets are not judged while the radio source mounts, so wedged, unregistered and the
    # stored-copy kinds keep whatever streak they had. Nor is the account binding against the
    # last-known-good, and fell-off is one key whichever way it was raised, so it is held too.
    assert _covered(_site(replace(_healthy(), radio_ready=False))) == {K.UNREACHABLE, K.CLOCK_RESET}


def test_an_unread_clock_holds_clock_reset() -> None:
    assert K.CLOCK_RESET not in _covered(_site(replace(_healthy(), clock_epoch=None)))


def test_a_wedged_speaker_holds_everything_its_presets_would_say() -> None:
    covered = _covered(_site(replace(_healthy(), wedged=True)))
    assert {K.WEDGED, K.UNREACHABLE} <= covered
    assert not covered & (STORED_COPY_KINDS | {K.UNREGISTERED, K.ABSOLUTE_LOCATION})


def test_no_account_speaks_for_unregistered_and_holds_the_stored_copy_kinds() -> None:
    reading = replace(_healthy(), info=SpeakerInfo(ONE.device_id, ONE.name, "", "http://192.0.2.10:8000"))
    covered = _covered(_site(reading))
    assert K.UNREGISTERED in covered
    assert not covered & STORED_COPY_KINDS


def test_a_speaker_read_without_its_stored_rows_holds_the_stored_copy_kinds() -> None:
    covered = _covered(_site(replace(_healthy(), stored_rows=None)))
    assert {K.UNREACHABLE, K.WEDGED, K.UNREGISTERED} <= covered
    assert not covered & STORED_COPY_KINDS


def test_a_fully_read_speaker_speaks_for_every_speaker_kind() -> None:
    assert _covered(_site(_healthy())) == set(SPEAKER_KINDS)


def test_fell_off_is_held_while_the_service_is_down() -> None:
    # "No longer in the service's device list" is one of fell-off's causes; with the service
    # down the list was not read, so a clean speaker cannot clear a fell-off streak.
    covered = _covered(_site(replace(_healthy(), stored_rows=None), service=DOWN))
    assert K.FELL_OFF not in covered
    assert K.UNREACHABLE in covered


def test_an_expected_speaker_missing_from_the_reading_speaks_for_nothing() -> None:
    assert _covered(_site(_healthy(TWO)), ONE, expected=frozenset({ONE.device_id, TWO.device_id})) == set()


# --- the service and its device list ----------------------------------------------------------


@pytest.mark.parametrize("service", [UP, DOWN])
def test_every_pass_speaks_for_the_service(service: ServiceReading) -> None:
    observed = observe(_site(service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert observed.covers(AlertKey(K.SERVICE_DOWN, SERVICE_SUBJECT))


def test_a_pass_that_read_the_device_list_speaks_for_every_entry_even_one_no_longer_listed() -> None:
    observed = observe(_site(), expected=frozenset(), last_seen={}, stations_probed=False)
    assert observed.covers(AlertKey(K.DEVICE_ENTRY_UNREADABLE, "device-entry:192.0.2.x"))


def test_a_pass_that_could_not_read_the_device_list_holds_its_entries() -> None:
    observed = observe(_site(service=DOWN), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.DEVICE_ENTRY_UNREADABLE, "device-entry:192.0.2.x"))


def test_a_pass_that_read_the_registry_speaks_for_registry_foreign() -> None:
    observed = observe(_site(), expected=frozenset(), last_seen={}, stations_probed=False)
    assert observed.covers(AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT))


@pytest.mark.parametrize(
    "service",
    [replace(UP, registry=None), DOWN],
    ids=["registry-unreadable", "service-down"],
)
def test_a_pass_that_could_not_read_the_registry_holds_registry_foreign(service: ServiceReading) -> None:
    # An unreadable registry judges nothing: a foreign registry streak must not clear on a pass
    # that never saw the registry, or the alert would recover while the service still misleads.
    observed = observe(_site(service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT))


def test_a_pass_that_hears_no_speaker_and_a_registry_not_matching_service_url_holds_it() -> None:
    # service_url may legitimately differ from what the speakers
    # use, so a pass that hears no non-cloud margeURL cannot tell a foreign registry from a
    # merely differently-named one, and must hold rather than false-alert on a sleeping site.
    foreign = (BmxService("TUNEIN", "http://198.51.100.20:8000/bmx/tunein"),)
    service = replace(UP, url="http://192.0.2.10:8000", registry=foreign)
    observed = observe(_site(service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT))


UNREADABLE = replace(UP, registry=None, registry_error="GET /bmx/registry/v1/services: 404")


@pytest.mark.parametrize("service", [UP, UNREADABLE], ids=["registry-read", "registry-unreadable"])
def test_a_pass_that_asked_for_the_registry_speaks_for_registry_unreadable(service: ServiceReading) -> None:
    # Read or not, the registry was asked for, so a registry-unreadable key the pass does not find
    # has cleared.
    observed = observe(_site(service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert observed.covers(AlertKey(K.REGISTRY_UNREADABLE, SERVICE_SUBJECT))


def test_a_pass_with_the_service_down_holds_registry_unreadable() -> None:
    # service-down speaks for that pass: its streak neither grows nor clears the registry's.
    observed = observe(_site(service=DOWN), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.REGISTRY_UNREADABLE, SERVICE_SUBJECT))


def test_a_pass_that_read_the_registry_speaks_for_registry_entry_missing_with_no_speaker_heard() -> None:
    observed = observe(_site(service=UP), expected=frozenset(), last_seen={}, stations_probed=False)
    assert observed.covers(AlertKey(K.REGISTRY_ENTRY_MISSING, SERVICE_SUBJECT))


@pytest.mark.parametrize("service", [UNREADABLE, DOWN], ids=["registry-unreadable", "service-down"])
def test_a_pass_that_could_not_read_the_registry_holds_registry_entry_missing(service: ServiceReading) -> None:
    observed = observe(_site(service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.REGISTRY_ENTRY_MISSING, SERVICE_SUBJECT))


# --- stations ---------------------------------------------------------------------------------

PROBED = "http://radio.example/probed"
UNPROBED = "http://radio.example/no-preset-holds-it-now"


def _station_site(*speakers: SpeakerReading) -> SiteReading:
    probe = StreamProbe(StreamVerdict.AUDIO, 200, "audio/mpeg")
    return _site(*speakers, stations=(StationReading(PROBED, probe, ()),))


def _stations(
    site: SiteReading,
    *,
    expected: frozenset[str],
    probed: bool = True,
    last_seen: Mapping[str, tuple[Preset, ...]] | None = None,
) -> set[str]:
    observed = observe(site, expected=expected, last_seen=last_seen or {}, stations_probed=probed)
    return {s for s in (PROBED, UNPROBED) if observed.covers(AlertKey(K.STATION_DEAD, f"station:{s}"))}


def _holding(*streams: str) -> tuple[Preset, ...]:
    return tuple(Preset(slot, f"Radio {slot}", RADIO_SOURCE, "", s) for slot, s in enumerate(streams, start=1))


def test_a_speaker_that_stays_dead_pins_only_the_streams_it_last_held() -> None:
    # TWO is unplugged but still listed, which is expected to last: accept does not retire a
    # listed speaker. Holding every unprobed stream until it answers would mean a replaced dead
    # stream never clears and never recovers. Only a stream TWO last held can still be on it.
    site = _station_site(_healthy(), SpeakerReading(device=TWO, reachable=False))
    expected = frozenset({ONE.device_id, TWO.device_id})
    assert _stations(site, expected=expected, last_seen={TWO.device_id: _holding(PROBED)}) == {PROBED, UNPROBED}


def test_a_stream_a_dead_speaker_last_held_stays_held() -> None:
    site = _station_site(_healthy(), SpeakerReading(device=TWO, reachable=False))
    expected = frozenset({ONE.device_id, TWO.device_id})
    assert _stations(site, expected=expected, last_seen={TWO.device_id: _holding(UNPROBED)}) == {PROBED}


def test_a_dead_speaker_never_seen_holds_every_stream_it_could_not_show() -> None:
    site = _station_site(_healthy(), SpeakerReading(device=TWO, reachable=False))
    expected = frozenset({ONE.device_id, TWO.device_id})
    assert _stations(site, expected=expected, last_seen={ONE.device_id: _holding(UNPROBED)}) == {PROBED}


def test_a_speaker_the_service_lists_by_its_address_is_seen_once_it_identifies_itself() -> None:
    # The device list names it by address, so that is what `expected` holds; its reading resolves
    # to its own id. It was seen all the same, and must not hold every retired stream forever.
    by_address = DeviceRef(ONE.ip, ONE.ip, ONE.ip)
    site = _station_site(replace(_healthy(), device=by_address))
    assert _stations(site, expected=frozenset({ONE.ip})) == {PROBED, UNPROBED}


def test_a_speaker_read_twice_pins_what_it_last_held_rather_than_everything() -> None:
    # A stale address beside the live one: the speaker is not seen (both readings must speak),
    # so it pins what it held when last seen, which the live reading has just recorded.
    stale = SpeakerReading(device=replace(ONE, ip="192.0.2.99"), reachable=False)
    live = replace(_healthy(), presets=_holding(PROBED))
    site = _station_site(stale, live)
    last_seen = last_seen_presets({}, site)
    assert _stations(site, expected=frozenset({ONE.device_id}), last_seen=last_seen) == {PROBED, UNPROBED}


def test_what_a_speaker_last_held_is_recorded_from_every_trusted_reading() -> None:
    # Findings play no part: a speaker whose last-known-good is frozen by a fault still records
    # the stream the owner just put on it, so a later pass that cannot see it holds that stream.
    held = replace(_healthy(TWO), presets=_holding(UNPROBED))
    recorded = last_seen_presets({TWO.device_id: _holding(PROBED)}, _site(held))
    assert recorded == {TWO.device_id: _holding(UNPROBED), TWO.ip: _holding(UNPROBED)}
    later = _station_site(_healthy(), SpeakerReading(device=TWO, reachable=False))
    assert _stations(later, expected=frozenset({ONE.device_id, TWO.device_id}), last_seen=recorded) == {PROBED}


def test_a_speaker_the_service_lists_by_its_address_pins_what_it_held_once_it_dies() -> None:
    # The list names it by address, so a pass it does not answer files it under that address;
    # what it last held must be found there too, or its death pins every stream at the site.
    by_address = DeviceRef(ONE.ip, ONE.ip, ONE.ip)
    alive = replace(_healthy(), device=by_address, presets=_holding(PROBED))
    recorded = last_seen_presets({}, _site(alive))
    dead = _station_site(SpeakerReading(device=by_address, reachable=False))
    assert _stations(dead, expected=frozenset({ONE.ip}), last_seen=recorded) == {PROBED, UNPROBED}


def test_a_speaker_the_list_stops_naming_by_id_pins_what_it_held_under_its_address() -> None:
    # Seen while the list named it by id; the service then loses its info and lists it by address
    # just as it dies. The dead reading is filed under the address, so the record must be there.
    alive = replace(_healthy(), presets=_holding(PROBED))
    recorded = last_seen_presets({}, _site(alive))
    dead = _station_site(SpeakerReading(device=DeviceRef(ONE.ip, ONE.ip, ONE.ip), reachable=False))
    assert _stations(dead, expected=frozenset({ONE.ip}), last_seen=recorded) == {PROBED, UNPROBED}


@pytest.mark.parametrize("reverse", [False, True], ids=["in-order", "reversed"])
def test_a_speaker_read_twice_in_a_pass_records_what_both_readings_held(reverse: bool) -> None:
    # Which reading comes first is an accident of the listing: the record must not depend on it.
    readings = [replace(_healthy(), presets=_holding(PROBED)), replace(_healthy(), presets=_holding("", UNPROBED))]
    recorded = last_seen_presets({}, _site(*(reversed(readings) if reverse else readings)))
    assert {p.stream for p in recorded[ONE.device_id] if p.stream} == {PROBED, UNPROBED}


def test_an_untrusted_reading_leaves_what_a_speaker_last_held_as_it_was() -> None:
    before = {ONE.device_id: _holding(PROBED)}
    for untrusted in (
        SpeakerReading(device=ONE, reachable=False),
        replace(_healthy(), radio_ready=False, presets=()),
        replace(_healthy(), wedged=True, presets=()),
    ):
        assert last_seen_presets(before, _site(untrusted)) == before, untrusted


def test_a_site_pass_holds_every_station() -> None:
    assert _stations(_station_site(_healthy()), expected=frozenset({ONE.device_id}), probed=False) == set()


def test_a_station_pass_with_every_speaker_read_clears_a_stream_no_preset_holds_any_more() -> None:
    assert _stations(_station_site(_healthy()), expected=frozenset({ONE.device_id})) == {PROBED, UNPROBED}


@pytest.mark.parametrize(
    "unseen",
    [
        SpeakerReading(device=TWO, reachable=False),
        replace(_healthy(TWO), radio_ready=False),
        replace(_healthy(TWO), wedged=True),
        replace(_healthy(TWO), info=None),
    ],
    ids=["did-not-answer", "radio-not-ready", "wedged", "no-info"],
)
def test_a_station_pass_that_could_not_see_a_speaker_s_presets_holds_the_streams_it_did_not_probe(
    unseen: SpeakerReading,
) -> None:
    # The dead stream may still sit on the speaker whose presets were not seen (or not trusted);
    # clearing it would send a recovery for a station nobody fixed.
    site = _station_site(_healthy(), unseen)
    assert _stations(site, expected=frozenset({ONE.device_id, TWO.device_id})) == {PROBED}


def test_a_station_pass_missing_an_expected_speaker_holds_the_streams_it_could_not_see() -> None:
    assert _stations(_station_site(_healthy()), expected=frozenset({ONE.device_id, TWO.device_id})) == {PROBED}


def test_a_station_pass_without_the_device_list_holds_the_streams_it_did_not_probe() -> None:
    # With the service down, `expected` holds only speakers with a last-known-good; a listed speaker
    # never promoted is missing from it, and so is whatever stream only it holds.
    site = replace(_station_site(_healthy()), service=DOWN)
    assert _stations(site, expected=frozenset({ONE.device_id})) == {PROBED}


@pytest.mark.parametrize("order", ["stale-first", "live-first"])
def test_two_readings_of_one_speaker_cover_only_what_both_can_speak_for(order: str) -> None:
    # A device list that still holds a speaker's old IP next to its new one yields two readings
    # with one device id. Neither may clear what the other could not see, whatever their order.
    stale = SpeakerReading(device=replace(ONE, ip="192.0.2.99"), reachable=False)
    live = _healthy()
    readings = (stale, live) if order == "stale-first" else (live, stale)
    site = _station_site(*readings)
    assert _covered(site) == {K.UNREACHABLE}
    assert _stations(site, expected=frozenset({ONE.device_id})) == {PROBED}


# --- a present finding always counts ----------------------------------------------------------


def _readings_of_every_shape() -> list[SpeakerReading]:
    cloud = SpeakerInfo(ONE.device_id, ONE.name, "1234567", "https://streaming.bose.com/")
    unregistered = SpeakerInfo(ONE.device_id, ONE.name, "", "https://streaming.bose.com/")
    base = replace(_healthy(), info=cloud, clock_epoch=1)
    return [
        SpeakerReading(device=ONE, reachable=False),
        replace(base, info=None),
        replace(base, radio_ready=False),
        replace(base, wedged=True),
        replace(base, info=unregistered),
        replace(base, stored_rows=None),
        replace(base, stored_rows=(StoredRow(0, 2, RowVerdict.OK, "http://x/", ""),)),
        base,
    ]


@pytest.mark.parametrize("service", [UP, DOWN])
def test_every_finding_classify_emits_is_one_observe_covers_or_one_that_counts_uncovered(
    service: ServiceReading,
) -> None:
    # covers() answers "does the ABSENCE of a finding clear this key"; a finding that is present
    # counts whatever it says. They part only for fell-off, one key with three causes: a Bose
    # account URL is a fact on its own, while the device-list cause needs the service up and the
    # account-binding cause a settled speaker (radio READY, not wedged). Where either is unread
    # the key is held, yet a Bose URL still counts.
    for reading in _readings_of_every_shape():
        settled = reading.radio_ready and not reading.wedged
        counted_uncovered: set[FindingKind] = {K.FELL_OFF} if service is DOWN or not settled else set()
        site = _site(reading, service=service)
        observed = observe(site, expected=frozenset({ONE.device_id}), last_seen={}, stations_probed=False)
        for finding in classify_site(site, now=10_000_000, clock_tolerance_s=TOLERANCE_S):
            key = AlertKey.of(finding)
            assert observed.covers(key) or key.kind in counted_uncovered, (reading, finding)


def test_registry_foreign_and_absolute_location_are_covered_when_judged() -> None:
    # Every shape in `_readings_of_every_shape` uses a Bose-cloud margeURL on purpose (the
    # fell-off case above), so the registry is never judged there and no shape carries a preset:
    # classify never emits registry-foreign or absolute-location in that loop. A
    # witness with a real margeURL and an absolute preset reaches both kinds, so a future drift
    # between classify's and observe's rule order for them is caught here too.
    stream = "https://radio.example/witness"
    location = orion_location(stream, "Witness", service="http://192.0.2.10:8000")
    witness = replace(
        _healthy(),
        presets=(Preset(slot=1, name="Witness", source=RADIO_SOURCE, location=location, stream=stream),),
        stored_rows=None,
    )
    assert witness.info is not None
    foreign = (
        BmxService("TUNEIN", "http://198.51.100.20:8000/bmx/tunein"),
        BmxService(RADIO_SOURCE, "http://198.51.100.20:8000/core02/svc-bmx-adapter-orion/prod/orion"),
    )
    service = replace(UP, registry=foreign)
    site = _site(witness, service=service)
    observed = observe(site, expected=frozenset({ONE.device_id}), last_seen={}, stations_probed=False)
    findings = classify_site(site, now=SPEAKER_CLOCK, clock_tolerance_s=TOLERANCE_S)
    assert {f.kind for f in findings} == {K.REGISTRY_FOREIGN, K.ABSOLUTE_LOCATION}
    for finding in findings:
        assert observed.covers(AlertKey.of(finding))


# --- every kind has a rule --------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(FindingKind))
def test_every_kind_is_observed_by_a_complete_station_pass(kind: FindingKind) -> None:
    # A new FindingKind must be given an observation rule; one that falls through would be held
    # forever and its alerts would never recover.
    subjects = {
        K.SERVICE_DOWN: SERVICE_SUBJECT,
        K.DEVICE_ENTRY_UNREADABLE: "device-entry:x",
        K.STATION_DEAD: f"station:{PROBED}",
        K.NOTIFIER_FAILING: "notifier:ntfy",
        K.REGISTRY_FOREIGN: SERVICE_SUBJECT,
        K.REGISTRY_ENTRY_MISSING: SERVICE_SUBJECT,
        K.REGISTRY_UNREADABLE: SERVICE_SUBJECT,
        K.NO_SPEAKERS: SERVICE_SUBJECT,
    }
    observed = observe(
        _station_site(_healthy()), expected=frozenset({ONE.device_id}), last_seen={}, stations_probed=True
    )
    # The pass itself reads no Wi-Fi sample: what it read of them says which links are good again.
    observed = replace(observed, good_links=frozenset({ONE.device_id}))
    assert observed.covers(AlertKey(kind, subjects.get(kind, ONE.device_id)))


# --- a service that lists no speakers ---------------------------------------------------------


def test_a_pass_that_read_the_device_list_speaks_for_no_speakers() -> None:
    # Up, with a speaker or without: the list was read, so a no-speakers key it does not find clears.
    for site in (_site(), _site(_healthy())):
        observed = observe(site, expected=frozenset(), last_seen={}, stations_probed=False)
        assert observed.covers(AlertKey(K.NO_SPEAKERS, SERVICE_SUBJECT))


def test_a_pass_with_the_service_down_holds_no_speakers() -> None:
    # service-down speaks for that pass: a down service lists nothing, which says nothing new.
    observed = observe(_site(service=DOWN), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.NO_SPEAKERS, SERVICE_SUBJECT))


def test_no_speakers_is_raised_only_while_the_service_is_up_and_nothing_is_expected() -> None:
    assert [f.kind for f in nothing_to_watch(_site(), expected=frozenset())] == [K.NO_SPEAKERS]
    assert nothing_to_watch(_site(service=DOWN), expected=frozenset()) == ()
    # A speaker with a last-known-good the list lost is fell-off's to report, never a second key.
    assert nothing_to_watch(_site(), expected=frozenset({ONE.device_id})) == ()
    assert nothing_to_watch(_site(_healthy()), expected=frozenset({ONE.device_id})) == ()
    # An entry the service lists but nobody can read is device-entry-unreadable's.
    unreadable = replace(_site(), unreadable_device_entries=("not-an-ip",))
    assert nothing_to_watch(unreadable, expected=frozenset()) == ()


def test_a_pass_that_hears_only_an_empty_margeurl_holds_registry_foreign() -> None:
    reading = _healthy()
    assert reading.info is not None
    silent = replace(reading, info=replace(reading.info, marge_url=""))
    foreign = (BmxService("TUNEIN", "http://198.51.100.20:8000/bmx/tunein"),)
    service = replace(UP, url="http://127.0.0.1:8000", registry=foreign)
    observed = observe(_site(silent, service=service), expected=frozenset(), last_seen={}, stations_probed=False)
    assert not observed.covers(AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT))
