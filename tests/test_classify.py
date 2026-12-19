"""Classification rules, one test per rule and per capture that forced it."""

from __future__ import annotations

import base64
from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.classify import (
    classify_site,
    classify_speaker,
    compare_stored,
    registry_judged,
)
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.locations import ORION_PATH, PLAYBACK_PATH, orion_location
from soundtouch_watchdog.domain.readings import (
    BmxService,
    DeviceRef,
    Preset,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StationHolder,
    StationReading,
    StoredRow,
    StreamProbe,
    StreamVerdict,
)

TOLERANCE_S = WatchdogSettings().clock_tolerance_s

SERVICE = "http://192.0.2.10:8000"
NOW = 1_790_519_117
STREAMS = [f"https://radio{n}.example.com/live" for n in range(1, 7)]
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")


def _preset(slot: int, stream: str) -> Preset:
    location = orion_location(stream, f"Station {slot}")
    return Preset(slot=slot, name=f"Station {slot}", source="LOCAL_INTERNET_RADIO", location=location, stream=stream)


def _row(slot: int, stream: str, verdict: RowVerdict = RowVerdict.OK) -> StoredRow:
    return StoredRow(
        index=slot - 1,
        slot=slot,
        verdict=verdict,
        location=orion_location(stream, f"Station {slot}"),
        name=f"Station {slot}",
    )


SIX = tuple(_preset(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
SIX_ROWS = tuple(_row(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
HEALTHY = SpeakerReading(
    device=DEVICE,
    reachable=True,
    info=SpeakerInfo(device_id=DEVICE.device_id, name=DEVICE.name, account="1000001", marge_url=SERVICE),
    presets=SIX,
    radio_ready=True,
    clock_epoch=NOW - 5,
    stored_rows=SIX_ROWS,
)


def _kinds(reading: SpeakerReading) -> list[FindingKind]:
    return [f.kind for f in classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)]


def test_a_healthy_speaker_has_no_findings() -> None:
    assert _kinds(HEALTHY) == []


def test_an_unreachable_speaker_is_only_unreachable() -> None:
    reading = SpeakerReading(device=DEVICE, reachable=False, error="timed out")
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.UNREACHABLE]
    assert findings[0].detail == "timed out"
    assert findings[0].subject == DEVICE.device_id


def test_a_bose_marge_url_has_fallen_off() -> None:
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, info=replace(HEALTHY.info, marge_url="https://streaming.bose.com"))
    assert _kinds(reading) == [FindingKind.FELL_OFF]


def test_radio_not_ready_is_unreachable_and_nothing_about_presets() -> None:
    """C1 decision 8: one fault, one streak. A speaker that answers while its radio source is not
    READY cannot play, which is what 'unreachable' warns about; reporting it as a second kind
    would split one outage across two alternating streaks."""
    reading = replace(HEALTHY, radio_ready=False, presets=(), wedged=True, stored_rows=())
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.UNREACHABLE]
    assert findings[0].detail == "answers, but radio source LOCAL_INTERNET_RADIO is not READY"


def test_a_bose_marge_url_while_radio_not_ready_is_fell_off_and_unreachable() -> None:
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, radio_ready=False, info=replace(HEALTHY.info, marge_url="https://streaming.bose.com"))
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.FELL_OFF, FindingKind.UNREACHABLE]
    assert findings[0].detail == "account URL points at the Bose cloud (https://streaming.bose.com)"


def test_a_2015_clock_while_radio_not_ready_is_still_a_reset() -> None:
    reading = replace(HEALTHY, radio_ready=False, clock_epoch=1_436_214_410)
    assert _kinds(reading) == [FindingKind.CLOCK_RESET, FindingKind.UNREACHABLE]


def test_a_speaker_that_answers_without_info_is_not_said_to_have_not_answered() -> None:
    findings = classify_speaker(replace(HEALTHY, info=None), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.UNREACHABLE]
    assert findings[0].detail == "answers, but /info could not be read"


def test_a_2015_clock_is_a_reset() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=1_436_214_410)) == [FindingKind.CLOCK_RESET]


def test_a_clock_inside_the_tolerance_is_fine() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=NOW - TOLERANCE_S)) == []


def test_an_unread_clock_is_not_a_fault() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=None)) == []


def test_the_clock_is_judged_against_the_time_it_was_read_not_the_pass_start() -> None:
    # Read late in a long pass: right for the moment it was read, far from the pass's start.
    late = NOW + 2 * TOLERANCE_S
    assert _kinds(replace(HEALTHY, clock_epoch=late, clock_read_at=late)) == []


def test_a_stale_pass_start_cannot_hide_a_wrong_clock() -> None:
    late = NOW + 2 * TOLERANCE_S
    assert _kinds(replace(HEALTHY, clock_epoch=NOW, clock_read_at=late)) == [FindingKind.CLOCK_RESET]


def test_wedged_stops_before_the_stored_copy() -> None:
    assert _kinds(replace(HEALTHY, wedged=True, stored_rows=())) == [FindingKind.WEDGED]


def test_no_account_is_unregistered_and_masks_every_stored_copy_kind() -> None:
    """The firmware-20 capture: no account, and a service copy with no rows against six presets."""
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, info=replace(HEALTHY.info, account=""), stored_rows=())
    assert _kinds(reading) == [FindingKind.UNREGISTERED]


def test_service_lost_the_copy_is_account_short() -> None:
    findings = classify_speaker(replace(HEALTHY, stored_rows=()), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.ACCOUNT_SHORT]
    assert "1, 2, 3, 4, 5, 6" in findings[0].detail


def test_speaker_lost_a_button_the_service_has_is_short() -> None:
    reading = replace(HEALTHY, presets=tuple(p for p in SIX if p.slot != 3))
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.SHORT]
    assert "3" in findings[0].detail


def test_a_different_station_on_a_button_disagrees() -> None:
    rows = tuple(_row(2, STREAMS[4]) if r.slot == 2 else r for r in SIX_ROWS)
    assert _kinds(replace(HEALTHY, stored_rows=rows)) == [FindingKind.DISAGREES]


def test_a_different_station_on_a_button_names_only_the_button() -> None:
    rows = tuple(_row(2, STREAMS[4]) if r.slot == 2 else r for r in SIX_ROWS)
    findings = classify_speaker(replace(HEALTHY, stored_rows=rows), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.detail for f in findings] == ["button(s) 2 differ"]


def test_a_row_no_button_can_recall_disagrees() -> None:
    stray = StoredRow(index=6, slot=0, verdict=RowVerdict.NO_SLOT, location="", name="stray")
    findings = classify_speaker(
        replace(HEALTHY, stored_rows=(*SIX_ROWS, stray)), now=NOW, clock_tolerance_s=TOLERANCE_S
    )
    assert [f.kind for f in findings] == [FindingKind.DISAGREES]
    assert findings[0].detail == "1 row(s) no button can recall"


def test_a_second_ok_row_on_a_button_is_not_hidden_behind_the_first() -> None:
    """Keying the service's rows by button kept only the last one, so a second row holding
    another station at a button the speaker agrees with made the disagreement vanish."""
    rows = (SIX_ROWS[0], _row(2, STREAMS[4]), *SIX_ROWS[1:])
    comparison = compare_stored(SIX, rows)
    assert comparison.differing == (2,)
    assert comparison.unrecallable == 1
    assert _kinds(replace(HEALTHY, stored_rows=rows)) == [FindingKind.DISAGREES]


def test_a_duplicate_row_for_the_same_station_is_one_no_button_can_recall() -> None:
    rows = (*SIX_ROWS, _row(4, STREAMS[3]))
    comparison = compare_stored(SIX, rows)
    assert comparison.differing == ()
    assert comparison.unrecallable == 1


def test_an_unusable_row_at_a_held_button_is_only_thin_in_the_service() -> None:
    """One broken row is one fault: the button is thin in the service's copy (the fix is 'Take
    the speaker's'). Counting the same row as unrecallable too sent a second kind for it."""
    rows = tuple(_row(3, STREAMS[2], RowVerdict.EMPTY_CONTENT) if r.slot == 3 else r for r in SIX_ROWS)
    comparison = compare_stored(SIX, rows)
    assert comparison.thin_in_service == (3,)
    assert comparison.unrecallable == 0
    assert _kinds(replace(HEALTHY, stored_rows=rows)) == [FindingKind.ACCOUNT_SHORT]


def test_an_unusable_row_beside_an_ok_row_on_the_same_button_cannot_be_recalled() -> None:
    rows = (*SIX_ROWS, _row(3, STREAMS[2], RowVerdict.EMPTY_CONTENT))
    comparison = compare_stored(SIX, rows)
    assert comparison.thin_in_service == ()
    assert comparison.unrecallable == 1


def test_legacy_form_on_the_speaker_agrees_with_an_orion_row() -> None:
    """Comparing location strings would call this a disagreement; the stream is the same."""
    stream = STREAMS[5]
    encoded = base64.urlsafe_b64encode(stream.encode()).decode()
    legacy = Preset(
        slot=6,
        name="Station 6",
        source="LOCAL_INTERNET_RADIO",
        location=f"{SERVICE}{PLAYBACK_PATH}{encoded}?name=S",
        stream=stream,
    )
    reading = replace(HEALTHY, presets=(*SIX[:5], legacy))
    assert _kinds(reading) == []


def test_a_relative_preset_agrees_with_an_absolute_row_of_the_same_stream() -> None:
    rows = tuple(replace(r, location=orion_location(STREAMS[r.slot - 1], r.name, service=SERVICE)) for r in SIX_ROWS)
    assert _kinds(replace(HEALTHY, stored_rows=rows)) == []


def test_an_undecodable_blob_agrees_across_the_two_orion_spellings() -> None:
    """Without a stream to compare, the relative form decides, as upstream compares radio presets."""
    blob = "?data=%25%25not-base64"
    preset = Preset(slot=1, name="Odd", source="LOCAL_INTERNET_RADIO", location=f"/station{blob}", stream="")
    row = StoredRow(index=0, slot=1, verdict=RowVerdict.OK, location=f"{SERVICE}{ORION_PATH}{blob}", name="Odd")
    comparison = compare_stored((preset,), (row,))
    assert comparison.clean


def _absolute(preset: Preset) -> Preset:
    return replace(preset, location=orion_location(preset.stream, preset.name, service=SERVICE))


def test_presets_in_the_absolute_form_are_one_finding_naming_the_buttons() -> None:
    reading = replace(HEALTHY, presets=(*SIX[:3], *(_absolute(p) for p in SIX[3:])))
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.ABSOLUTE_LOCATION]
    assert "button(s) 4, 5, 6" in findings[0].detail
    assert findings[0].subject == DEVICE.device_id


def test_the_legacy_form_and_other_sources_are_not_absolute_orion_findings() -> None:
    stream = STREAMS[5]
    encoded = base64.urlsafe_b64encode(stream.encode()).decode()
    legacy = replace(SIX[5], location=f"{SERVICE}{PLAYBACK_PATH}{encoded}?name=S")
    other_source = replace(_absolute(SIX[4]), source="TUNEIN")
    assert _kinds(replace(HEALTHY, presets=(*SIX[:4], other_source, legacy))) == []


def test_an_absolute_preset_on_an_unregistered_speaker_is_still_reported() -> None:
    assert HEALTHY.info is not None
    reading = replace(
        HEALTHY, info=replace(HEALTHY.info, account=""), presets=tuple(_absolute(p) for p in SIX), stored_rows=()
    )
    assert _kinds(reading) == [FindingKind.ABSOLUTE_LOCATION, FindingKind.UNREGISTERED]


def test_a_wedged_speaker_s_presets_are_not_judged_for_their_form() -> None:
    reading = replace(HEALTHY, wedged=True, presets=tuple(_absolute(p) for p in SIX))
    assert _kinds(reading) == [FindingKind.WEDGED]


def test_an_absolute_preset_matches_a_relative_row() -> None:
    reading = replace(HEALTHY, presets=tuple(_absolute(p) for p in SIX))
    assert _kinds(reading) == [FindingKind.ABSOLUTE_LOCATION]


def _registry(host: str) -> tuple[BmxService, ...]:
    return (
        BmxService("TUNEIN", f"{host}/bmx/tunein"),
        BmxService("LOCAL_INTERNET_RADIO", f"{host}/core02/svc-bmx-adapter-orion/prod/orion"),
    )


def test_a_foreign_registry_is_one_finding_on_the_service_subject() -> None:
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=_registry("http://198.51.100.20:8000"))
    findings = classify_site(SiteReading(service=service, speakers=(HEALTHY,)), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.REGISTRY_FOREIGN, SERVICE_SUBJECT)]
    assert "198.51.100.20:8000" in findings[0].detail
    assert "LOCAL_INTERNET_RADIO" in findings[0].detail
    assert "TUNEIN" in findings[0].detail


def test_a_registry_on_the_speakers_address_is_not_foreign() -> None:
    """HEALTHY's margeURL is SERVICE; the watchdog itself reaches the service over loopback."""
    service = ServiceReading(status=ServiceStatus.UP, url="http://127.0.0.1:8000", registry=_registry(SERVICE))
    assert (
        classify_site(SiteReading(service=service, speakers=(HEALTHY,)), now=NOW, clock_tolerance_s=TOLERANCE_S) == ()
    )


def test_a_speaker_still_on_the_bose_cloud_is_not_heard_as_a_registry_vouch() -> None:
    """HEALTHY's margeURL is put on the Bose cloud, so it counts as no non-cloud speaker heard
    (decision 3): the mismatch against ``service_url`` alone cannot judge the registry, whether
    or not it is genuinely foreign, so the pass holds instead of guessing."""
    assert HEALTHY.info is not None
    on_cloud = replace(HEALTHY, info=replace(HEALTHY.info, marge_url="https://streaming.bose.com"))
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=_registry("http://198.51.100.20:8000"))
    findings = classify_site(SiteReading(service=service, speakers=(on_cloud,)), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert FindingKind.REGISTRY_FOREIGN not in [f.kind for f in findings]


def test_no_speaker_heard_and_a_registry_matching_service_url_alone_is_not_foreign() -> None:
    """No non-cloud margeURL heard, but the registry still names ``service_url``: that match can
    be trusted on its own, so the reading judges the registry clean rather than holding it."""
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=_registry(SERVICE))
    findings = classify_site(SiteReading(service=service, speakers=()), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert findings == ()
    assert registry_judged(SiteReading(service=service, speakers=())) is True


def test_no_speaker_heard_and_a_registry_not_matching_service_url_cannot_be_judged() -> None:
    """Nobody answered with a margeURL and the registry does not name ``service_url``:
    service_url may legitimately differ from what speakers use, so this reading cannot tell a
    foreign registry from a merely differently-named one."""
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=_registry("http://198.51.100.20:8000"))
    site = SiteReading(service=service, speakers=())
    assert classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S) == ()
    assert registry_judged(site) is False


def test_an_unread_registry_judges_nothing_of_what_it_advertises() -> None:
    # Unreadable is its own finding (below), and the only one: neither foreign nor missing entries
    # can be told from a registry that was never read.
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=None, registry_error="GET x: 404")
    site = SiteReading(service=service, speakers=(HEALTHY,))
    kinds = [f.kind for f in classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)]
    assert kinds == [FindingKind.REGISTRY_UNREADABLE]
    assert registry_judged(site) is False


def test_a_reading_cannot_hold_a_read_registry_and_a_read_error_at_once() -> None:
    # Such a reading would classify as entries missing while its error said it was never read.
    with pytest.raises(ValueError, match="registry"):
        ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=(), registry_error="GET x: 404")


def _site_findings(
    registry: tuple[BmxService, ...] | None, *speakers: SpeakerReading, error: str = ""
) -> list[Finding]:
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=registry, registry_error=error)
    site = SiteReading(service=service, speakers=speakers)
    return list(classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S))


def test_a_registry_without_its_tunein_entry_names_that_entry_missing() -> None:
    radio_only = tuple(s for s in _registry(SERVICE) if s.name != "TUNEIN")
    findings = _site_findings(radio_only, HEALTHY)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.REGISTRY_ENTRY_MISSING, SERVICE_SUBJECT)]
    assert "TUNEIN" in findings[0].detail
    assert "LOCAL_INTERNET_RADIO" not in findings[0].detail


def test_a_registry_without_both_entries_is_one_finding_naming_both() -> None:
    other = (BmxService("SIRIUSXM", f"{SERVICE}/bmx/siriusxm"),)
    findings = _site_findings(other, HEALTHY)
    assert [f.kind for f in findings] == [FindingKind.REGISTRY_ENTRY_MISSING]
    assert "LOCAL_INTERNET_RADIO" in findings[0].detail
    assert "TUNEIN" in findings[0].detail


def test_an_empty_registry_misses_both_entries() -> None:
    findings = _site_findings((), HEALTHY)
    assert [f.kind for f in findings] == [FindingKind.REGISTRY_ENTRY_MISSING]
    assert "LOCAL_INTERNET_RADIO" in findings[0].detail
    assert "TUNEIN" in findings[0].detail


def test_a_missing_entry_is_judged_with_no_speaker_heard() -> None:
    # Unlike registry-foreign, absence does not depend on which name the speakers use for the
    # service: a sleeping site reports it all the same.
    findings = _site_findings(())
    assert [f.kind for f in findings] == [FindingKind.REGISTRY_ENTRY_MISSING]


def test_an_entry_named_in_another_case_does_not_stand_in_for_the_missing_one() -> None:
    # The speakers look an entry up by its exact name, as foreign_services judges it.
    lowered = (BmxService("tunein", f"{SERVICE}/bmx/tunein"), *(s for s in _registry(SERVICE) if s.name != "TUNEIN"))
    findings = _site_findings(lowered, HEALTHY)
    assert [f.kind for f in findings] == [FindingKind.REGISTRY_ENTRY_MISSING]


def test_an_unreadable_registry_on_an_answering_service_is_one_finding_with_the_reason() -> None:
    findings = _site_findings(None, HEALTHY, error="GET /bmx/registry/v1/services: 404")
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.REGISTRY_UNREADABLE, SERVICE_SUBJECT)]
    assert "404" in findings[0].detail


def test_a_registry_never_asked_for_raises_no_unreadable_finding() -> None:
    # A reading that carries neither entries nor a reason never asked the registry at all.
    assert _site_findings(None, HEALTHY) == []


def test_a_down_service_is_service_down_and_never_registry_unreadable() -> None:
    # A down service is not asked for its registry; service-down speaks for the pass alone, even
    # where a reading carries a registry reason beside the down status.
    service = ServiceReading(
        status=ServiceStatus.DOWN, url=SERVICE, error="connection refused", registry_error="GET x: refused"
    )
    site = SiteReading(service=service, speakers=())
    kinds = [f.kind for f in classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)]
    assert kinds == [FindingKind.SERVICE_DOWN]


def test_a_foreign_registry_entry_is_escaped_in_the_detail() -> None:
    hostile = (BmxService("TUNEIN", "http://198.51.100.20:8000/\x1b[31mred"),)
    service = ServiceReading(status=ServiceStatus.UP, url=SERVICE, registry=hostile)
    findings = classify_site(SiteReading(service=service, speakers=(HEALTHY,)), now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert "\x1b" not in findings[0].detail


def test_an_unasked_service_judges_nothing_about_the_copy() -> None:
    assert _kinds(replace(HEALTHY, stored_rows=None)) == []


def test_compare_stored_reports_each_button_once() -> None:
    presets = tuple(p for p in SIX if p.slot != 1)
    rows = tuple(r for r in SIX_ROWS if r.slot != 2)
    rows = tuple(_row(3, STREAMS[0]) if r.slot == 3 else r for r in rows)
    comparison = compare_stored(presets, rows)
    assert comparison.missing_on_speaker == (1,)
    assert comparison.thin_in_service == (2,)
    assert comparison.differing == (3,)
    assert comparison.unrecallable == 0
    assert not comparison.clean


def test_a_down_service_is_one_finding_on_the_service_subject() -> None:
    site = SiteReading(service=ServiceReading(status=ServiceStatus.DOWN, error="refused"), speakers=())
    findings = classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT)]


@pytest.mark.parametrize("verdict", [v for v in StreamVerdict if not v.playable])
def test_an_unplayable_stream_is_one_station_finding(verdict: StreamVerdict) -> None:
    station = StationReading(
        stream=STREAMS[0],
        probe=StreamProbe(
            verdict=verdict, status=404 if verdict is StreamVerdict.DEAD else 200, content_type="text/html"
        ),
        holders=(
            StationHolder(speaker="Speaker 1", slot=1, name="Station 1"),
            StationHolder(speaker="Speaker 2", slot=1, name="Station 1"),
        ),
    )
    site = SiteReading(service=ServiceReading(status=ServiceStatus.UP), speakers=(HEALTHY,), stations=(station,))
    findings = classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.STATION_DEAD, f"station:{STREAMS[0]}")]
    assert "Speaker 1 button 1" in findings[0].detail
    assert verdict.value in findings[0].detail


def test_a_playable_stream_is_no_finding() -> None:
    station = StationReading(stream=STREAMS[0], probe=StreamProbe(StreamVerdict.AUDIO, 200, "audio/mpeg"), holders=())
    site = SiteReading(service=ServiceReading(status=ServiceStatus.UP), speakers=(), stations=(station,))
    assert classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S) == ()


def test_an_unreadable_device_key_holding_a_control_character_is_escaped() -> None:
    """Mutating the ``{entry!r}`` in ``_unreadable_entry`` to ``{entry}`` must fail this."""
    hostile = "192.0.2.11\x07"
    site = SiteReading(
        service=ServiceReading(status=ServiceStatus.UP), speakers=(), unreadable_device_entries=(hostile,)
    )
    findings = classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert len(findings) == 1
    assert repr(hostile) in findings[0].detail
    assert "\x07" not in findings[0].detail


def test_two_unusable_device_entries_and_no_speakers_alert_twice() -> None:
    site = SiteReading(
        service=ServiceReading(status=ServiceStatus.UP),
        speakers=(),
        unreadable_device_entries=("not-an-ip", "also-bad"),
    )
    findings = classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert [f.kind for f in findings] == [FindingKind.DEVICE_ENTRY_UNREADABLE, FindingKind.DEVICE_ENTRY_UNREADABLE]


def test_each_unusable_device_entry_is_its_own_subject() -> None:
    """The alert policy keys a streak by kind and subject; one shared subject would fold two
    broken entries into one alert and clear it while the other is still broken."""
    site = SiteReading(
        service=ServiceReading(status=ServiceStatus.UP),
        speakers=(),
        unreadable_device_entries=("not-an-ip", "also-bad"),
    )
    subjects = [f.subject for f in classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)]
    assert subjects == ["device-entry:not-an-ip", "device-entry:also-bad"]


def test_a_second_unusable_row_at_a_thin_button_cannot_be_recalled() -> None:
    """The first broken row is the button's thin entry; each one past it is an extra row, the
    same count a second OK row at one button gets."""
    rows = (
        *(r for r in SIX_ROWS if r.slot != 3),
        _row(3, STREAMS[2], RowVerdict.EMPTY_CONTENT),
        _row(3, STREAMS[2], RowVerdict.UNKNOWN),
    )
    comparison = compare_stored(SIX, rows)
    assert comparison.thin_in_service == (3,)
    assert comparison.unrecallable == 1


@pytest.mark.parametrize("verdict", [RowVerdict.NO_SLOT, RowVerdict.OUT_OF_RANGE])
def test_a_row_that_names_no_button_is_never_a_thin_entry(verdict: RowVerdict) -> None:
    """A speaker reporting a preset at button 0 must not swallow a no-slot row at slot 0."""
    zero = _preset(0, STREAMS[0])
    stray = StoredRow(index=6, slot=0, verdict=verdict, location="", name="stray")
    comparison = compare_stored((*SIX, zero), (*SIX_ROWS, stray))
    assert comparison.thin_in_service == (0,)
    assert comparison.unrecallable == 1


def test_the_unreachable_fix_covers_a_speaker_whose_radio_source_is_not_ready() -> None:
    """C1 decision 8 moved 'answers, radio not READY' onto this kind, so its fix must name that
    case too; power and network alone send the owner to a box that answered."""
    fix = FindingKind.UNREACHABLE.fix
    assert "power and network" in fix
    assert "not READY" in fix
    assert "soundtouch-decloud" in fix


def test_nothing_classify_finds_is_settled_by_accept() -> None:
    # classify measures against the service and the speaker, never against last-known-good.
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, info=replace(HEALTHY.info, marge_url="https://streaming.bose.com"), stored_rows=())
    findings = classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
    assert findings
    assert not any(finding.accept_may_fix for finding in findings)


@pytest.mark.parametrize(
    "marge_url", ["", "not a url", "/relative/only", "http://"], ids=["empty", "word", "path", "no-host"]
)
def test_a_margeurl_with_no_host_is_no_speaker_heard(marge_url: str) -> None:
    """A speaker reporting an empty or host-less margeURL names no address the registry could be
    checked against: it must count as no speaker heard, never as a vouch, or a registry that
    merely does not name ``service_url`` reads as foreign and alerts falsely."""
    assert HEALTHY.info is not None
    silent = replace(HEALTHY, info=replace(HEALTHY.info, marge_url=marge_url))
    service = ServiceReading(
        status=ServiceStatus.UP, url="http://127.0.0.1:8000", registry=_registry("http://aftertouch.example:8000")
    )
    site = SiteReading(service=service, speakers=(silent,))
    assert registry_judged(site) is False
    assert FindingKind.REGISTRY_FOREIGN not in [
        f.kind for f in classify_site(site, now=NOW, clock_tolerance_s=TOLERANCE_S)
    ]
