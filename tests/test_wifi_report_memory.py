"""The report is built in memory that does not grow with the samples it reads.

A child process builds it over a real database, and its own peak is read: SQLite's memory is not
Python's, so tracing Python's allocations would miss it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import soundtouch_watchdog
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.domain.wifi import Sample, SshOutcome

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_linux

_DAY_S = 86_400
_DAYS = 14
_SPEAKERS = 8
_LAST_DAY = "2026-12-04"
_END = int(datetime(2026, 12, 5, tzinfo=UTC).timestamp())
#: What thirteen more days may add: their rows and hours, never their 150,000 samples.
_MARGIN_KIB = 8 * 1024


def _samples(day_start: int) -> Iterator[Sample]:
    for ts in range(day_start, day_start + _DAY_S, 60):
        for speaker in range(_SPEAKERS):
            lost = (ts // 60 + speaker) % 97 == 0
            yield Sample(
                device_id=f"F0F00000000{speaker}",
                ts=ts,
                name=f"Speaker {speaker}",
                ip=f"192.0.2.{speaker + 1}",
                reachable=not lost,
                ssh_outcome=SshOutcome.LOST if lost else SshOutcome.OK,
                connected=None if lost else True,
                bssid=None if lost else f"00:00:5e:00:53:{(ts // 7200 + speaker) % 3:02x}",
                ssid=None if lost else "Example-SSID",
                freq_mhz=None if lost else 5300,
                signal_dbm=None if lost else -60 - ts // 60 % 15,
                signal_avg_dbm=None,
                tx_bitrate_mbit=None,
                rx_bitrate_mbit=None,
                tx_retries=None,
                tx_failed=None if lost else ts // 600,
                tx_packets=None,
                rx_packets=None,
                inactive_ms=None,
                error="timed out" if lost else None,
                took_ms=700,
            )


def _built(database: Path, *, days: int) -> tuple[int, int]:
    """The child's peak in KiB and the samples of its first speaker."""
    ran = subprocess.run(
        [sys.executable, "-m", "wifi_report_child"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": str(Path(soundtouch_watchdog.__file__).parent.parent)},
        input=f"{database}\n{_LAST_DAY}\n{days}\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    peak, _took, samples = ran.stdout.split()
    return int(peak), int(samples)


def test_two_weeks_of_eight_speakers_take_no_more_memory_than_a_day(tmp_path: Path) -> None:
    database = tmp_path / DB_FILE_NAME
    with WatchdogDb.open(database) as store:
        for day in range(_DAYS):
            store.write_round(list(_samples(_END - (day + 1) * _DAY_S)))
    one_day, one_day_samples = _built(database, days=1)
    two_weeks, two_weeks_samples = _built(database, days=_DAYS)
    assert (one_day_samples, two_weeks_samples) == (1440, _DAYS * 1440)
    assert two_weeks - one_day < _MARGIN_KIB
