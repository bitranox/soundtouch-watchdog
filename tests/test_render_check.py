"""render_table: text a speaker or the AfterTouch service reported must not reach a real terminal
raw, since a control character there can start an escape sequence rather than just display oddly.
"""

from __future__ import annotations

from soundtouch_watchdog.adapters.cli.render_check import render_table
from soundtouch_watchdog.application.check import CheckResult, CheckVerdict
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.readings import DeviceRef, ServiceReading, ServiceStatus, SiteReading, SpeakerReading

_ESC = "\x1b[31m"
_DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name=f"Evil{_ESC}Red")


def _hostile_result() -> CheckResult:
    speaker = SpeakerReading(device=_DEVICE, reachable=True)
    findings = (Finding(FindingKind.UNREACHABLE, _DEVICE.device_id, f"Evil{_ESC}Red", f"did{_ESC}not answer"),)
    site = SiteReading(service=ServiceReading(ServiceStatus.UP, version=f"1.0{_ESC}"), speakers=(speaker,))
    return CheckResult(site=site, findings=findings, verdict=CheckVerdict.FINDINGS, checked_at=0)


def test_a_control_character_never_reaches_the_rendered_table() -> None:
    """The full ESC byte is gone from every field, but the visible text it decorated survives."""
    output = render_table(_hostile_result())
    assert "\x1b" not in output
    assert "Evil[31mRed" in output
    assert "did[31mnot answer" in output
    assert "1.0[31m" in output
