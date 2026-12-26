"""Answers a request of the status socket from what the watchdog holds.

Nothing here reaches a speaker, the state file or a lock of the loop: the status is the snapshot the
loop last put on its board, and the Wi-Fi data is read through a connection of its own. The settings
that may be changed are kept in a file of their own, which the loop reads at its next pass.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ...application.live_status import shown_name
from ...application.wifi_view import HistoryBusyError, UnknownSpeakerError
from ...domain.errors import StoreFault, WifiStoreError
from ...domain.text import describe_exception, without_url_secrets
from ..wifi_words import WIFI_STATE_WORDS
from . import protocol as wire
from .protocol import Command, ErrorCode, RefusedError, word

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ...application.live_status import LiveFinding, LiveService, LiveSpeaker, LiveStatus, LiveView
    from ...application.ports import Clock
    from ...application.state import FailingPasses
    from ...application.wifi_view import LinkNow, WifiView
    from ...domain.wifi_history import HistoryBucket
    from ...domain.wifi_report import Link, SignalLimits
    from .settings_answers import SettingsAnswers

__all__ = ["Answers"]

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class Answers:
    """Turns one request line into one answer line, from any thread.

    Attributes:
        view: What the loop last put on its board.
        wifi: The Wi-Fi samples; ``None`` while sampling is off, when nothing may open them.
        settings: Tells and changes the settings.
        clock: The time.
        version: This program's version.
    """

    view: Callable[[], LiveView]
    wifi: WifiView | None
    settings: SettingsAnswers
    clock: Clock
    version: str
    _broken: dict[Command, str] = field(default_factory=dict[Command, str], init=False, repr=False)

    def answer(self, line: bytes) -> bytes:
        """The answer to one line; an error is one too, and nothing raises."""
        try:
            return self._answered(wire.parsed_request(line))
        except RefusedError as refused:
            return wire.encoded_refusal(refused, now=self.clock.now())

    def _answered(self, request: wire.Request) -> bytes:
        command = request.command
        try:
            answer = wire.encoded_answer(command, self._data(request), now=self.clock.now())
        except RefusedError:
            raise
        except Exception as error:
            # A caller must get an answer whatever broke.
            reason = without_url_secrets(describe_exception(error))
        else:
            self._broken.pop(command, None)
            return answer
        # A page asks every few seconds: the log says it once, until it changes or is over.
        if self._broken.get(command) != reason:
            self._broken[command] = reason
            _log.warning("Status socket: cannot answer %s: %s", command.value, reason)
        raise RefusedError(ErrorCode.INTERNAL_ERROR, "the watchdog could not answer; its log says why")

    def _data(self, request: wire.Request) -> wire.Data:
        match request:
            case wire.StatusRequest():
                return self._status()
            case wire.WifiNowRequest():
                return self._wifi_now()
            case wire.WifiHistoryRequest():
                return self._history(request)
            case wire.SettingsRequest():
                return self.settings.all()
            case wire.SetSettingRequest() | wire.ResetSettingRequest():
                return self.settings.change(request)

    def _status(self) -> wire.StatusWire:
        view = self.view()
        failing = _failing(view.failing)
        if view.status is None:
            raise RefusedError(ErrorCode.NOT_READY, "no pass has completed since the start", failing=failing)
        return _status(view.status, failing=failing, version=self.version)

    def _wifi_now(self) -> wire.WifiNowWire:
        if self.wifi is None:
            return wire.WifiNowWire(sampling=False, interval_s=None, limits_dbm=None, speakers=())
        try:
            now = self.wifi.now()
        except WifiStoreError as error:
            raise _busy_or(error) from error
        config = self.wifi.config
        return wire.WifiNowWire(
            sampling=True,
            interval_s=config.interval_s,
            limits_dbm=_limits(config.limits),
            speakers=tuple(_link(each, now.access_points) for each in now.speakers),
        )

    def _history(self, request: wire.WifiHistoryRequest) -> wire.HistoryWire:
        if self.wifi is None:
            raise RefusedError(ErrorCode.SAMPLING_OFF, "Wi-Fi sampling is off")
        try:
            told = self.wifi.history(request.device_id, request.range)
        except UnknownSpeakerError:
            raise RefusedError(ErrorCode.BAD_VALUE, "no samples of this speaker", field="device_id") from None
        except HistoryBusyError as error:
            raise RefusedError(ErrorCode.BUSY, "another history is being read") from error
        except WifiStoreError as error:
            raise _busy_or(error) from error
        history, limits, names = told.history, self.wifi.config.limits, told.access_points
        return wire.HistoryWire(
            device_id=told.device_id,
            range=request.range.value,
            start_at=history.window.start,
            end_at=history.window.end,
            bucket_s=history.window.width_s,
            first_sample_at=history.first_sample,
            last_sample_at=history.last_sample,
            oldest_kept_at=told.oldest_kept,
            limits_dbm=_limits(limits),
            buckets=tuple(_bucket(each, limits) for each in history.buckets),
            stretches=tuple(
                wire.StretchWire(state=WIFI_STATE_WORDS[each.state], start_at=each.start, end_at=each.end)
                for each in history.stretches
            ),
            stretch_count=history.stretch_count,
            changes=tuple(
                wire.ChangeWire(
                    changed_at=each.ts, before=_access_point(each.before, names), after=_access_point(each.after, names)
                )
                for each in history.changes
            ),
            change_count=history.change_count,
            first_access_point=_access_point_or_none(history.first_link, names),
            access_point=_access_point_or_none(history.link, names),
        )


def _busy_or(error: WifiStoreError) -> Exception:
    return RefusedError(ErrorCode.BUSY, "the sample database is locked") if error.fault is StoreFault.BUSY else error


def _failing(failing: FailingPasses) -> wire.FailingWire | None:
    return wire.FailingWire(count=failing.consecutive, since_at=failing.since) if failing.consecutive else None


def _status(status: LiveStatus, *, failing: wire.FailingWire | None, version: str) -> wire.StatusWire:
    stopped = status.repairs_stopped
    return wire.StatusWire(
        watchdog_version=version,
        site=status.site,
        last_pass=wire.PassWire(
            kind=word(status.pass_kind),
            started_at=status.pass_at,
            completed_at=status.pass_at + round(status.pass_duration_s),
        ),
        site_pass_s=status.site_pass_s,
        failing=failing,
        findings=tuple(_finding(each) for each in status.findings),
        finding_count=status.finding_count,
        speakers=tuple(_speaker(each) for each in status.speakers),
        service=_service(status.service),
        messages=wire.MessagesWire(
            silent=status.messages.silent,
            not_sent=tuple(word(kind) for kind in status.messages.not_sent),
            alerts_off=status.messages.alerts_off,
            failing_passes_off=status.messages.failing_passes_off,
            damaged_data_off=status.messages.damaged_data_off,
            failing=tuple(wire.NotifierWire(name=name, failures=count) for name, count in status.messages.failing),
        ),
        repairs_stopped=None if stopped is None else wire.StoppedWire(reason=word(stopped[0]), since_at=stopped[1]),
        repairs_paused=tuple(word(kind) for kind in status.repairs_paused),
        state_replaced_at=status.state_replaced_at,
        samples_replaced_at=status.samples_replaced_at,
        settings_replaced_at=status.settings_replaced_at,
    )


def _finding(finding: LiveFinding) -> wire.FindingWire:
    return wire.FindingWire(
        kind=word(finding.kind),
        subject=finding.subject,
        name=finding.name or None,
        detail=finding.detail or None,
        since_at=finding.since,
        standing=word(finding.standing),
        fix=finding.fix,
    )


def _speaker(speaker: LiveSpeaker) -> wire.SpeakerWire:
    return wire.SpeakerWire(
        device_id=speaker.device_id,
        name=speaker.name or None,
        ip=speaker.ip,
        known_by=word(speaker.known_by),
        reachable=speaker.reachable,
        error=speaker.error or None,
        read_at=speaker.read_at,
        radio_ready=speaker.radio_ready,
        wedged=speaker.wedged,
        source=speaker.source or None,
        presets=None
        if speaker.presets is None
        else tuple(
            wire.PresetWire(slot=each.slot, name=each.name or None, source=each.source or None)
            for each in speaker.presets
        ),
        presets_read=speaker.presets_read,
        clock_offset_s=speaker.clock_offset_s,
        last_good_at=speaker.last_good_at,
        repairs=tuple(
            wire.RepairWire(kind=word(each.kind), started_at=each.at, result=word(each.result))
            for each in speaker.repairs
        ),
    )


def _service(service: LiveService) -> wire.ServiceWire:
    changed = service.changed
    return wire.ServiceWire(
        status=word(service.status),
        version=service.version,
        error=service.error or None,
        changed=None
        if changed is None
        else wire.VersionChangeWire(old=changed.old, new=changed.new, changed_at=changed.at),
        unreadable_entries=service.unreadable_entries,
    )


def _limits(limits: SignalLimits) -> wire.LimitsWire:
    return wire.LimitsWire(good=limits.good, fair=limits.fair, weak=limits.weak)


def _link(link: LinkNow, names: Mapping[str, str]) -> wire.LinkWire:
    return wire.LinkWire(
        # An id a history can be asked by is 12 hex digits, which this leaves as they are.
        device_id=shown_name(link.device_id),
        name=shown_name(link.name) or None,
        sampled_at=link.sampled_at,
        state=WIFI_STATE_WORDS[link.state],
        signal_dbm=link.signal_dbm,
        level=None if link.level is None else word(link.level),
        access_point=_access_point_or_none(link.link, names),
    )


def _bucket(bucket: HistoryBucket, limits: SignalLimits) -> wire.BucketWire:
    return wire.BucketWire(
        start_at=bucket.start,
        samples=bucket.samples,
        weakest_dbm=bucket.weakest_dbm,
        median_dbm=bucket.median_dbm,
        strongest_dbm=bucket.strongest_dbm,
        level=None if bucket.median_dbm is None else word(limits.level(bucket.median_dbm)),
        seconds={WIFI_STATE_WORDS[state]: seconds for state, seconds in bucket.seconds.items()},
    )


def _access_point(link: Link, names: Mapping[str, str]) -> wire.AccessPointWire:
    return wire.AccessPointWire(
        bssid=link.bssid,
        name=names.get(link.bssid),
        frequency_mhz=link.freq_mhz,
        channel=link.channel,
        band=link.band,
    )


def _access_point_or_none(link: Link | None, names: Mapping[str, str]) -> wire.AccessPointWire | None:
    return None if link is None else _access_point(link, names)
