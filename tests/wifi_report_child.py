"""Build and render the Wi-Fi report of a stored database, then print what that took: run as a program.

``python -m wifi_report_child`` reads the database's path, the last day and the number of days from
standard input, a line each. It prints the process's peak memory in KiB, the seconds the build took,
and the samples of the first speaker, so a caller knows it read them.
"""

from __future__ import annotations

import re
import sys
import time
from datetime import UTC, date
from datetime import time as clock_time
from pathlib import Path

from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.wifi_report import WifiReportConfig, WifiReportPorts, build_report
from soundtouch_watchdog.domain.wifi_report import SignalLimits, day_windows
from soundtouch_watchdog.domain.wifi_report_due import ReportTime
from soundtouch_watchdog.domain.wifi_report_message import with_wifi_report


def main(database: str, last: str, days: str) -> None:
    """Build, compose and render, then print the three figures."""
    config = WifiReportConfig(
        site="home",
        due=ReportTime(clock_time(7), UTC),
        days=int(days),
        interval_s=60,
        limits=SignalLimits(),
        unknown_minutes=120,
    )
    ports = WifiReportPorts(open_samples=lambda: WatchdogDb.open(Path(database), read_only=True), names=None)
    started = time.perf_counter()
    report = build_report(config, ports, windows=day_windows(date.fromisoformat(last), days=int(days), tz=UTC))
    took = time.perf_counter() - started
    message = with_wifi_report(None, report)
    assert message.document is not None
    html_renderer(host="pi")(message.document)
    # The peak of this program alone: exec started it at zero.
    peak = re.search(r"^VmHWM:\s+([0-9]+) kB", Path("/proc/self/status").read_text(encoding="utf-8"), re.MULTILINE)
    assert peak is not None
    print(peak.group(1), f"{took:.2f}", sum(day.samples for day in report.speakers[0].days))


if __name__ == "__main__":
    main(*sys.stdin.read().splitlines())
