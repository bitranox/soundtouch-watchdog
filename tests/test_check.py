"""Application-layer check rule: two unreadable device entries and no speakers verdict FINDINGS."""

from __future__ import annotations

import json
import re
from pathlib import Path

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.application.check import CheckResult, CheckVerdict, run_check
from soundtouch_watchdog.domain.findings import FindingKind

NOW = 1_790_519_117
SETTINGS = WatchdogSettings(service_url="http://192.0.2.10:8000")
FIXTURES = Path(__file__).parent / "fixtures"


def test_two_unusable_device_entries_and_no_speakers_alert_twice() -> None:
    """Two device-list keys that are not valid IP addresses, with no registered speaker at all,
    must still read as two DEVICE_ENTRY_UNREADABLE findings and verdict FINDINGS."""
    site = FakeSite()
    site.devices_body = json.dumps({"success": True, "data": {"not-an-ip": {}, "also-bad": {}}}).encode()
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        result = run_check(access, max_parallel=4, probe_stations=False, clock_tolerance_s=3600)
    assert [f.kind for f in result.findings] == [
        FindingKind.DEVICE_ENTRY_UNREADABLE,
        FindingKind.DEVICE_ENTRY_UNREADABLE,
    ]
    assert result.verdict is CheckVerdict.FINDINGS
    assert result.reason == ""


def _check(site: FakeSite) -> CheckResult:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return run_check(access, max_parallel=4, probe_stations=False, clock_tolerance_s=3600)


def test_a_service_that_lists_no_speakers_is_unknown_and_says_why() -> None:
    """C1 decision 5: a pass that checked nothing must never read as fine."""
    result = _check(FakeSite())
    assert result.findings == ()
    assert result.verdict is CheckVerdict.UNKNOWN
    assert result.reason == "the service lists no speakers"


def test_a_down_service_says_why_it_could_not_tell() -> None:
    site = FakeSite()
    site.service_up = False
    result = _check(site)
    assert result.verdict is CheckVerdict.UNKNOWN
    assert result.reason == "the AfterTouch service did not answer"


def test_a_healthy_site_has_no_reason(home_site: FakeSite) -> None:
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINE
    assert result.reason == ""


def test_no_answering_speaker_and_a_differing_service_url_reports_no_registry_foreign(
    home_site: FakeSite,
) -> None:
    """With nobody heard, service_url alone may legitimately name the service differently than
    the speakers do, so the check must not judge the registry."""
    home_site.speakers["192.0.2.11"].reachable = False
    home_site.speakers["192.0.2.12"].reachable = False
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    result = _check(home_site)
    assert FindingKind.REGISTRY_FOREIGN not in [f.kind for f in result.findings]


def test_speakers_reporting_an_empty_margeurl_vouch_for_no_registry(home_site: FakeSite) -> None:
    """An empty margeURL names no address: the check must hold the registry, as with nobody heard,
    instead of reading a registry that merely does not name service_url as foreign."""
    for speaker in home_site.speakers.values():
        speaker.info = re.sub(rb"<margeURL>[^<]*</margeURL>", b"<margeURL></margeURL>", speaker.info)
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    result = _check(home_site)
    assert FindingKind.REGISTRY_FOREIGN not in [f.kind for f in result.findings]
