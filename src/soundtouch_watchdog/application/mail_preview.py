"""``mail-preview``: one message of every kind, made from sample data by the real composers.

An owner checks how the mails look without waiting for a real fault: each sample is composed
exactly as ``serve`` and ``test-alert`` compose theirs (:func:`~..domain.digest.compose_digest`,
:mod:`~..domain.self_report`, :mod:`~..domain.clock_report`, :mod:`~..domain.account_report`, the hourly floor's
:func:`~..domain.floor.with_held_note`), so its text and its document are the real thing; only the
speakers, faults and times are made up. The worst case is every one of them at once on a fully
broken site: eight speakers, two of them with long names, every fault kind that alerts, recoveries,
clock repairs (a dry run among them), preset repairs (one held, one spread and latched), the
watchdog's own notes, the first-pass summary, the note
of what the floor held back and a Wi-Fi report. The site-wide unreachable alert (``unreachable_scope = "site"``) has a
page of its own, since a site keeps it instead of one per speaker. The Wi-Fi report has three: a
usual week, the worst week eight speakers can have, and one riding on alerts. A preset repair that
held with nothing latched, the ordinary one, has a page of its own too. Every sample
carries a document, so every one becomes a page; one that does not is an error, never a page
quietly left out. Nothing is read from or written to the state, and nothing is sent here.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    WrittenSlot,
    judged_latch,
    latch_words,
    outcome_line,
)
from ..domain.account_report import owed_account_reports, with_account_reports
from ..domain.baseline import account_ending_width
from ..domain.clock_repair import ClockRepairRecord, ClockRepairResult
from ..domain.clock_report import owed_reports, with_clock_reports
from ..domain.digest import DigestContext, VersionChange, compose_digest
from ..domain.findings import SERVICE_SUBJECT, Finding, FindingKind, notifier_subject, station_subject
from ..domain.floor import MessageFloor, with_held_note
from ..domain.observe import Observed
from ..domain.policy import AlertPolicy, Folded, UnreachableScope, fold
from ..domain.readings import DeviceRef, Preset
from ..domain.repair_types import RepairResult, StationKey
from ..domain.self_report import (
    CorruptReport,
    SelfNotes,
    Start,
    compose_failing,
    compose_start,
    compose_test_alert,
    with_self_notes,
)
from ..domain.watch import AlertKey, Baseline, KeyState
from ..domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
from ..domain.wedge_report import WedgeReport, owed_wedge_reports, with_wedge_reports
from ..domain.wifi_report_message import ReportNotMade, with_wifi_report
from .wifi_preview import usual_report, worst_report

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import tzinfo

    from ..domain.account_report import AccountReport
    from ..domain.clock_report import ClockReport
    from ..domain.digest import Message
    from ..domain.mail_document import Document
    from ..domain.wifi_report import WifiReport

__all__ = ["PreviewContext", "Sample", "SampleWithoutDocumentError", "sample_messages", "worst_case"]

_ACCOUNT_A = "3a1f9c0e8b2d4f6a8c0e2b4d6f8a1c3e"
_ACCOUNT_B = "7d2e4f6a8c0e2b4d6f8a1c3e5a7b9c0d"
#: Eight speakers by device id: their names (two long, one with no space to break at) and accounts.
_SPEAKERS: tuple[tuple[str, str, str | None], ...] = (
    ("A0B000000001", "Kitchen", _ACCOUNT_A),
    ("A0B000000002", "Living room speaker by the big window on the second floor", _ACCOUNT_A),
    ("A0B000000003", "Bathroom", _ACCOUNT_A),
    ("A0B000000004", "Hall", _ACCOUNT_B),
    ("A0B000000005", "Office-" + "x" * 90, _ACCOUNT_B),
    ("A0B000000006", "Bedroom", _ACCOUNT_B),
    ("A0B000000007", "Old adapter", ""),
    ("A0B000000008", "Garage", None),
)
#: The hourly floor's interval the held-back sample names (the shipped default).
_FLOOR_INTERVAL_S = 3600
_STREAM = "https://radio.example/streams/a-very-long-path/that-has-no-break/" + "y" * 80 + ".mp3"
_PRESET = Preset(slot=1, name="Radio", source="LOCAL_INTERNET_RADIO", location="/x", stream=_STREAM)
#: What a check says of each kind, in the words the check uses.
_DETAILS: Mapping[FindingKind, str] = {
    FindingKind.SHORT: "button(s) 2, 5 missing on the speaker",
    FindingKind.ACCOUNT_SHORT: "button(s) 2, 5 missing in the service's copy",
    FindingKind.DISAGREES: "button(s) 2, 5 differ",
    FindingKind.UNREGISTERED: "/info reports no account; the service files it under 'default'",
    FindingKind.WEDGED: "answers, but /now_playing reports SETUP or EVENT_IN_WRONG_STATE",
    FindingKind.UNREACHABLE: "did not answer",
    FindingKind.WIFI_LINK: "27 of 58 Wi-Fi checks failed in the last hour (access point 5f@5300)",
    FindingKind.FELL_OFF: "account URL points at the Bose cloud (https://streaming.bose.com)",
    FindingKind.CLOCK_RESET: "speaker clock is -8.0 h from the watchdog's",
    FindingKind.STATION_DEAD: "dead (HTTP 404); held by Kitchen button 1",
    FindingKind.SERVICE_DOWN: "did not answer",
    FindingKind.DEVICE_ENTRY_UNREADABLE: "device list entry 'not-an-address' is not a valid IP address",
    FindingKind.NOTIFIER_FAILING: "3 deliveries in a row failed; last: connection refused",
    FindingKind.REGISTRY_FOREIGN: (
        "advertises LOCAL_INTERNET_RADIO at 'http://192.0.2.99:8000', "
        "not 'http://192.0.2.10:8000' or a speaker's margeURL"
    ),
    FindingKind.REGISTRY_ENTRY_MISSING: (
        "has no entry for TUNEIN: a speaker reads where to fetch radio and TuneIn from these"
    ),
    FindingKind.REGISTRY_UNREADABLE: "the BMX registry could not be read: HTTP 500",
    FindingKind.ABSOLUTE_LOCATION: "button(s) 2, 5 hold the absolute Orion form, not the relative /station form",
    FindingKind.NO_SPEAKERS: "the service is up and lists no speakers, and no last-known-good names one",
}
#: The subject a site-wide finding names, by kind.
_SITE_SUBJECTS = {
    FindingKind.STATION_DEAD: station_subject(_STREAM),
    FindingKind.SERVICE_DOWN: SERVICE_SUBJECT,
    FindingKind.DEVICE_ENTRY_UNREADABLE: "device-entry:not-an-address",
    FindingKind.NOTIFIER_FAILING: notifier_subject("ntfy"),
    FindingKind.REGISTRY_FOREIGN: SERVICE_SUBJECT,
    FindingKind.REGISTRY_ENTRY_MISSING: SERVICE_SUBJECT,
    FindingKind.REGISTRY_UNREADABLE: SERVICE_SUBJECT,
    FindingKind.NO_SPEAKERS: SERVICE_SUBJECT,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class PreviewContext:
    """Where the samples claim to come from.

    Attributes:
        site: The site's name, as every subject shows it.
        host: The host name the test message names.
        now: Epoch seconds the samples are composed at; every time in them is near it.
        tz: The zone times are shown in; ``None`` for the host's own.
        account_ending_chars: The fewest last characters of an account id a group label shows
            (``alerts.account_ending_chars``).
    """

    site: str
    host: str
    now: int
    tz: tzinfo | None
    account_ending_chars: int


class SampleWithoutDocumentError(RuntimeError):
    """A sample's composer gave no message, or a message with no document: it would have no page."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    """One message to preview.

    Attributes:
        name: Its file name stem, such as ``alerts`` or ``worst-case``.
        message: The message, as a notifier would be given it.
    """

    name: str
    message: Message

    @property
    def document(self) -> Document:
        """The message's document, which its page is rendered from.

        Raises:
            SampleWithoutDocumentError: The message carries none.

        Examples:
            >>> from soundtouch_watchdog.domain.digest import Message
            >>> try:
            ...     Sample(name="plain", message=Message(subject="s", body="b", urgent=False)).document
            ... except SampleWithoutDocumentError as exc:
            ...     print(exc)
            the plain sample carries no document
        """
        if self.message.document is None:
            raise SampleWithoutDocumentError(f"the {self.name} sample carries no document")
        return self.message.document


def sample_messages(context: PreviewContext) -> tuple[Sample, ...]:
    """One message of every kind the watchdog sends, the worst case last.

    Args:
        context: The site, host, time and zone the samples claim.

    Returns:
        The samples, in a fixed order with distinct names.

    Raises:
        SampleWithoutDocumentError: A composer gave no message for its sample.

    Examples:
        >>> context = PreviewContext(site="home", host="pi", now=1_789_998_000, tz=None, account_ending_chars=4)
        >>> [sample.name for sample in sample_messages(context)][-1]
        'worst-case'
    """
    site, now, tz = context.site, context.now, context.tz
    corrupt = CorruptReport(moved_to="/var/lib/soundtouch-watchdog/state.json.corrupt", found_at=now)
    alerts = compose_digest(_folded(now, kinds=(FindingKind.SHORT, FindingKind.UNREACHABLE)), _context(context))
    messages = {
        "alerts": alerts,
        "recoveries": compose_digest(_folded(now, kinds=(), recovered=True, site_recovered=True), _context(context)),
        "first-pass-summary": compose_digest(
            _folded(now, kinds=()), _context(context), first_pass=_first_pass(now, taken=5)
        ),
        "start": compose_start(
            Start(started_at=now, last_pass_at=now - 5400, state_read=True, corrupt=None), site=site, tz=tz
        ),
        "failing-passes": compose_failing(
            site=site, consecutive=3, error="OSError: [Errno 28] No space left on device"
        ),
        "passes-complete-again": with_self_notes(
            None, notes=SelfNotes(recovered=True, failed_in_a_row=3), site=site, tz=tz
        ),
        "corrupt-state": with_self_notes(None, notes=SelfNotes(corrupt=corrupt), site=site, tz=tz),
        "repairs": with_clock_reports(None, _repairs(now), site=site, tz=tz),
        "dry-run-repair": with_clock_reports(None, _dry_run_repairs(now), site=site, tz=tz),
        "preset-repair": with_account_reports(None, _preset_repairs(context, latched=False), site=site, tz=tz),
        "preset-repairs": with_account_reports(None, _preset_repairs(context, latched=True), site=site, tz=tz),
        "power-presses": with_wedge_reports(None, _power_presses(now), site=site, tz=tz),
        "site-unreachable": compose_digest(_site_unreachable(now), _context(context)),
        "held-back": with_held_note(None, _held_floor(now, site=site), site=site, interval_s=_FLOOR_INTERVAL_S, tz=tz),
        "test-alert": compose_test_alert(site=site, host=context.host, notifier="email", at=now, tz=tz),
        "wifi-report": with_wifi_report(None, _usual_wifi(context)),
        "wifi-report-worst-case": with_wifi_report(None, _worst_wifi(context)),
        "wifi-report-with-alerts": with_wifi_report(alerts, _usual_wifi(context)),
        "wifi-report-not-made": with_wifi_report(None, _no_wifi(context)),
        "worst-case": worst_case(context),
    }
    return tuple(_sample(name, message) for name, message in messages.items())


def _usual_wifi(context: PreviewContext) -> WifiReport:
    speakers = [(device_id, name) for device_id, name, _ in _SPEAKERS[:4]]
    return usual_report(speakers, site=context.site, now=context.now, tz=context.tz)


def _no_wifi(context: PreviewContext) -> ReportNotMade:
    return ReportNotMade(site=context.site, day=_usual_wifi(context).day, reason="database is locked")


def _worst_wifi(context: PreviewContext) -> WifiReport:
    speakers = [(device_id, name) for device_id, name, _ in _SPEAKERS]
    return worst_report(speakers, site=context.site, now=context.now, tz=context.tz)


def _sample(name: str, message: Message | None) -> Sample:
    # Every sample is composed to say something; a None here would silently drop its page.
    if message is None:
        raise SampleWithoutDocumentError(f"the {name} sample composed no message")
    return Sample(name=name, message=message)


def worst_case(context: PreviewContext) -> Message:
    """Everything one message can hold at once, on a fully broken site.

    Args:
        context: The site, host, time and zone the sample claims.

    Returns:
        The message: the hourly floor's note of two held-back messages, every alerting fault kind
        across eight speakers and the site, recoveries, the version-change remark, the accept hint,
        the first-pass summary, the watchdog's notes, three clock repair reports (held, refused,
        a dry run), two preset repair reports (held, spread), two POWER press reports (held,
        woke into the zone) and a Wi-Fi report of eight troubled speakers.
    """
    now, tz = context.now, context.tz
    alerting = tuple(kind for kind in FindingKind if kind.alerts)
    folded = _folded(now, kinds=alerting, recovered=True, every_speaker=True)
    digest = compose_digest(folded, _context(context, changed=True), first_pass=_first_pass(now, taken=6))
    corrupt = CorruptReport(moved_to="/var/lib/soundtouch-watchdog/state.json.corrupt", found_at=now)
    noted = with_self_notes(
        digest, notes=SelfNotes(corrupt=corrupt, recovered=True, failed_in_a_row=4), site=context.site, tz=tz
    )
    repaired = with_clock_reports(noted, (*_repairs(now), *_dry_run_repairs(now)), site=context.site, tz=tz)
    repaired = with_account_reports(repaired, _preset_repairs(context, latched=True), site=context.site, tz=tz)
    repaired = with_wedge_reports(repaired, _power_presses(now), site=context.site, tz=tz)
    repaired = with_wifi_report(repaired, _worst_wifi(context))
    message = with_held_note(
        repaired, _held_floor(now, site=context.site), site=context.site, interval_s=_FLOOR_INTERVAL_S, tz=tz
    )
    if message is None:
        # with_held_note answers None only for no message and nothing held; here there is both.
        raise AssertionError("the worst case composed no message")
    return message


def _context(context: PreviewContext, *, changed: bool = False) -> DigestContext:
    change = VersionChange(old="1.4.2", new="1.5.0", at=context.now - 86_400) if changed else None
    accounts = {device_id: account for device_id, _, account in _SPEAKERS}
    return DigestContext(
        site=context.site,
        accounts=accounts,
        account_ending_chars=context.account_ending_chars,
        tz=context.tz,
        version_change=change,
        ending_width=_ending_width(context),
    )


def _folded(
    now: int,
    *,
    kinds: tuple[FindingKind, ...],
    recovered: bool = False,
    site_recovered: bool = False,
    every_speaker: bool = False,
) -> Folded:
    findings = _findings(kinds, every_speaker=every_speaker)
    keys = {
        AlertKey.of(f): replace(KeyState.first(f, now=now - 3600 * (i % 4)), streak=1 + i % 4, last_seen_at=now)
        for i, f in enumerate(findings)
    }
    back = _recovered(speaker=recovered, site=site_recovered)
    for finding in back:
        cleared = replace(KeyState.first(finding, now=now - 7200), streak=0, alerted=True, cleared_at=now)
        keys[AlertKey.of(finding)] = cleared
    return Folded(
        keys=keys,
        alerts=tuple(sorted(AlertKey.of(f) for f in findings)),
        recoveries=tuple(sorted(AlertKey.of(f) for f in back)),
        pending=(),
        recheck_at=None,
    )


def _recovered(*, speaker: bool, site: bool) -> list[Finding]:
    # A speaker that answers again, and the service back up: a recovery of each card's kind.
    back = [Finding(FindingKind.UNREACHABLE, _SPEAKERS[5][0], _SPEAKERS[5][1], "did not answer")] if speaker else []
    if site:
        kind = FindingKind.SERVICE_DOWN
        back.append(Finding(kind, _SITE_SUBJECTS[kind], _site_name(kind), _DETAILS[kind]))
    return back


def _findings(kinds: tuple[FindingKind, ...], *, every_speaker: bool) -> list[Finding]:
    # Site kinds once each; speaker kinds one per speaker in turn, round the eight when asked.
    site = [Finding(k, _SITE_SUBJECTS[k], _site_name(k), _DETAILS[k]) for k in kinds if not k.names_a_speaker]
    speaker_kinds = [kind for kind in kinds if kind.names_a_speaker]
    count = max(len(speaker_kinds), len(_SPEAKERS)) if every_speaker and speaker_kinds else len(speaker_kinds)
    return [*site, *(_speaker_finding(speaker_kinds[i % len(speaker_kinds)], i) for i in range(count))]


def _speaker_finding(kind: FindingKind, index: int) -> Finding:
    device_id, name, _ = _SPEAKERS[index % len(_SPEAKERS)]
    accept = kind in (FindingKind.SHORT, FindingKind.DISAGREES)
    return Finding(kind, device_id, name, _DETAILS[kind], accept_may_fix=accept)


def _site_name(kind: FindingKind) -> str:
    if kind is FindingKind.STATION_DEAD:
        # A station no button names is called by its stream: the one long unbroken token a real message carries.
        return _STREAM
    if kind is FindingKind.NOTIFIER_FAILING:
        return "ntfy notifier"
    return "AfterTouch service"


def _first_pass(now: int, *, taken: int) -> dict[str, Baseline]:
    return {
        device_id: Baseline(DeviceRef(f"192.0.2.{i + 1}", device_id, name), account or "", (_PRESET,) * (i + 1), now)
        for i, (device_id, name, account) in enumerate(_SPEAKERS[:taken])
    }


def _repairs(now: int) -> tuple[ClockReport, ...]:
    held = ClockRepairRecord(
        at=now,
        result=ClockRepairResult.HELD,
        clock_before=1_420_070_405,
        source="pool.ntp.org",
        clock_after=now + 25,
        detail="192.0.2.1 rc 1: ntpd: no reply; pool.ntp.org rc 0",
        reported=False,
    )
    refused = replace(
        held,
        result=ClockRepairResult.NOT_CONNECTED,
        source=None,
        clock_after=None,
        detail="192.0.2.7 rc 255: ssh: host key changed",
        fix="ssh-keygen -R 192.0.2.7",
    )
    names = {device_id: name for device_id, name, _ in _SPEAKERS}
    return owed_reports({_SPEAKERS[0][0]: held, _SPEAKERS[6][0]: refused}, names=names, window_s=21_600)


def _dry_run_repairs(now: int) -> tuple[ClockReport, ...]:
    # The repair's default: it reports what it would run and changes nothing.
    dry = ClockRepairRecord(
        at=now,
        result=ClockRepairResult.DRY_RUN,
        clock_before=1_420_070_405,
        source=None,
        clock_after=None,
        detail="would run ntpd -q -n over ssh",
        reported=False,
    )
    device_id, name, _ = _SPEAKERS[2]
    return owed_reports({device_id: dry}, names={device_id: name}, window_s=21_600)


def _power_presses(now: int) -> tuple[WedgeReport, ...]:
    # One press held; one woke its speaker into the house zone, which makes the section urgent.
    (kitchen, _, account), (_, _, _), (bathroom, bath_name, _), (hall, hall_name, other) = _SPEAKERS[:4]
    taken = "POWER pressed (press and release taken); 5 s later the speaker"
    standby = f"{taken} reads standby"
    zone = f"{taken} plays another speaker's stream: the house zone"
    pressed = {
        bathroom: WedgeRecord(
            at=now - 900,
            name=bath_name,
            account=account or None,
            result=WedgeResult.HELD,
            after=AfterPress.STANDBY,
            detail=standby,
        ),
        hall: WedgeRecord(
            at=now - 300,
            name=hall_name,
            account=other or None,
            result=WedgeResult.WOKE,
            after=AfterPress.ZONE,
            playing_device=kitchen,
            detail=zone,
        ),
    }
    repairs = replace(AccountRepairs.empty(), wedges=pressed)
    # The samples show every repair kind at once, so the latch words name them all.
    every = latch_words({FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET})
    return owed_wedge_reports(repairs, names={device_id: name for device_id, name, _ in _SPEAKERS}, words=every)


def _preset_repairs(context: PreviewContext, *, latched: bool) -> tuple[AccountReport, ...]:
    # Account A's repair held; with latched, account B's spread to a speaker and latched preset repair off.
    now = context.now
    slot = WrittenSlot(slot=1, station=StationKey.of_preset(_PRESET))
    lost = replace(_PRESET, slot=2, name="Jazz")
    names = {device_id: name for device_id, name, _ in _SPEAKERS}
    unjudged = AccountRepairRecord(
        at=now - 600,
        result=RepairResult.HELD,
        target=_SPEAKERS[0][0],
        writes=(slot,),
        before={device_id: (_PRESET,) for device_id, _, account in _SPEAKERS if account == _ACCOUNT_A},
        after={device_id: (_PRESET,) for device_id, _, account in _SPEAKERS if account == _ACCOUNT_A},
        pending_verify=(),
        detail="",
    )
    # A repair that held is told in one sentence, its verdict's detail and its outcome line alike.
    held = replace(unjudged, detail=outcome_line(unjudged, names))
    b_speakers = [device_id for device_id, _, account in _SPEAKERS if account == _ACCOUNT_B]
    spread = replace(
        held,
        result=RepairResult.SPREAD,
        target=b_speakers[0],
        before=dict.fromkeys(b_speakers, (_PRESET, lost)),
        after={**dict.fromkeys(b_speakers, (_PRESET, lost)), b_speakers[1]: (_PRESET,)},
        detail=f"{b_speakers[1]} no longer holds what it held before the write",
    )
    width = _ending_width(context)
    if not latched:
        repairs = AccountRepairs(records={_ACCOUNT_A: held}, views={}, latch=None)
        return owed_account_reports(repairs, names=names, window_s=21_600, ending_chars=width)
    # The latch the judging pass sets for the spread, worded and shortened by the pass's own code.
    latch = judged_latch(_ACCOUNT_B, spread, names, now=now, ending_width=width)
    repairs = AccountRepairs(records={_ACCOUNT_A: held, _ACCOUNT_B: spread}, views={}, latch=latch)
    return owed_account_reports(repairs, names=names, window_s=21_600, ending_chars=width)


def _ending_width(context: PreviewContext) -> int:
    # One width for every part of a sample, as a pass sizes it: over every account it names.
    return account_ending_width((account for _, _, account in _SPEAKERS), shortest=context.account_ending_chars)


def _site_unreachable(now: int) -> Folded:
    # unreachable_scope = "site": the real fold turns every speaker away into one site-wide fault.
    policy = AlertPolicy(
        thresholds=dict.fromkeys(FindingKind, 1),
        cooldown_s=0,
        confirm_hold_s=0,
        unreachable_scope=UnreachableScope.SITE,
    )
    away = [
        Finding(FindingKind.UNREACHABLE, device_id, name, "did not answer") for device_id, name, _ in _SPEAKERS[3:6]
    ]
    seen = Observed(
        speakers={device_id: frozenset(FindingKind) for device_id, _, _ in _SPEAKERS},
        device_list=True,
        registry=True,
        registry_read=True,
        stations=frozenset(),
        pinned=None,
        all_speakers_read=True,
    )
    return fold({}, away, seen, now=now, policy=policy)


def _held_floor(now: int, *, site: str) -> MessageFloor:
    # A restart loop the floor held back: a start message, then a failing-passes report.
    floor = MessageFloor(last_sent_at=now - 3000).holding(f"[{site}] soundtouch-watchdog: started", at=now - 2400)
    return floor.holding(f"[{site}] soundtouch-watchdog: 3 passes failed in a row", at=now - 1200)
