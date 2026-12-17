"""Planning a repair: what ``plan_repair`` adopts, and every reason it refuses (M3 Task 3).

Each guard test drives ``plan_repair`` with every OTHER check satisfied (a last-known-good equal to
the speaker, every peer holding the same station, the registry at the configured host), so the one
check under test is the only thing that can refuse, and the test asserts that check's exact reason.
"""

from __future__ import annotations

import ast
import base64
import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SERVICE,
    SIX,
    STREAMS,
    TARGET,
    THIN_AT_3,
    account_plan,
    account_view,
    orion_preset,
    orion_row,
    speaker_reading,
)
from soundtouch_watchdog.domain import repair_types
from soundtouch_watchdog.domain.classify import classify_speaker
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.locations import ORION_BASE_PATH, PLAYBACK_PATH, orion_location
from soundtouch_watchdog.domain.readings import (
    BmxService,
    DeviceRef,
    Preset,
    RowVerdict,
    SpeakerInfo,
    SpeakerReading,
    StoredRow,
)
from soundtouch_watchdog.domain.registry import foreign_services
from soundtouch_watchdog.domain.repair import RepairEvidence, RepairPlan, plan_repair
from soundtouch_watchdog.domain.repair_types import (
    Refusal,
    RefusalReason,
    RepairAction,
    RepairPlanSettings,
    RepairWrite,
    ServiceOrigin,
    StationKey,
)
from soundtouch_watchdog.domain.watch import Baseline

if TYPE_CHECKING:
    from collections.abc import Mapping

TOLERANCE_S = WatchdogSettings().clock_tolerance_s


def _origin_of(url: str) -> ServiceOrigin:
    origin = ServiceOrigin.of_url(url)
    assert origin is not None, url
    return origin


ORIGIN = _origin_of(SERVICE)
SETTINGS = RepairPlanSettings(speaker_service=ORIGIN, kinds=frozenset({FindingKind.ACCOUNT_SHORT}))
OTHER_STREAM = "https://other.example.com/live"
REGISTRY = (
    BmxService("TUNEIN", f"{SERVICE}/bmx/tunein"),
    BmxService("LOCAL_INTERNET_RADIO", f"{SERVICE}{ORION_BASE_PATH}"),
)


def _with_slot(reading: SpeakerReading, preset: Preset | None, *, slot: int = 3) -> SpeakerReading:
    kept = tuple(p for p in reading.presets if p.slot != slot)
    presets = tuple(sorted((*kept, preset), key=lambda p: p.slot)) if preset is not None else kept
    return replace(reading, presets=presets)


TARGET_READING = speaker_reading(TARGET)
PEER_READING = speaker_reading(PEER)
BASELINE = Baseline(device=TARGET, account=ACCOUNT, presets=SIX, taken_at=NOW - 3600)
VIEW = account_view(at=NOW - 600, slot_since={TARGET.device_id: {3: NOW - 900}})


def _account_short(reading: SpeakerReading) -> Finding:
    """The ``account-short`` finding classification gives this reading, as a pass would hand it over."""
    found = [
        f
        for f in classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
        if f.kind is FindingKind.ACCOUNT_SHORT
    ]
    assert len(found) == 1, found
    return found[0]


def _plan(
    reading: SpeakerReading = TARGET_READING,
    *,
    finding: Finding | None = None,
    baseline: Baseline | None = BASELINE,
    peers: tuple[SpeakerReading, ...] = (PEER_READING,),
    devices: tuple[DeviceRef, ...] | None = None,
    registry: tuple[BmxService, ...] | None = REGISTRY,
    settings: RepairPlanSettings = SETTINGS,
    readings: Mapping[str, SpeakerReading] | None = None,
) -> RepairPlan | Refusal:
    if readings is None:
        readings = {r.device.device_id: r for r in (reading, *peers)}
    members = devices if devices is not None else tuple(r.device for r in (reading, *peers))
    return plan_repair(
        finding if finding is not None else _account_short(reading),
        reading,
        baseline,
        evidence=RepairEvidence(account_devices=members, account_readings=readings, quiet_view=VIEW, registry=registry),
        settings=settings,
    )


def _reason(result: RepairPlan | Refusal) -> RefusalReason:
    assert isinstance(result, Refusal), result
    assert result.subject == TARGET.device_id
    assert result.detail
    return result.reason


def _planned(result: RepairPlan | Refusal) -> RepairPlan:
    assert isinstance(result, RepairPlan), result
    return result


def _plan_everyone_holding(
    preset: Preset, *, registry: tuple[BmxService, ...] = REGISTRY, settings: RepairPlanSettings = SETTINGS
) -> RepairPlan | Refusal:
    """Plan with target, last-known-good and peer all holding ``preset``, so only the location can refuse."""
    target = _with_slot(TARGET_READING, preset, slot=preset.slot)
    peer = _with_slot(PEER_READING, preset, slot=preset.slot)
    return _plan(
        target, baseline=replace(BASELINE, presets=target.presets), peers=(peer,), registry=registry, settings=settings
    )


# --- what a plan holds -------------------------------------------------------------------------


def test_plans_one_adopt_of_the_speaker_s_own_preset_per_slot_the_account_lacks() -> None:
    plan = _planned(_plan())
    expected = SIX[2]
    assert plan.writes == (
        RepairWrite(
            action=RepairAction.ADOPT,
            device=TARGET,
            slot=3,
            location=expected.location,
            name=expected.name,
        ),
    )
    assert (plan.account, plan.kind, plan.target) == (ACCOUNT, FindingKind.ACCOUNT_SHORT, TARGET)
    assert plan.planned_from is TARGET_READING
    assert plan.account_devices == (TARGET, PEER)
    assert plan.quiet_view is VIEW


def test_a_plan_that_writes_nothing_cannot_be_built() -> None:
    # The repair step reads the last adopt's answer to say how it ended; a plan with no write has
    # none, and planning refuses an account with no button to adopt before it builds one.
    with pytest.raises(ValueError, match="writes nothing"):
        replace(account_plan(), writes=())


def test_a_clock_reset_finding_is_never_planned_as_an_adopt() -> None:
    # Even switched on in the settings, clock-reset is not a preset adopt: only the clock planner acts on it.
    finding = Finding(
        FindingKind.CLOCK_RESET, TARGET.device_id, TARGET.name, "speaker clock is +1.0 h from the watchdog's"
    )
    settings = RepairPlanSettings(
        speaker_service=ORIGIN, kinds=frozenset({FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET})
    )
    result = _plan(finding=finding, settings=settings)
    assert _reason(result) is RefusalReason.KIND_NOT_ENABLED


def test_the_planned_slots_are_the_buttons_the_finding_names() -> None:
    # A Finding carries no slot numbers, so the plan re-derives them from the reading; this pins
    # that the derivation and the finding's own detail name the same buttons.
    rows = tuple(r for r in THIN_AT_3 if r.slot not in {2, 5})
    reading = speaker_reading(TARGET, rows=rows)
    finding = _account_short(reading)
    plan = _planned(_plan(reading, finding=finding, peers=(speaker_reading(PEER, rows=rows),)))
    slots = tuple(w.slot for w in plan.writes)
    assert slots == (2, 3, 5)
    assert finding.detail == f"button(s) {', '.join(map(str, slots))} missing in the service's copy"


def test_the_slots_come_from_the_reading_not_from_the_finding_s_text() -> None:
    # A detail naming a button outside the presets plans nothing for it: only the reading decides.
    finding = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 9 missing")
    assert [w.slot for w in _planned(_plan(finding=finding)).writes] == [3]


def test_a_reading_that_shows_no_thin_button_plans_nothing() -> None:
    full = tuple(orion_row(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
    reading = speaker_reading(TARGET, rows=full)
    finding = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing")
    assert (
        _reason(_plan(reading, finding=finding, peers=(speaker_reading(PEER, rows=full),))) is RefusalReason.PLAN_STALE
    )


def test_a_finding_about_another_speaker_is_a_caller_error() -> None:
    finding = Finding(FindingKind.ACCOUNT_SHORT, PEER.device_id, PEER.name, "button(s) 3 missing")
    with pytest.raises(ValueError, match="F0F000000002"):
        _plan(finding=finding)


# --- G3: the relative form, and the absolute form at the configured host ------------------------


@pytest.mark.parametrize(
    "location",
    [
        pytest.param(orion_location(STREAMS[2], "Station 3"), id="relative"),
        pytest.param(orion_location(STREAMS[2], "Station 3", service=SERVICE), id="absolute-at-configured-host"),
    ],
)
def test_adopts_the_relative_form_and_the_configured_host_only(location: str) -> None:
    # The registry advertises the Orion base URL at the configured host, so (b2) passes; these
    # are the controls of G3c. The last-known-good and the peer keep the relative spelling: one
    # station in two spellings is still one station.
    target = _with_slot(TARGET_READING, orion_preset(3, STREAMS[2], location=location))
    plan = _planned(_plan(target))
    assert [(w.slot, w.location, StationKey.of_write(w).compares_as) for w in plan.writes] == [
        (3, location, STREAMS[2])
    ]


# --- G3c: never a location the account must not share -------------------------------------------


def _legacy(stream: str) -> str:
    # Padded, as the service decodes it, so the legacy form is refused as the legacy form and not
    # as a blob that names no stream.
    blob = base64.urlsafe_b64encode(stream.encode()).decode()
    return f"{SERVICE}{PLAYBACK_PATH}{blob}"


@pytest.mark.parametrize(
    "location",
    [
        pytest.param(orion_location(STREAMS[2], "Station 3", service="http://content.api.bose.io"), id="bose-host"),
        pytest.param(orion_location(STREAMS[2], "Station 3", service="http://127.0.0.1:8000"), id="loopback"),
        pytest.param(orion_location(STREAMS[2], "Station 3", service="http://198.51.100.20:8000"), id="other-host"),
        pytest.param(orion_location(STREAMS[2], "Station 3", service="http://192.0.2.10:8080"), id="other-port"),
        pytest.param(_legacy(STREAMS[2]), id="legacy-form"),
    ],
)
def test_never_adopts_a_foreign_location(location: str) -> None:
    # The registry points at the configured host, so (b2) cannot be what refuses.
    preset = orion_preset(3, STREAMS[2], location=location)
    assert _reason(_plan_everyone_holding(preset)) is RefusalReason.FOREIGN_LOCATION


@pytest.mark.parametrize(
    "location",
    [
        pytest.param("", id="empty"),
        pytest.param("/station?data=not-base64!", id="does-not-decode"),
        pytest.param("/station", id="no-data"),
    ],
)
def test_never_adopts_a_location_that_names_no_stream(location: str) -> None:
    # Nothing could verify the adopt afterwards, and the account would share a button that plays nothing.
    preset = orion_preset(3, "", location=location)
    assert _reason(_plan_everyone_holding(preset)) is RefusalReason.FOREIGN_LOCATION


BACKSLASH, TAB = chr(92), chr(9)

#: Service URLs that name the configured host:port to one URL parser and something else, or
#: something ambiguous, to another. libcurl-style parsers split userinfo at the LAST "@" and see
#: no delimiter in a backslash; WHATWG parsers end the authority at a backslash. A location or a
#: registry entry spelt like this can make a speaker contact a host no check looked at.
AMBIGUOUS_SERVICES = [
    pytest.param(f"http://192.0.2.10:8000{BACKSLASH}@evil.example", id="backslash-at-after-the-host"),
    pytest.param(f"http://evil.example{BACKSLASH}@192.0.2.10:8000", id="backslash-at-before-the-host"),
    pytest.param(f"http://192.0.2.10:8000{BACKSLASH}evil.example", id="backslash-after-the-port"),
    pytest.param("http://192.0.2.10:8000@evil.example", id="at-after-the-host"),
    pytest.param("http://evil.example@192.0.2.10:8000", id="userinfo-before-the-host"),
    pytest.param(f"http://192.0.2.10:8000{TAB}@evil.example", id="tab-then-at"),
    pytest.param(f"http://192.0.2.10:{TAB}8000", id="tab-inside-the-port"),
    pytest.param("http://192.0.2.10:8000 @evil.example", id="space-then-at"),
    pytest.param("http://192.0.2.10:8000%5C@evil.example", id="percent-5c-after-the-host"),
    pytest.param("http://evil.example%5C@192.0.2.10:8000", id="percent-5c-before-the-host"),
]


@pytest.mark.parametrize("service", AMBIGUOUS_SERVICES)
def test_never_adopts_a_location_two_parsers_could_read_apart(service: str) -> None:
    # The path is the Orion station path to every parser, so only the host judgement can refuse.
    preset = orion_preset(3, STREAMS[2], location=orion_location(STREAMS[2], "Station 3", service=service))
    assert _reason(_plan_everyone_holding(preset)) is RefusalReason.FOREIGN_LOCATION


def test_never_adopts_an_https_location_against_an_http_service() -> None:
    # Owner decision 2026-10-12: the scheme is compared too, fail-closed. A speaker told https
    # tries TLS on the plain-http port and the button plays nothing.
    location = orion_location(STREAMS[2], "Station 3", service="https://192.0.2.10:8000")
    assert (
        _reason(_plan_everyone_holding(orion_preset(3, STREAMS[2], location=location)))
        is RefusalReason.FOREIGN_LOCATION
    )


def _fullwidth(text: str) -> str:
    # The fullwidth forms sit 0xFEE0 above their ASCII originals, digits and the full stop alike.
    return "".join(chr(ord(char) + 0xFEE0) for char in text)


#: The service host 192.0.2.10 spelt so that pydantic still reads 192.0.2.10 (IDNA folds every
#: one of these back, and drops the extra trailing dots) while a client without IDN support that
#: resolves numbers the inet_aton way reads another name. The speakers' HTTP client was never
#: measured, so either reading may be the one a speaker acts on.
_RESPELT_SERVICE_HOSTS = [
    (_fullwidth("192.0.2.10"), "fullwidth-digits-and-dots"),
    ("".join(_fullwidth(char) if char.isdigit() else char for char in "192.0.2.10"), "fullwidth-digits"),
    (chr(0x3002).join(("192", "0", "2", "10")), "ideographic-full-stops"),
    ("192.0.2.10" + chr(0x34F), "combining-grapheme-joiner"),
    ("192.0.2.10" + chr(0xFE0F), "variation-selector"),
    ("192.0.2.10" + chr(0xFF0E), "fullwidth-trailing-dot"),
    ("192.0.2.10..", "two-trailing-dots"),
]
HOSTS_ONLY_ONE_PARSER_READS_AS_THE_SERVICE = [pytest.param(host, id=name) for host, name in _RESPELT_SERVICE_HOSTS]


@pytest.mark.parametrize("host", HOSTS_ONLY_ONE_PARSER_READS_AS_THE_SERVICE)
def test_never_adopts_a_location_whose_host_only_one_parser_reads_as_the_service(host: str) -> None:
    location = orion_location(STREAMS[2], "Station 3", service=f"http://{host}:8000")
    assert (
        _reason(_plan_everyone_holding(orion_preset(3, STREAMS[2], location=location)))
        is RefusalReason.FOREIGN_LOCATION
    )


def test_a_backslash_after_the_host_refuses_a_location_at_the_default_port() -> None:
    # A WHATWG parser ends the authority at the backslash and reads 192.0.2.10:80, the configured
    # service; an RFC 3986 parser reads the host "192.0.2.10\evil.example" on port 80. The
    # registry and the settings name port 80, so only the location can refuse.
    port_80 = _origin_of("http://192.0.2.10")
    location = orion_location(STREAMS[2], "Station 3", service=f"http://192.0.2.10{BACKSLASH}evil.example")
    preset = orion_preset(3, STREAMS[2], location=location)
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"http://192.0.2.10{ORION_BASE_PATH}"),)
    planned = _plan_everyone_holding(preset, registry=registry, settings=replace(SETTINGS, speaker_service=port_80))
    assert _reason(planned) is RefusalReason.FOREIGN_LOCATION


def test_a_percent_escape_in_the_host_refuses_a_location() -> None:
    # pydantic decodes %2e to a dot and drops it as a trailing dot (192.0.2.10); a parser that does
    # not decode escapes in a host reads "192.0.2.10%2e".
    location = orion_location(STREAMS[2], "Station 3", service="http://192.0.2.10%2e:8000")
    assert (
        _reason(_plan_everyone_holding(orion_preset(3, STREAMS[2], location=location)))
        is RefusalReason.FOREIGN_LOCATION
    )


#: The service host written as a number with one trailing dot. pydantic reads the address
#: (192.0.2.10); glibc's getaddrinfo, urllib, curl and Go's resolver all refuse the text, since
#: inet_aton does not read a trailing dot and a resolver does not look a number up as a name. So a
#: speaker told this host contacts nothing.
_NUMERIC_HOSTS_WITH_A_TRAILING_DOT = [
    ("192.0.2.10.", "dotted-quad"),
    ("3221225994.", "one-number"),
    ("0xc0.0.2.10.", "hex-part"),
]
NUMERIC_HOSTS_WITH_A_TRAILING_DOT = [pytest.param(host, id=name) for host, name in _NUMERIC_HOSTS_WITH_A_TRAILING_DOT]


@pytest.mark.parametrize("host", NUMERIC_HOSTS_WITH_A_TRAILING_DOT)
def test_never_adopts_a_location_at_a_numeric_host_with_a_trailing_dot(host: str) -> None:
    # Target and last-known-good hold the dotted spelling, the peer the working relative button
    # of the same station: an adopt would write a button that plays nothing over every speaker's.
    preset = orion_preset(
        3, STREAMS[2], location=orion_location(STREAMS[2], "Station 3", service=f"http://{host}:8000")
    )
    target = _with_slot(TARGET_READING, preset)
    planned = _plan(target, baseline=replace(BASELINE, presets=target.presets))
    assert _reason(planned) is RefusalReason.FOREIGN_LOCATION


@pytest.mark.parametrize("host", NUMERIC_HOSTS_WITH_A_TRAILING_DOT)
def test_never_adopts_through_a_registry_at_a_numeric_host_with_a_trailing_dot(host: str) -> None:
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"http://{host}:8000{ORION_BASE_PATH}"),)
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH
    assert foreign_services(registry, expected_urls=(SERVICE,)) == registry


def _playback_blob(stream: str) -> str:
    return base64.urlsafe_b64encode(stream.encode()).decode()


def _playback_text_in_the_query(stream: str) -> str:
    # An Orion location for OTHER_STREAM whose query also carries the legacy playback path and a
    # blob for ``stream``: the service's Orion handler serves its data parameter, OTHER_STREAM.
    return orion_location(OTHER_STREAM, "Station 3") + "&z=" + PLAYBACK_PATH + _playback_blob(stream)


def test_a_playback_path_in_an_orion_query_does_not_vouch_for_the_station() -> None:
    # Last-known-good and peer hold STREAMS[2]; the button plays OTHER_STREAM.
    target = _with_slot(TARGET_READING, orion_preset(3, STREAMS[2], location=_playback_text_in_the_query(STREAMS[2])))
    assert _reason(_plan(target, finding=_account_short(target))) is RefusalReason.SOURCES_DISAGREE


def test_an_adopt_is_compared_as_the_stream_the_service_serves() -> None:
    preset = orion_preset(3, STREAMS[2], location=_playback_text_in_the_query(STREAMS[2]))
    writes = _planned(_plan_everyone_holding(preset)).writes
    assert [StationKey.of_write(w).compares_as for w in writes] == [OTHER_STREAM]


def _orion_of(payload: str) -> str:
    return "/station?data=" + base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _a_second_stream_key(key: str) -> str:
    # The service's json.Unmarshal folds ``key`` onto streamUrl and lets it win, being last: the
    # button plays OTHER_STREAM while the exact key names STREAMS[2] (Go-verified).
    members = {"name": "Station 3", "imageUrl": "", "streamUrl": STREAMS[2]}
    payload = json.dumps(members, separators=(",", ":"))[:-1] + f",{json.dumps(key)}:{json.dumps(OTHER_STREAM)}}}"
    return _orion_of(payload)


STREAM_KEY_VARIANTS = [
    pytest.param("STREAMURL", id="upper"),
    pytest.param("StreamURL", id="mixed"),
    pytest.param(chr(0x17F) + "treamUrl", id="long-s"),
]


@pytest.mark.parametrize("key", STREAM_KEY_VARIANTS)
def test_a_case_variant_of_the_stream_key_does_not_vouch_for_the_station(key: str) -> None:
    # Last-known-good and peer hold STREAMS[2] canonically; the button plays OTHER_STREAM.
    target = _with_slot(TARGET_READING, orion_preset(3, STREAMS[2], location=_a_second_stream_key(key)))
    assert _reason(_plan(target, finding=_account_short(target))) is RefusalReason.SOURCES_DISAGREE


@pytest.mark.parametrize("key", STREAM_KEY_VARIANTS)
def test_never_adopts_a_location_whose_stream_key_the_service_reads_otherwise(key: str) -> None:
    # Every source holds the location, so only the location can refuse: no write may name
    # STREAMS[2] while the service serves OTHER_STREAM.
    preset = orion_preset(3, STREAMS[2], location=_a_second_stream_key(key))
    assert _reason(_plan_everyone_holding(preset)) is RefusalReason.FOREIGN_LOCATION


def _mixed_alphabets(stream: str) -> str:
    # URL-safe base64 with its first "_" written as the standard alphabet's "/" (%2F): the
    # service's decodeBase64URI tries each alphabet on its own, all fail, and it answers 500.
    payload = json.dumps({"name": "Station 3??>>", "imageUrl": "", "streamUrl": stream}, separators=(",", ":"))
    blob = base64.urlsafe_b64encode(payload.encode()).decode()
    assert "_" in blob and "-" in blob, "the fixture must need the URL-safe alphabet's own characters"
    return "/station?data=" + blob.replace("_", "%2F", 1)


MIXED_STREAM = "https://radio3.example.com/live?q=~~~&r=???>>"


def test_a_blob_mixing_base64_alphabets_does_not_vouch_for_the_station() -> None:
    # Last-known-good and peer hold MIXED_STREAM canonically; the button plays nothing.
    target = _with_slot(TARGET_READING, orion_preset(3, MIXED_STREAM, location=_mixed_alphabets(MIXED_STREAM)))
    peer = _with_slot(PEER_READING, orion_preset(3, MIXED_STREAM))
    baseline = replace(BASELINE, presets=_with_slot(TARGET_READING, orion_preset(3, MIXED_STREAM)).presets)
    result = _plan(target, finding=_account_short(target), baseline=baseline, peers=(peer,))
    assert _reason(result) is RefusalReason.SOURCES_DISAGREE


def test_never_adopts_a_blob_mixing_base64_alphabets() -> None:
    preset = orion_preset(3, MIXED_STREAM, location=_mixed_alphabets(MIXED_STREAM))
    assert _reason(_plan_everyone_holding(preset)) is RefusalReason.FOREIGN_LOCATION


#: Orion queries whose data parameter the service does not read as the one blob a check read.
#: AfterTouch's handler takes Query().Get("data"): the FIRST value, a blank one included.
DATA_PARAMETERS_THE_SERVICE_READS_OTHERWISE = [
    pytest.param("data=&data={blob}", id="blank-first"),
    pytest.param("data&data={blob}", id="bare-name-first"),
    pytest.param("data={blob}&data={blob}", id="twice-the-same"),
    pytest.param("data={other}&data={blob}", id="twice-different"),
]


@pytest.mark.parametrize("query", DATA_PARAMETERS_THE_SERVICE_READS_OTHERWISE)
def test_never_adopts_a_location_without_exactly_one_data_parameter(query: str) -> None:
    blob = orion_location(STREAMS[2], "Station 3").split("data=", 1)[1]
    other = orion_location(OTHER_STREAM, "Station 3").split("data=", 1)[1]
    location = "/station?" + query.format(blob=blob, other=other)
    assert (
        _reason(_plan_everyone_holding(orion_preset(3, STREAMS[2], location=location)))
        is RefusalReason.FOREIGN_LOCATION
    )


# --- G3e: the registry must point at the configured host --------------------------------------


@pytest.mark.parametrize(
    "registry",
    [
        pytest.param(
            (BmxService("LOCAL_INTERNET_RADIO", f"http://198.51.100.20:8000{ORION_BASE_PATH}"),), id="other-host"
        ),
        pytest.param((BmxService("LOCAL_INTERNET_RADIO", f"http://content.api.bose.io{ORION_BASE_PATH}"),), id="bose"),
        pytest.param((BmxService("TUNEIN", f"{SERVICE}/bmx/tunein"),), id="no-orion-service"),
        pytest.param((BmxService("LOCAL_INTERNET_RADIO", f"{SERVICE}/bmx/radio"),), id="radio-not-at-the-orion-path"),
        pytest.param((), id="empty"),
        pytest.param(None, id="unreadable"),
    ],
)
def test_never_adopts_unless_the_registry_points_at_the_configured_host(
    registry: tuple[BmxService, ...] | None,
) -> None:
    # A relative location, so (b) passes; G3's relative arm is the control.
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH


@pytest.mark.parametrize("service", AMBIGUOUS_SERVICES)
def test_never_adopts_through_a_registry_two_parsers_could_read_apart(service: str) -> None:
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"{service}{ORION_BASE_PATH}"),)
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH


def test_never_adopts_through_an_https_registry_against_an_http_service() -> None:
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"https://192.0.2.10:8000{ORION_BASE_PATH}"),)
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH


@pytest.mark.parametrize(
    ("service", "judged_ours"),
    [
        pytest.param(SERVICE, True, id="as-configured"),
        pytest.param("http://3221225994:8000", True, id="numeric-ipv4"),
        pytest.param("http://0xc0.0.2.10:8000", True, id="hex-ipv4"),
        pytest.param("HTTP://192.0.2.10:8000", True, id="upper-case-scheme"),
        pytest.param("http://198.51.100.20:8000", False, id="another-host"),
        pytest.param("https://192.0.2.10:8000", False, id="another-scheme"),
        pytest.param(f"http://192.0.2.10:8000{BACKSLASH}@evil.example", False, id="backslash-at"),
        pytest.param(f"http://192.0.2.10:8000{BACKSLASH}@content.api.bose.io", False, id="backslash-at-bose"),
        pytest.param("http://evil.example@192.0.2.10:8000", False, id="userinfo"),
    ],
)
def test_the_alert_and_the_repair_judge_a_registry_host_alike(service: str, *, judged_ours: bool) -> None:
    # One pass must never alert "registry foreign" and repair through that registry, nor the other
    # way round: both read the host through one normalisation.
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"{service}{ORION_BASE_PATH}"),)
    alerted = bool(foreign_services(registry, expected_urls=(SERVICE,)))
    planned = isinstance(_plan(registry=registry), RepairPlan)
    assert (not alerted, planned) == (judged_ours, judged_ours)


@pytest.mark.parametrize("host", HOSTS_ONLY_ONE_PARSER_READS_AS_THE_SERVICE)
def test_never_adopts_through_a_registry_whose_host_only_one_parser_reads_as_the_service(host: str) -> None:
    # The alert and the repair judge alike: both entries are foreign to the alert too.
    registry = (
        BmxService("TUNEIN", f"http://{host}:8000/bmx/tunein"),
        BmxService("LOCAL_INTERNET_RADIO", f"http://{host}:8000{ORION_BASE_PATH}"),
    )
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH
    assert foreign_services(registry, expected_urls=(SERVICE,)) == registry


def test_a_second_orion_entry_elsewhere_refuses_too() -> None:
    # A speaker may take either entry, so every one must name the configured host.
    registry = (*REGISTRY, BmxService("LOCAL_INTERNET_RADIO", f"http://198.51.100.20:8000{ORION_BASE_PATH}"))
    assert _reason(_plan(registry=registry)) is RefusalReason.HOST_MISMATCH


@pytest.mark.parametrize(
    ("base_url", "origin"),
    [
        pytest.param(f"{SERVICE}{ORION_BASE_PATH}/", ORIGIN, id="trailing-slash"),
        pytest.param(f"HTTP://192.0.2.10:8000{ORION_BASE_PATH}", ORIGIN, id="upper-case-scheme"),
        pytest.param(
            f"http://Speakers.Example.:8000{ORION_BASE_PATH}",
            ServiceOrigin(scheme="http", host="speakers.example", port=8000),
            id="host-case-dot",
        ),
        pytest.param(
            f"http://192.0.2.10:80{ORION_BASE_PATH}",
            ServiceOrigin(scheme="http", host="192.0.2.10", port=80),
            id="default-port-stated",
        ),
        pytest.param(
            f"http://192.0.2.10{ORION_BASE_PATH}",
            ServiceOrigin(scheme="http", host="192.0.2.10", port=80),
            id="default-port-implied",
        ),
        pytest.param(f"http://3221225994:8000{ORION_BASE_PATH}", ORIGIN, id="numeric-ipv4"),
    ],
)
def test_a_registry_spelling_of_the_configured_host_is_accepted(base_url: str, origin: ServiceOrigin) -> None:
    settings = replace(SETTINGS, speaker_service=origin)
    registry = (BmxService("LOCAL_INTERNET_RADIO", base_url),)
    assert [w.slot for w in _planned(_plan(registry=registry, settings=settings)).writes] == [3]


# --- G10: only what last-known-good agrees with ---------------------------------------------------


@pytest.mark.parametrize(
    "remembered",
    [
        pytest.param(orion_preset(3, OTHER_STREAM), id="another-stream"),
        pytest.param(orion_preset(3, STREAMS[2], name="Renamed"), id="another-name"),
    ],
)
def test_never_adopts_when_the_speaker_differs_from_last_known_good(remembered: Preset) -> None:
    # Every peer holds the same as the target and the registry points at the configured host.
    baseline = replace(BASELINE, presets=_with_slot(TARGET_READING, remembered).presets)
    assert _reason(_plan(baseline=baseline)) is RefusalReason.SOURCES_DISAGREE


def test_a_stored_stream_field_does_not_vouch_for_the_location() -> None:
    # The adopt writes the LOCATION, so the station is what the location decodes to; a stale
    # stream field naming the last-known-good's station must not let another one through.
    stale = orion_preset(3, STREAMS[2], location=orion_location(OTHER_STREAM, "Station 3"))
    target = _with_slot(TARGET_READING, stale)
    assert _reason(_plan(target, peers=(_with_slot(PEER_READING, stale),))) is RefusalReason.SOURCES_DISAGREE


def test_a_peer_s_stored_stream_field_does_not_vouch_for_its_location() -> None:
    stale = orion_preset(3, STREAMS[2], location=orion_location(OTHER_STREAM, "Station 3"))
    assert _reason(_plan(peers=(_with_slot(PEER_READING, stale),))) is RefusalReason.ACCOUNT_DIVERGES


def test_a_last_known_good_of_another_speaker_is_a_caller_error() -> None:
    # The caller looks the last-known-good up by the target's id; another speaker's means the
    # lookup is broken, and comparing against it would vouch for the target with a stranger's buttons.
    with pytest.raises(ValueError, match="F0F000000002"):
        _plan(baseline=replace(BASELINE, device=PEER))


def test_nothing_is_planned_without_a_last_known_good() -> None:
    assert _reason(_plan(baseline=None)) is RefusalReason.NO_SOURCE


def test_nothing_is_planned_for_a_button_the_last_known_good_never_held() -> None:
    baseline = replace(BASELINE, presets=_with_slot(TARGET_READING, None).presets)
    assert _reason(_plan(baseline=baseline)) is RefusalReason.NO_SOURCE


# --- G11: never a speaker reporting no account --------------------------------------------------


def test_never_repairs_a_speaker_reporting_no_account() -> None:
    reading = speaker_reading(TARGET, account="")
    finding = Finding(
        FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing in the service's copy"
    )
    assert _reason(_plan(reading, finding=finding)) is RefusalReason.NO_ACCOUNT


def test_never_repairs_a_speaker_that_did_not_answer() -> None:
    reading = SpeakerReading(device=TARGET, reachable=False, error="timed out")
    finding = Finding(
        FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing in the service's copy"
    )
    assert _reason(_plan(reading, finding=finding)) is RefusalReason.NOT_ANSWERING


# --- G12: only account-short, and never a button that is in both kinds ---------------------------


@pytest.mark.parametrize("case", ["a-disagrees-finding", "a-button-in-both-kinds"])
def test_disagrees_is_never_repaired(case: str) -> None:
    if case == "a-disagrees-finding":
        # Button 2 holds another station in the account's copy; the settings name disagrees too, so
        # only the rule that disagrees is never repairable can refuse it.
        rows = tuple(orion_row(2, OTHER_STREAM) if r.slot == 2 else r for r in THIN_AT_3)
        reading = speaker_reading(TARGET, rows=(*rows, orion_row(3, STREAMS[2])))
        finding = next(
            f
            for f in classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)
            if f.kind is FindingKind.DISAGREES
        )
        settings = replace(SETTINGS, kinds=frozenset({FindingKind.ACCOUNT_SHORT, FindingKind.DISAGREES}))
        assert _reason(_plan(reading, finding=finding, settings=settings)) is RefusalReason.KIND_NOT_ENABLED
        return
    # Button 3 is thin (its first broken row) AND holds a second row no button can recall, so one
    # button gives account-short and disagrees at once: refused (decision 1).
    rows = (
        *THIN_AT_3,
        orion_row(3, STREAMS[2], RowVerdict.EMPTY_CONTENT),
        orion_row(3, STREAMS[2], RowVerdict.UNKNOWN),
    )
    reading = speaker_reading(TARGET, rows=rows)
    assert {f.kind for f in classify_speaker(reading, now=NOW, clock_tolerance_s=TOLERANCE_S)} == {
        FindingKind.ACCOUNT_SHORT,
        FindingKind.DISAGREES,
    }
    assert _reason(_plan(reading, peers=(speaker_reading(PEER, rows=rows),))) is RefusalReason.BOTH_KINDS


def test_a_disagreement_on_another_button_does_not_block_the_thin_one() -> None:
    # Decision 1 refuses a BUTTON in both kinds, not a speaker that has both kinds on two buttons.
    stray = StoredRow(index=9, slot=0, verdict=RowVerdict.NO_SLOT, location="", name="stray")
    rows = (*THIN_AT_3, stray)
    reading = speaker_reading(TARGET, rows=rows)
    assert [w.slot for w in _planned(_plan(reading, peers=(speaker_reading(PEER, rows=rows),))).writes] == [3]


def test_a_kind_the_settings_leave_out_is_not_planned() -> None:
    settings = replace(SETTINGS, kinds=frozenset[FindingKind]())
    assert _reason(_plan(settings=settings)) is RefusalReason.KIND_NOT_ENABLED


# --- G19: only where the whole account agrees ---------------------------------------------------


@pytest.mark.parametrize(
    "peer_holds",
    [
        pytest.param(orion_preset(3, OTHER_STREAM), id="another-stream"),
        pytest.param(orion_preset(3, STREAMS[2], name="Renamed"), id="another-name"),
        pytest.param(None, id="nothing"),
    ],
)
def test_never_adopts_while_a_peer_holds_another_station(peer_holds: Preset | None) -> None:
    # Sharing is account-wide: adopting would overwrite the peer's button.
    peer = _with_slot(PEER_READING, peer_holds)
    assert _reason(_plan(peers=(peer,))) is RefusalReason.ACCOUNT_DIVERGES


@pytest.mark.parametrize(
    "peer",
    [
        pytest.param(SpeakerReading(device=PEER, reachable=False, error="timed out"), id="did-not-answer"),
        pytest.param(replace(PEER_READING, info=None), id="no-info"),
        pytest.param(replace(PEER_READING, reachable=False), id="unreachable-with-info"),
        pytest.param(replace(PEER_READING, stored_rows=None), id="stored-copy-unread"),
        pytest.param(replace(PEER_READING, radio_ready=False), id="radio-not-ready"),
        pytest.param(replace(PEER_READING, wedged=True), id="wedged"),
        pytest.param(None, id="not-read-at-all"),
    ],
)
def test_never_adopts_while_a_peer_did_not_answer(peer: SpeakerReading | None) -> None:
    # account_devices names the silent peer (a member known only by its last-known-good has no
    # reading of its own), so the plan must not judge the account without it.
    peers = (peer,) if peer is not None else ()
    assert _reason(_plan(peers=peers, devices=(TARGET, PEER))) is RefusalReason.ACCOUNT_NOT_READ


def test_a_peer_answering_as_another_box_is_not_read() -> None:
    # The address passed to another speaker: whatever that box holds says nothing about the peer.
    stranger = SpeakerInfo(device_id="F0F000000009", name="Speaker 9", account=ACCOUNT, marge_url=SERVICE)
    peer = replace(PEER_READING, info=stranger)
    assert _reason(_plan(peers=(peer,))) is RefusalReason.ACCOUNT_NOT_READ


def test_a_reading_filed_under_a_peer_s_id_is_not_that_peer() -> None:
    # A mis-keyed mapping hands the target's own reading in as the peer's, which agrees with the
    # target by construction; the real peer holds another station at the slot and was never read.
    readings = {TARGET.device_id: TARGET_READING, PEER.device_id: TARGET_READING}
    assert _reason(_plan(devices=(TARGET, PEER), readings=readings)) is RefusalReason.ACCOUNT_NOT_READ


def _hand_finding() -> Finding:
    # Classification raises no finding for a speaker it cannot trust, so these tests hand one in.
    return Finding(
        FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing in the service's copy"
    )


@pytest.mark.parametrize("devices", [(TARGET, PEER), (PEER,)], ids=["target-listed", "target-not-listed"])
@pytest.mark.parametrize(
    ("target", "reason"),
    [
        pytest.param(replace(TARGET_READING, wedged=True), RefusalReason.WEDGED, id="wedged"),
        pytest.param(replace(TARGET_READING, radio_ready=False), RefusalReason.RADIO_NOT_READY, id="radio-not-ready"),
        pytest.param(
            replace(TARGET_READING, stored_rows=None), RefusalReason.ACCOUNT_NOT_READ, id="stored-copy-unread"
        ),
    ],
)
def test_never_plans_from_a_target_reading_classification_would_not_trust(
    target: SpeakerReading, reason: RefusalReason, devices: tuple[DeviceRef, ...]
) -> None:
    # The target's own presets are the source of the adopt, so they must be as trustworthy as a
    # peer's, whether or not the caller listed the target among the account's speakers.
    assert _reason(_plan(target, finding=_hand_finding(), devices=devices)) is reason


@pytest.mark.parametrize("devices", [(PEER,), ()], ids=["peer-only", "nobody"])
def test_never_plans_for_an_account_list_that_leaves_the_target_out(devices: tuple[DeviceRef, ...]) -> None:
    # The list names the account the writes change; one without the target is not that account.
    assert _reason(_plan(devices=devices)) is RefusalReason.ACCOUNT_NOT_READ


def test_two_speakers_with_one_name_are_told_apart_by_device_id() -> None:
    twin = DeviceRef(ip="192.0.2.13", device_id="F0F000000003", name=TARGET.name)
    peer = _with_slot(speaker_reading(twin), orion_preset(3, OTHER_STREAM))
    assert _reason(_plan(peers=(peer,))) is RefusalReason.ACCOUNT_DIVERGES


def test_a_peer_spelling_the_same_station_absolutely_agrees() -> None:
    absolute = orion_preset(3, STREAMS[2], location=orion_location(STREAMS[2], "Station 3", service=SERVICE))
    peer = _with_slot(PEER_READING, absolute)
    assert [w.slot for w in _planned(_plan(peers=(peer,))).writes] == [3]


def test_the_checks_run_in_the_documented_order() -> None:
    # No account, then the kind, then the source, then the location, then the registry, then the
    # account: a reading failing every check names the first.
    legacy = orion_preset(3, STREAMS[2], location=_legacy(STREAMS[2]))
    finding = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3 missing")
    silent = (SpeakerReading(device=PEER, reachable=False),)
    no_account = _with_slot(speaker_reading(TARGET, account=""), legacy)
    assert _reason(_plan(no_account, finding=finding, peers=silent, registry=None)) is RefusalReason.NO_ACCOUNT
    reading = _with_slot(TARGET_READING, legacy)
    assert _reason(_plan(reading, baseline=None, peers=silent, registry=None)) is RefusalReason.NO_SOURCE
    remembered = replace(BASELINE, presets=reading.presets)
    foreign = _plan(reading, baseline=remembered, peers=silent, registry=None)
    assert _reason(foreign) is RefusalReason.FOREIGN_LOCATION
    assert _reason(_plan(peers=silent, registry=None)) is RefusalReason.HOST_MISMATCH
    assert _reason(_plan(peers=silent)) is RefusalReason.ACCOUNT_NOT_READ


# --- the speaker-reachable origin -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("http://Speakers.Example.:80/x", ServiceOrigin(scheme="http", host="speakers.example", port=80)),
        ("https://[2001:DB8::1]/", ServiceOrigin(scheme="https", host="2001:db8::1", port=443)),
        ("http://2130706433:8000", ServiceOrigin(scheme="http", host="127.0.0.1", port=8000)),
        ("http://192.0.2.10:8000/core02", ORIGIN),
    ],
)
def test_an_origin_is_the_host_and_port_a_resolver_would_contact(url: str, origin: ServiceOrigin) -> None:
    assert ServiceOrigin.of_url(url) == origin


@pytest.mark.parametrize("url", ["", "/station?data=x", "ftp://192.0.2.10/", "http://", "not a url"])
def test_a_text_naming_no_http_host_has_no_origin(url: str) -> None:
    assert ServiceOrigin.of_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        *AMBIGUOUS_SERVICES,
        pytest.param(f"http:{BACKSLASH * 2}evil.example/", id="backslashes-for-slashes"),
        pytest.param("http:/evil.example/", id="one-slash"),
        pytest.param(f"http://192.0.2.10:8000/{chr(0)}", id="control-character"),
        pytest.param(" http://192.0.2.10:8000", id="leading-space"),
    ],
)
def test_a_url_two_parsers_could_read_apart_has_no_origin(url: str) -> None:
    # Fail closed: no origin means every caller refuses, rather than trusting one parser's reading.
    assert ServiceOrigin.of_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        *(pytest.param(f"http://{host}:8000/", id=name) for host, name in _RESPELT_SERVICE_HOSTS),
        # The KELVIN SIGN lower-cases to an ASCII k in both parsers' readings, so only the
        # characters as written show that a client without IDN support asks for another name.
        pytest.param(f"http://spea{chr(0x212A)}ers.example:8000/", id="kelvin-sign"),
        # pydantic reads an empty hex part as 0 (0.0.2.10); inet_aton refuses it, so a client
        # resolves the text as a name.
        pytest.param("http://0x.0.2.10:8000/", id="empty-hex-part"),
        pytest.param(f"http://192.0.2.10{BACKSLASH}evil.example/", id="backslash-default-port"),
        pytest.param("http://192.0.2.10%2e:8000/", id="percent-escaped-dot"),
        # A number with a trailing dot: pydantic reads the address, a resolver refuses the text.
        *(
            pytest.param(f"http://{host}:8000/", id=f"trailing-dot-{name}")
            for host, name in _NUMERIC_HOSTS_WITH_A_TRAILING_DOT
        ),
    ],
)
def test_a_host_another_client_would_read_otherwise_has_no_origin(url: str) -> None:
    assert ServiceOrigin.of_url(url) is None


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        # A NAME with one trailing dot resolves as the name (``localhost.`` does); a number does
        # not (NUMERIC_HOSTS_WITH_A_TRAILING_DOT).
        pytest.param(
            "http://speakers.example.:8000/",
            ServiceOrigin(scheme="http", host="speakers.example", port=8000),
            id="name-with-one-trailing-dot",
        ),
        pytest.param("http://0300.0.2.10:8000/", ORIGIN, id="octal-part"),
        pytest.param("http://0XC0.0.2.0xa:8000/", ORIGIN, id="hex-parts"),
        pytest.param("http://192.0.522:8000/", ORIGIN, id="three-parts"),
        pytest.param(
            "http://[2001:db8:0:0::1]:8000/",
            ServiceOrigin(scheme="http", host="2001:db8::1", port=8000),
            id="ipv6-not-compressed",
        ),
        pytest.param(
            "http://[::ffff:192.0.2.10]:8000/",
            ServiceOrigin(scheme="http", host="::ffff:c000:20a", port=8000),
            id="ipv4-mapped-ipv6",
        ),
    ],
)
def test_a_host_every_client_reads_alike_keeps_its_origin(url: str, origin: ServiceOrigin) -> None:
    # Both readings name one address however it is spelt, so planning may compare it.
    assert ServiceOrigin.of_url(url) == origin


def test_the_scheme_is_part_of_the_origin() -> None:
    assert ServiceOrigin.of_url("https://192.0.2.10:8000") != ServiceOrigin.of_url("http://192.0.2.10:8000")


def test_an_origin_prints_as_host_and_port() -> None:
    ipv6 = ServiceOrigin(scheme="https", host="2001:db8::1", port=443)
    assert (str(ORIGIN), str(ipv6)) == ("http://192.0.2.10:8000", "https://[2001:db8::1]:443")


# --- layering -------------------------------------------------------------------------------------


def test_repair_types_imports_neither_watch_nor_repair() -> None:
    # watch.py (Task 4) and repair.py both need these types; importing either back would close a cycle.
    source = Path(repair_types.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            imported.add(f"{'.' * node.level}{node.module or ''}")
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert imported, "the scan found no import at all, so it proves nothing"
    assert not {name for name in imported if name.rsplit(".", 1)[-1] in {"watch", "repair"}}


def test_every_refusal_reason_has_its_wire_name() -> None:
    # The values reach logs, messages and the state file; they are derived from the names, so pin them.
    assert [r.value for r in RefusalReason] == [
        "disabled",
        "latched",
        "kind-not-enabled",
        "no-account",
        "radio-not-ready",
        "wedged",
        "not-answering",
        "sources-disagree",
        "no-source",
        "host-mismatch",
        "foreign-location",
        "account-not-read",
        "account-diverges",
        "plan-stale",
        "not-confirmed",
        "in-cooldown",
        "slot-not-confirmed",
        "not-quiet",
        "in-window",
        "one-per-pass",
        "state-moved",
        "both-kinds",
        "no-time",
        "budget-too-small",
        "report-owed",
        "nothing-written",
        "held-until-released",
        "copy-thin",
        "set-differed",
        "peer-missed-pass",
    ]
    assert all(isinstance(r.value, str) for r in RefusalReason)
