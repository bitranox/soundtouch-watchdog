"""Finding kinds: every kind names a fix, and only the intended kinds alert or repair."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.readings import RowVerdict, StreamVerdict


@pytest.mark.parametrize("kind", list(FindingKind))
def test_every_kind_names_a_fix(kind: FindingKind) -> None:
    assert kind.fix.strip()


def test_only_unregistered_and_absolute_location_stay_silent() -> None:
    """Both are reported; neither is a fault an owner must act on, so neither changes the verdict."""
    assert [k for k in FindingKind if not k.alerts] == [FindingKind.UNREGISTERED, FindingKind.ABSOLUTE_LOCATION]


def test_a_foreign_registry_alerts() -> None:
    assert FindingKind.REGISTRY_FOREIGN.alerts
    assert FindingKind.REGISTRY_FOREIGN.value == "registry-foreign"


def test_the_absolute_location_fix_names_aftertouch_s_health_quick_fix() -> None:
    assert FindingKind.ABSOLUTE_LOCATION.value == "absolute-location"
    assert "Health" in FindingKind.ABSOLUTE_LOCATION.fix
    assert "settings.json" in FindingKind.REGISTRY_FOREIGN.fix
    # A speaker reads the registry when it starts; a corrected registry reaches none until then.
    assert "reboot every speaker" in FindingKind.REGISTRY_FOREIGN.fix


def test_repairable_kinds_are_account_short_clock_reset_and_wedged() -> None:
    # disagrees is a person's choice that a wrong write would spread account-wide; short is
    # alerted with its fix line until its own repair is built.
    repairable = {k for k in FindingKind if k.repairable}
    assert repairable == {FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET, FindingKind.WEDGED}


def test_kind_values_are_the_wire_names() -> None:
    # The value is what reaches JSON, logs and mail; the enum repr differs across 3.10 and 3.11+.
    assert FindingKind.ACCOUNT_SHORT.value == "account-short"
    assert f"{FindingKind.FELL_OFF.value}" == "fell-off"


def test_a_finding_carries_its_kinds_fix() -> None:
    finding = Finding(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch", "connection refused")
    assert finding.kind.fix == FindingKind.SERVICE_DOWN.fix


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ok", RowVerdict.OK),
        ("no-slot", RowVerdict.NO_SLOT),
        ("something-new", RowVerdict.UNKNOWN),
        ("", RowVerdict.UNKNOWN),
    ],
)
def test_an_unknown_row_verdict_is_kept_as_unknown(raw: str, expected: RowVerdict) -> None:
    assert RowVerdict.parse(raw) is expected


def test_only_audio_is_playable() -> None:
    assert [v for v in StreamVerdict if v.playable] == [StreamVerdict.AUDIO]


def test_a_service_that_lists_no_speakers_is_a_site_fault_that_alerts() -> None:
    kind = FindingKind.NO_SPEAKERS
    assert kind.value == "no-speakers"
    assert kind.alerts
    assert kind.counted_in_passes
    assert not kind.names_a_speaker
    assert not kind.repairable
    assert "service_url" in kind.fix
    assert "redirected" in kind.fix
