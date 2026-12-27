"""A made-up site for the tests of the status socket: every field of every answer set."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from wifi_samples import ATTIC_5, HALL_5, SPEAKER, StoredSamples, lost, reading

from soundtouch_watchdog.adapters.api import Answers, SettingsAnswers
from soundtouch_watchdog.adapters.config.shown_settings import settings_desk
from soundtouch_watchdog.adapters.config.stored_settings import live_settings
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, message_routing
from soundtouch_watchdog.adapters.state import SettingsFile
from soundtouch_watchdog.application.live_status import (
    LiveFinding,
    LiveMessages,
    LivePreset,
    LiveRepair,
    LiveService,
    LiveSpeaker,
    LiveStatus,
    LiveView,
    Standing,
    WhoKnows,
)
from soundtouch_watchdog.application.watch_pass import PassKind
from soundtouch_watchdog.application.wifi_view import WifiView, WifiViewConfig
from soundtouch_watchdog.domain.account_repair import LatchReason
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.digest import VersionChange
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.readings import ServiceStatus
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.wifi import Interface, NetworkState, Sample, SpeakerAddress, SshOutcome, WifiSetEntry
from soundtouch_watchdog.domain.wifi_report import SignalLimits

if TYPE_CHECKING:
    from soundtouch_watchdog.application.ports import OpenSamples

NOW = 1_796_400_000 + 17
NOTIFIERS = ("email", "ntfy")
#: What the site's files say. ntfy alone is told of damaged data, and its deliveries fail, so that is still owed.
CONFIGURED = WatchdogSettings.model_validate(
    {
        "service_url": "http://192.0.2.10:8000",
        "alerts": {"site": "home", "timezone": "Europe/Vienna"},
        "intervals": {"site_pass_s": 3600, "pass_deadline_s": 900},
        "messages": {
            "email": {"corrupt_state": "never", "muted_kinds": ["unreachable"]},
            "ntfy": {"repairs": "never", "muted_kinds": ["unreachable"]},
        },
        "repair": {
            "enabled": True,
            "dry_run": False,
            "repair_budget_s": 400,
            "kinds": ["account-short", "clock-reset", "short"],
            "speaker_service_url": "http://192.0.2.10:8000",
            "account": {"dry_run": False},
            "short": {"dry_run": False},
        },
        "wifi": {"enabled": True},
    }
)
#: What was changed there at run time; nobody would hear of a preset repair any more.
CHANGES = {"messages.email.repairs": "never"}
_LIVE = live_settings(CONFIGURED, CHANGES, notifiers=NOTIFIERS)
_ROUTING = message_routing(_LIVE.settings, notifiers=NOTIFIERS)


@dataclass
class Clock:
    """A clock that stands."""

    at: int = NOW

    def now(self) -> int:
        """Its time."""
        return self.at


SPEAKER_A = LiveSpeaker(
    device_id=SPEAKER,
    name="Speaker A",
    ip="192.0.2.21",
    known_by=WhoKnows.BOTH,
    reachable=True,
    error="",
    read_at=NOW - 95,
    radio_ready=True,
    wedged=False,
    source="STANDBY",
    presets=(LivePreset(1, "Example Radio", "TUNEIN"),),
    presets_read=True,
    clock_offset_s=-3,
    last_good_at=NOW - 100,
    repairs=(
        LiveRepair(FindingKind.ACCOUNT_SHORT, NOW - 7290, RepairResult.DID_NOT_HOLD),
        LiveRepair(FindingKind.CLOCK_RESET, NOW - 10_890, ClockRepairResult.NO_SOURCE_ANSWERED),
    ),
)
SPEAKER_B = LiveSpeaker(
    device_id="F0F000000002",
    name="Speaker B",
    ip="192.0.2.22",
    known_by=WhoKnows.SERVICE_ONLY,
    reachable=False,
    error="ConnectTimeout: timed out",
    read_at=NOW - 100,
    radio_ready=None,
    wedged=None,
    source=None,
    presets=None,
    presets_read=False,
    clock_offset_s=None,
    last_good_at=None,
    repairs=(),
)
STATUS = LiveStatus(
    site=CONFIGURED.alerts.site_name(),
    pass_kind=PassKind.SITE,
    pass_at=NOW - 100,
    pass_duration_s=12.4,
    site_pass_s=CONFIGURED.intervals.site_pass_s,
    findings=(
        LiveFinding(
            kind=FindingKind.UNREACHABLE,
            subject="F0F000000002",
            name="Speaker B",
            detail="ConnectTimeout: timed out",
            since=NOW - 3700,
            standing=Standing.NOT_SENT,
            fix=FindingKind.UNREACHABLE.fix,
        ),
    ),
    finding_count=1,
    speakers=(SPEAKER_A, SPEAKER_B),
    service=LiveService(
        status=ServiceStatus.UP,
        version="v0.137.1",
        error="",
        changed=VersionChange(old="v0.136.0", new="v0.137.1", at=NOW - 90_000),
        unreadable_entries=0,
    ),
    messages=LiveMessages(
        silent=_ROUTING.sends_nothing,
        not_sent=tuple(sorted(_ROUTING.unrouted_kinds())),
        alerts_off=_ROUTING.reaches_nobody(MessagePart.ALERTS),
        failing_passes_off=_ROUTING.reaches_nobody(MessagePart.FAILING_PASSES),
        damaged_data_off=_ROUTING.reaches_nobody(MessagePart.CORRUPT_STATE),
        failing=(("ntfy", 2),),
    ),
    repairs_stopped=(LatchReason.DID_NOT_HOLD, NOW - 3700),
    repairs_paused=_LIVE.paused_repairs,
    state_replaced_at=None,
    samples_replaced_at=NOW - 7250,
    settings_replaced_at=None,
)


@dataclass
class Board:
    """What the loop shows."""

    view: LiveView = field(default_factory=lambda: LiveView(STATUS))


def samples() -> StoredSamples:
    """Two hours of one speaker: a dropout and a move to another access point."""
    return StoredSamples(
        {
            SPEAKER: [
                lost(ts) if NOW - 3900 <= ts < NOW - 3600 else reading(ts, link=HALL_5 if ts < NOW - 1800 else ATTIC_5)
                for ts in range(NOW - 7200, NOW, 60)
            ]
        }
    )


def answers(
    *,
    board: Board | None = None,
    stored: OpenSamples | None = None,
    sampling: bool = True,
    settings: SettingsAnswers | None = None,
    clock: Clock | None = None,
) -> Answers:
    """The answers of that site; without ``settings`` its changes are not stored, only the files' values told."""
    shown, time = board or Board(), clock or Clock()
    config = WifiViewConfig(interval_s=60, limits=SignalLimits(), access_points={HALL_5.bssid: "hall"})
    wifi = WifiView(config, open_samples=stored or samples(), names=None, clock=time) if sampling else None
    if settings is None:
        nothing_stored = SettingsFile(Path("no-such-directory") / "state.json", clock=time)
        desk = settings_desk(CONFIGURED, store=nothing_stored)
        settings = SettingsAnswers(desk=desk, may_change=True, notifiers=NOTIFIERS)
    return Answers(view=lambda: shown.view, wifi=wifi, settings=settings, clock=time, version="1.2.3")


#: The speaker as the set of measured speakers holds it.
SET_ENTRY = WifiSetEntry(
    device_id=SPEAKER,
    name="Speaker A",
    address=SpeakerAddress("192.0.2.21"),
    state=NetworkState.WIFI,
    interface=Interface("wlan0"),
)


def stored_sample(ts: int) -> Sample:
    """One sample of it for the real database."""
    return Sample(
        device_id=SPEAKER,
        ts=ts,
        name="Speaker A",
        ip="192.0.2.21",
        reachable=True,
        ssh_outcome=SshOutcome.OK,
        connected=True,
        bssid="00:00:5e:00:53:1c",
        ssid="Example-SSID",
        freq_mhz=5300,
        signal_dbm=-61,
        signal_avg_dbm=-60,
        tx_bitrate_mbit=65.0,
        rx_bitrate_mbit=72.2,
        tx_retries=3,
        tx_failed=1,
        tx_packets=1000,
        rx_packets=2000,
        inactive_ms=40,
        error=None,
        took_ms=120,
    )
