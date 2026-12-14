"""One read-only check: read the site, classify it, and say what the exit code should be."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING

from ..domain.classify import classify_site
from ..domain.readings import ServiceStatus, SiteReading
from .site import read_site

if TYPE_CHECKING:
    from ..domain.findings import Finding
    from .site import SiteAccess

__all__ = ["REASON_NO_SPEAKERS", "REASON_SERVICE_DOWN", "CheckResult", "CheckVerdict", "run_check"]


class CheckVerdict(IntEnum):
    """The design's exit codes: 0 fine, 1 findings, 2 could not tell."""

    FINE = 0
    FINDINGS = 1
    UNKNOWN = 2


#: Why a check could not tell, as the table and the JSON envelope state it.
REASON_SERVICE_DOWN = "the AfterTouch service did not answer"
REASON_NO_SPEAKERS = "the service lists no speakers"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """What one check read, found, and concluded.

    ``reason`` says why the verdict is ``UNKNOWN`` and is ``""`` for every other verdict.
    """

    site: SiteReading
    findings: tuple[Finding, ...]
    verdict: CheckVerdict
    checked_at: int
    reason: str = ""


def run_check(access: SiteAccess, *, max_parallel: int, probe_stations: bool, clock_tolerance_s: int) -> CheckResult:
    """Read and classify one site once, read-only."""
    site = read_site(access, max_parallel=max_parallel, probe_stations=probe_stations)
    now = access.clock.now()
    findings = classify_site(site, now=now, clock_tolerance_s=clock_tolerance_s)
    verdict, reason = _verdict(site, findings)
    return CheckResult(site=site, findings=findings, verdict=verdict, checked_at=now, reason=reason)


def _verdict(site: SiteReading, findings: tuple[Finding, ...]) -> tuple[CheckVerdict, str]:
    """Decide the exit-code verdict for one site reading and its findings, and why.

    A pass that read no speaker checked nothing, so it can only say ``UNKNOWN``: an empty device
    list is what a reset service, a broken discovery or a URL pointing at the wrong instance all
    look like, and reporting that as fine is the costly mistake for a watchdog (C1 decision 5).
    Unreadable device entries are findings in their own right, so a list of only those alerts.

    Args:
        site: The pass's readings.
        findings: What ``classify_site`` found for that reading.

    Returns:
        The verdict and, for ``UNKNOWN``, the reason; ``FINDINGS`` when at least one finding
        alerts, ``FINE`` otherwise, both with an empty reason.
    """
    if not site.speakers and not site.unreadable_device_entries:
        down = site.service.status is ServiceStatus.DOWN
        return CheckVerdict.UNKNOWN, REASON_SERVICE_DOWN if down else REASON_NO_SPEAKERS
    if any(f.kind.alerts for f in findings):
        return CheckVerdict.FINDINGS, ""
    return CheckVerdict.FINE, ""
