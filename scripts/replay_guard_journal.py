"""Replay an existing preset guard's journal through the watchdog's own alert policy.

A site that already runs a preset guard has a journal of what that guard saw: one systemd run per
check, one line per speaker. The watchdog's thresholds were measured against such a journal by the
guard's own replay, with one fleet-wide streak per fault. This replays the same journal through
the watchdog's policy instead (:func:`soundtouch_watchdog.domain.policy.fold`, one streak per
speaker and fault), to show what the watchdog would have sent there:

* every guard run that logged a speaker is one reading of the site; each speaker line is that
  speaker's reading;
* a poller waking every ``--every`` minutes makes one pass per wake, at the wake's own time, with
  the latest reading before it; a wake that finds no newer reading makes no pass and is counted;
* a held alert is rechecked when its hold ends, with the latest reading since the pass, unless
  the next pass comes first;
* the wake phases ``--phase-step`` apart are tried, keeping the one where ``unreachable`` alerts
  most, since that is the threshold being swept;
* every message counts as delivered.

The journal stays on the machine it came from: it names the speakers. Save it with either
``journalctl`` output format, detected from the input itself (the first non-blank line starting
with ``{`` means json)::

    journalctl -u <guard unit> -o short-iso > guard.journal
    journalctl -u <guard unit> -o json > guard.journal
    .venv/bin/python scripts/replay_guard_journal.py --file guard.journal --unreachable 8,12,16,18

The replay counts in whole seconds, so both formats yield the same readings: ``-o json``'s
microsecond ``__REALTIME_TIMESTAMP`` is floored to its second. What json adds is structure: each
line names its unit in a field (``UNIT``/``_SYSTEMD_UNIT``, or ``USER_UNIT``/``_SYSTEMD_USER_UNIT``
for a guard run by a user manager) instead of the identifier short-iso's text has to be parsed for.

Exit codes: 0 replayed, 2 the journal cannot be read, holds no guard run, or the arguments are
wrong. With ``--json`` a failure still prints one ``{"ok": false, "error": ...}`` line.
"""

from __future__ import annotations

import bisect
import itertools
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import click.exceptions as click_exceptions
import rich_click as click

from soundtouch_watchdog.adapters.cli.constants import CLICK_CONTEXT_SETTINGS
from soundtouch_watchdog.adapters.cli.typed_click import option
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, alert_policy
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, confirm, fold, mark_delivered

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from soundtouch_watchdog.domain.watch import AlertKey, KeyState

__all__ = [
    "DEFAULT_POLICY",
    "GuardRun",
    "Journal",
    "Pass",
    "PhaseResult",
    "Replay",
    "Resampled",
    "Sent",
    "SpeakerLine",
    "Sweep",
    "main",
    "parse_journal",
    "parse_runs",
    "replay",
    "resample",
    "run_reading",
    "sweep",
]

_K = FindingKind

#: The policy the watchdog ships: plan decision 12's thresholds, cooldown and hold, read from the
#: same settings defaults ``serve`` runs on, so the replay can never test a policy nobody ships.
_SHIPPED = WatchdogSettings()
DEFAULT_POLICY = alert_policy(_SHIPPED)

#: The kind the ``--unreachable`` sweep is about, so the kind the worst phase is chosen by.
SWEPT_KIND = _K.UNREACHABLE

#: What each guard status is in the watchdog's terms: the fault it reports, and the kinds a
#: reading with that status could speak for. The guard judged only these four kinds.
_JUDGED = frozenset({_K.UNREACHABLE, _K.SHORT, _K.WEDGED, _K.ACCOUNT_SHORT})
_ONLY_REACHABILITY = frozenset({_K.UNREACHABLE})
_STATUSES: dict[str, tuple[FindingKind | None, frozenset[FindingKind]]] = {
    "ok": (None, _JUDGED),
    "short": (_K.SHORT, _JUDGED),
    "account-short": (_K.ACCOUNT_SHORT, _JUDGED),
    # A wedged box answers, but its presets are not trusted.
    "wedged": (_K.WEDGED, frozenset({_K.UNREACHABLE, _K.WEDGED})),
    "unreachable": (_K.UNREACHABLE, _ONLY_REACHABILITY),
    # Answers but cannot play: the watchdog counts it on the unreachable streak (C1 decision 8).
    "radio-not-mounted": (_K.UNREACHABLE, _ONLY_REACHABILITY),
    # Only an error reaching the speaker itself; one reaching the service is resolved apart.
    "error": (_K.UNREACHABLE, _ONLY_REACHABILITY),
}

# journalctl -o short-iso: "<stamp> <host> <identifier>[<pid>]: <message>".
_JOURNAL_LINE = re.compile(
    r"^(?P<stamp>\d{4}-\d\d-\d\dT\S+)\s+\S+\s+(?P<ident>[^\s\[:]+)(?:\[\d+\])?:\s?(?P<message>.*)$"
)
# The guard pads the name column, and a name may hold spaces and lowercase words, so the status is
# the first word after which only key=value fields (or nothing) follow.
_SPEAKER_LINE = re.compile(r"^(?P<name>.*?\S)\s+(?P<status>[a-z][a-z-]*)(?:\s+(?P<rest>\S+=.*))?$")
# An error line names the request that failed: "[GET http://<host>[:<port>]/<path>: <reason>]",
# the host possibly a bracketed IPv6 literal.
_FAILED_REQUEST = re.compile(r"\[[A-Z]+ (?P<endpoint>https?://(?:\[[^\]\s]+\]|[^/\s:\[\]]+)(?::\d+)?)(?P<path>/\S*?):")
# The AfterTouch service's own API; no speaker serves this path. Under it, a path naming one
# device asks the service about that speaker alone.
_SERVICE_PATH = "/api/"
_ONE_DEVICE_PATH = re.compile(r"^/api/control/devices/[^/]+/")
# systemd's lines about the unit's own run.
_STARTING = re.compile(r"^Starting (?P<unit>\S+)")
_FINISHED = re.compile(r"^Finished (?P<unit>\S+)")
_DEACTIVATED = re.compile(r"^(?P<unit>\S+): Deactivated successfully")
# short-iso-precise adds fractional seconds; the replay counts whole seconds.
_FRACTION = re.compile(r"\.\d+")


@dataclass(frozen=True, slots=True)
class SpeakerLine:
    """One speaker's line in one guard run."""

    speaker: str
    status: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class GuardRun:
    """One run of the guard: when it started, each speaker line, and the lines it could not read.

    Attributes:
        at: Epoch seconds of the run's start.
        speakers: The speaker lines, in journal order.
        unread: Every other line the run logged, verbatim; counted, never guessed at.
        unit: The systemd unit the run belongs to.
    """

    at: int
    speakers: tuple[SpeakerLine, ...]
    unread: tuple[str, ...] = ()
    unit: str = ""


@dataclass(frozen=True, slots=True)
class Journal:
    """A guard journal split into runs, with what the split could not do cleanly.

    Attributes:
        runs: The runs, in time order.
        bad_stamps: Lines whose timestamp could not be read; dropped, and a ``Starting`` among
            them opens no run, so its lines belong to none.
        overlapping_starts: Runs that started while another unit's run was still open. Their
            lines cannot be told apart, so each such start closes the open run early.
        reordered_runs: Places where a run started before the run logged just ahead of it (a
            clock stepped back); the runs were sorted into place.
        orphan_lines: Guard lines logged while no run was open, dropped. A guard whose output is
            flushed only at exit can log after systemd has recorded the run's end.
    """

    runs: tuple[GuardRun, ...]
    bad_stamps: int = 0
    overlapping_starts: int = 0
    reordered_runs: int = 0
    orphan_lines: int = 0


@dataclass(frozen=True, slots=True)
class Pass:
    """One wake of the poller: when it woke, and the guard run it read."""

    at: int
    run: GuardRun


@dataclass(frozen=True, slots=True)
class Resampled:
    """The passes of one wake phase.

    Attributes:
        passes: One per wake that found a newer run, in time order.
        wakes: Wakes from the first run on.
        empty_wakes: Wakes that found no newer run and made no pass. A streak across them counts
            runs rather than passes, so a threshold in passes reads late there.
    """

    passes: tuple[Pass, ...]
    wakes: int
    empty_wakes: int


@dataclass(frozen=True, slots=True)
class Sent:
    """A message the policy made due and the replay counted as delivered."""

    at: int
    key: AlertKey
    streak: int


@dataclass(frozen=True, slots=True)
class Replay:
    """What the policy would have sent over one sequence of passes.

    Attributes:
        passes: Regular passes replayed.
        counts: For each kind, on how many passes a subject had it (one per subject and pass).
        alerts: Alerts sent, in time order.
        recoveries: Recoveries sent, in time order.
    """

    passes: int
    counts: Mapping[FindingKind, int]
    alerts: tuple[Sent, ...]
    recoveries: tuple[Sent, ...]


@dataclass(frozen=True, slots=True)
class PhaseResult:
    """The replay of one wake phase.

    Attributes:
        phase_s: Seconds after the interval boundary the poller wakes.
        replay: What it would have sent.
        empty_wakes: Wakes that found no newer run.
        alerts_by_kind: Alerts sent per kind.
    """

    phase_s: int
    replay: Replay
    empty_wakes: int
    alerts_by_kind: Mapping[FindingKind, int]


@dataclass(frozen=True, slots=True)
class Sweep:
    """One replay per wake phase, and the phase where the swept kind alerts most.

    Attributes:
        phases: Every phase tried, in phase order.
        worst: The phase with the most :data:`SWEPT_KIND` alerts, then the most alerts of any
            kind, then the earliest.
    """

    phases: tuple[PhaseResult, ...]
    worst: PhaseResult


@dataclass(frozen=True, slots=True)
class _Entry:
    """One journal line, normalised from either ``-o short-iso`` or ``-o json``.

    Attributes:
        at: Epoch seconds, or None when the timestamp could not be read.
        is_systemd: True for one of systemd's own lines about the unit's run (short-iso: its
            identifier is ``systemd``; json: it carries a ``UNIT`` or ``USER_UNIT`` field), routed to
            :meth:`_Splitter.systemd`. False routes it as ordinary run content instead.
        message: The line's message text, identical prose in either format.
    """

    at: int | None
    is_systemd: bool
    message: str


def _is_json_journal(lines: Sequence[str]) -> bool:
    """Is `lines` a ``journalctl -o json`` journal (one JSON object per line)?

    Decided by the first non-blank line: json always starts an object with ``{``, and a
    short-iso line never does (it starts with the entry's timestamp).
    """
    for line in lines:
        stripped = line.strip()
        if stripped:
            return stripped.startswith("{")
    return False


def _short_iso_entries(lines: Iterable[str]) -> Iterator[_Entry]:
    for raw in lines:
        match = _JOURNAL_LINE.match(raw.rstrip("\n"))
        if match is not None:
            yield _Entry(_epoch(match.group("stamp")), match.group("ident") == "systemd", match.group("message"))


def _json_entries(lines: Iterable[str]) -> Iterator[_Entry]:
    """One entry per ``journalctl -o json`` line: ``__REALTIME_TIMESTAMP`` (microseconds, floored
    to the second), ``MESSAGE``, and the unit fields that tell systemd's own unit-lifecycle lines
    from the guard's output. A system manager's lines name the unit they are about in ``UNIT``, a
    user manager's in ``USER_UNIT``; the guard's own output carries only the unit it ran in,
    ``_SYSTEMD_UNIT`` or ``_SYSTEMD_USER_UNIT`` (under a user manager every line also carries the
    manager's own ``_SYSTEMD_UNIT``, so the lifecycle fields are checked first). A line that is not
    one well-formed JSON object, or names none of these fields, is not journald's usual output and
    is skipped, the same way an unmatched short-iso line is.
    """
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            payload: object = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        fields = cast("dict[str, object]", payload)
        message = fields.get("MESSAGE", "")
        is_systemd = _names_a_unit(fields, _LIFECYCLE_UNIT_FIELDS)
        if not isinstance(message, str) or not (is_systemd or _names_a_unit(fields, _RAN_IN_UNIT_FIELDS)):
            continue
        at = _epoch_from_realtime_timestamp(fields.get("__REALTIME_TIMESTAMP"))
        yield _Entry(at, is_systemd, message)


# The fields a manager's own line uses for the unit it is about, and those every line carries for
# the unit it ran in; each pair is (system manager, user manager).
_LIFECYCLE_UNIT_FIELDS = ("UNIT", "USER_UNIT")
_RAN_IN_UNIT_FIELDS = ("_SYSTEMD_UNIT", "_SYSTEMD_USER_UNIT")


def _names_a_unit(fields: Mapping[str, object], names: Sequence[str]) -> bool:
    return any(isinstance(fields.get(name), str) and bool(fields.get(name)) for name in names)


def _epoch_from_realtime_timestamp(value: object) -> int | None:
    """``__REALTIME_TIMESTAMP`` is microseconds since the epoch, as a decimal string (or, from
    some tools, a bare int). Floored to the whole second the rest of the replay counts in."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    try:
        microseconds = int(value)
    except ValueError:
        return None
    return microseconds // 1_000_000


class _OpenRun:
    def __init__(self, at: int, unit: str) -> None:
        self.at = at
        self.unit = unit
        self.speakers: list[SpeakerLine] = []
        self.unread: list[str] = []

    def closed(self) -> GuardRun:
        return GuardRun(self.at, tuple(self.speakers), tuple(self.unread), self.unit)


class _Splitter:
    """Splits journal lines into runs, counting what it cannot place."""

    def __init__(self) -> None:
        self.runs: list[GuardRun] = []
        self.current: _OpenRun | None = None
        self.bad_stamps = 0
        self.overlapping_starts = 0
        self.orphan_lines = 0

    def close(self) -> None:
        if self.current is not None:
            self.runs.append(self.current.closed())
        self.current = None

    def systemd(self, message: str, at: int | None) -> None:
        starting = _STARTING.match(message)
        if starting is not None:
            self._start(starting.group("unit"), at)
            return
        ended = _FINISHED.match(message) or _DEACTIVATED.match(message)
        if ended is not None and self.current is not None and ended.group("unit") == self.current.unit:
            self.close()

    def _start(self, unit: str, at: int | None) -> None:
        if self.current is not None and self.current.unit != unit:
            self.overlapping_starts += 1
        self.close()
        # A start whose moment is unknown cannot be placed in time: its lines belong to no run.
        if at is not None:
            self.current = _OpenRun(at, unit)


def parse_journal(lines: Iterable[str]) -> Journal:
    """Split a ``journalctl -o short-iso`` or ``-o json`` journal of the guard's unit into runs.

    The format is detected from the input itself: the first non-blank line starting with ``{``
    means json (one journal entry per line), everything else is read as short-iso. A run opens
    at systemd's ``Starting <unit>`` line and closes at ``Finished <unit>``, ``<unit>: Deactivated
    successfully``, the next ``Starting``, or the end of the journal; another unit's end does not
    close it. A short-iso line that does not start with a timestamp continues a multi-line record
    and is skipped, as is a json line that is not a single valid JSON object; a line outside any
    run belongs to no reading.

    Examples:
        >>> journal = [
        ...     "2026-08-21T10:00:00+02:00 host systemd[1]: Starting guard.service - Restore presets...",
        ...     "2026-08-21T10:00:01+02:00 host soundtouch_presets.py[7]: Speaker 1     ok     wanted=6 found=6",
        ... ]
        >>> [(line.speaker, line.status) for line in parse_journal(journal).runs[0].speakers]
        [('Speaker 1', 'ok')]
    """
    materialised = list(lines)
    entries = _json_entries(materialised) if _is_json_journal(materialised) else _short_iso_entries(materialised)
    splitter = _Splitter()
    for entry in entries:
        if entry.at is None:
            splitter.bad_stamps += 1
        if entry.is_systemd:
            splitter.systemd(entry.message, entry.at)
        elif splitter.current is None:
            splitter.orphan_lines += 1
        elif entry.at is not None:
            _add_line(splitter.current, entry.message)
    splitter.close()
    reordered = sum(1 for earlier, later in itertools.pairwise(splitter.runs) if later.at < earlier.at)
    return Journal(
        runs=tuple(sorted(splitter.runs, key=lambda run: run.at)),
        bad_stamps=splitter.bad_stamps,
        overlapping_starts=splitter.overlapping_starts,
        reordered_runs=reordered,
        orphan_lines=splitter.orphan_lines,
    )


def parse_runs(lines: Iterable[str]) -> list[GuardRun]:
    """The runs of :func:`parse_journal`, in time order."""
    return list(parse_journal(lines).runs)


def run_reading(run: GuardRun) -> tuple[tuple[Finding, ...], Observed]:
    """One guard run as the watchdog's findings and what that pass could speak for.

    Each speaker is known by the name the guard logged. A speaker logged twice in one run speaks
    only for what both lines can, as :func:`soundtouch_watchdog.domain.observe.observe` rules.

    An ``error`` line is resolved by the request that failed. The guard asked the service for its
    device list before reading any speaker, and when that failed it logged every speaker as an
    error without reading one: that is ``service-down``, and those speakers speak for nothing. The
    service is known by its API path, or by one endpoint failing for two or more speakers in the
    run (no two speakers share an address). A request about ONE device failing for that speaker
    alone is neither: the service answered the others and nobody asked the speaker, so it speaks
    for nothing. Any other failed request is the speaker unreachable.
    """
    service, about_one = _service_requests(run)
    findings: list[Finding] = []
    speakers: dict[str, frozenset[FindingKind]] = {}
    for line in run.speakers:
        request = _endpoint(line)
        if request in service or request in about_one:
            speakers[line.speaker] = frozenset()
            if request in service and not any(finding.kind is _K.SERVICE_DOWN for finding in findings):
                findings.append(Finding(_K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", line.detail))
            continue
        kind, judged = _STATUSES[line.status]
        speakers[line.speaker] = speakers.get(line.speaker, judged) & judged
        if kind is not None:
            findings.append(Finding(kind, line.speaker, line.speaker, f"guard reported {line.status}"))
    # Every speaker the guard logged is one it was asked about; the run read them all unless one
    # of them speaks for nothing (the service failed, or nobody asked the speaker).
    read_all = bool(speakers) and all(_K.UNREACHABLE in kinds for kinds in speakers.values())
    observed = Observed(
        speakers=speakers,
        device_list=False,
        registry=False,
        registry_read=False,
        stations=frozenset(),
        pinned=None,
        all_speakers_read=read_all,
    )
    return tuple(findings), observed


def resample(runs: Sequence[GuardRun], *, every_s: int, phase_s: int) -> Resampled:
    """The passes of a poller waking every ``every_s`` seconds, ``phase_s`` past the boundary.

    Only runs that logged a speaker are readings: a run that crashed before reading anyone speaks
    for nothing and must not clear a streak. Each wake is a pass at the wake's own time, reading
    the latest reading at or before it. A wake that finds no newer reading than the last one makes
    no pass: a gap in the journal says the guard did not run, not that the speakers were away.
    Wakes go on until one has read the last reading. Readings are only ever dropped, never
    invented.

    Raises:
        ValueError: ``every_s`` is not positive.
    """
    if every_s <= 0:
        raise ValueError("the interval must be positive")
    readings = [run for run in runs if run.speakers]
    if not readings:
        return Resampled(passes=(), wakes=0, empty_wakes=0)
    starts = [run.at for run in readings]
    wake = starts[0] - starts[0] % every_s + phase_s
    passes: list[Pass] = []
    wakes = empty = 0
    last_index = -1
    while wake < starts[-1] + every_s:
        index = bisect.bisect_right(starts, wake) - 1
        if index > last_index:
            passes.append(Pass(wake, readings[index]))
            last_index = index
        elif last_index >= 0:
            empty += 1
        wakes += 1 if index >= 0 else 0
        wake += every_s
    return Resampled(passes=tuple(passes), wakes=wakes, empty_wakes=empty)


def replay(passes: Sequence[Pass], *, policy: AlertPolicy, rechecks: Sequence[GuardRun] = ()) -> Replay:
    """Fold every pass through the policy and deliver everything it makes due.

    Args:
        passes: The regular passes, in time order.
        policy: Thresholds, cooldown and confirm hold.
        rechecks: Runs a held alert may be rechecked with (usually the whole journal); runs that
            logged no speaker are skipped. The recheck happens when the hold ends, as the
            watchdog's does, and reads the latest run after the one the pass read and at or before
            that moment. Without one, or when the next pass comes first, a later regular pass
            confirms it.

    Returns:
        What would have been sent.
    """
    readings = [run for run in rechecks if run.speakers]
    starts = [run.at for run in readings]
    keys: Mapping[AlertKey, KeyState] = {}
    counts: Counter[FindingKind] = Counter()
    alerts: list[Sent] = []
    recoveries: list[Sent] = []
    for index, this in enumerate(passes):
        following = passes[index + 1] if index + 1 < len(passes) else None
        findings, observed = run_reading(this.run)
        counts.update(kind for kind, _ in {(f.kind, f.subject) for f in findings})
        folded = fold(keys, findings, observed, now=this.at, policy=policy)
        keys = _deliver(folded, at=this.at, alerts=alerts, recoveries=recoveries)
        recheck_at = folded.recheck_at
        if recheck_at is None or (following is not None and recheck_at >= following.at):
            continue
        recheck = _recheck_run(readings, starts, after=this.run.at, until=recheck_at)
        if recheck is not None:
            findings, observed = run_reading(recheck)
            folded = confirm(keys, findings, observed, now=recheck_at, policy=policy)
            keys = _deliver(folded, at=recheck_at, alerts=alerts, recoveries=recoveries)
    return Replay(passes=len(passes), counts=dict(counts), alerts=tuple(alerts), recoveries=tuple(recoveries))


def sweep(runs: Sequence[GuardRun], *, policy: AlertPolicy, every_s: int, phase_step_s: int) -> Sweep:
    """Replay the journal once per wake phase and keep the phase where ``unreachable`` alerts most.

    The worst phase, not the typical one, because a threshold must hold whenever the watchdog
    happens to wake. It is chosen by the swept kind alone, so that an alert of another kind (a
    service outage one phase happens to catch) cannot hide it.

    Raises:
        ValueError: ``phase_step_s`` is not positive.
    """
    if phase_step_s <= 0:
        raise ValueError("the phase step must be positive")
    results: list[PhaseResult] = []
    for phase in range(0, every_s, phase_step_s):
        resampled = resample(runs, every_s=every_s, phase_s=phase)
        result = replay(resampled.passes, policy=policy, rechecks=runs)
        by_kind = Counter(sent.key.kind for sent in result.alerts)
        results.append(PhaseResult(phase, result, resampled.empty_wakes, dict(by_kind)))
    worst = max(results, key=lambda r: (r.alerts_by_kind.get(SWEPT_KIND, 0), len(r.replay.alerts), -r.phase_s))
    return Sweep(phases=tuple(results), worst=worst)


def main(argv: Sequence[str] | None = None) -> int:
    """Replay a saved guard journal for each ``--unreachable`` threshold and print the result.

    Parses `arguments` itself (rather than delegating to :meth:`click.Command.main`) so a bad
    option raises ``SystemExit(2)`` while every other outcome returns an int: `click`'s own
    `main()` always calls `sys.exit()`, even on success, which a caller wanting the return value
    (every test here, and `if __name__ == "__main__"` below) cannot use directly.
    """
    arguments = sys.argv[1:] if argv is None else list(argv)
    as_json = "--json" in arguments
    try:
        with _cli.make_context("replay_guard_journal.py", list(arguments)) as ctx:
            return int(_cli.invoke(ctx))
    except click_exceptions.Exit as exc:
        raise SystemExit(exc.exit_code) from None
    except click_exceptions.UsageError as exc:
        exc.show()
        if as_json:
            sys.stdout.write(json.dumps({"ok": False, "error": exc.format_message()}) + "\n")
        raise SystemExit(2) from None


def _add_line(run: _OpenRun, message: str) -> None:
    speaker = _SPEAKER_LINE.match(message)
    if speaker is None or speaker.group("status") not in _STATUSES:
        run.unread.append(message)
        return
    run.speakers.append(SpeakerLine(speaker.group("name"), speaker.group("status"), speaker.group("rest") or ""))


def _endpoint(line: SpeakerLine) -> tuple[str, str] | None:
    request = _FAILED_REQUEST.search(line.detail) if line.status == "error" else None
    return None if request is None else (request.group("endpoint"), request.group("path"))


def _service_requests(run: GuardRun) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    """The failed requests that were the service down, and those about one speaker alone."""
    by_endpoint: dict[str, set[str]] = {}
    failed: set[tuple[str, str]] = set()
    for line in run.speakers:
        request = _endpoint(line)
        if request is not None:
            failed.add(request)
            by_endpoint.setdefault(request[0], set()).add(line.speaker)
    shared = {request for request in failed if len(by_endpoint[request[0]]) > 1}
    api = {request for request in failed if request[1].startswith(_SERVICE_PATH)}
    about_one = {request for request in api - shared if _ONE_DEVICE_PATH.match(request[1])}
    return frozenset(shared | (api - about_one)), frozenset(about_one)


def _epoch(stamp: str) -> int | None:
    try:
        return int(datetime.strptime(_FRACTION.sub("", stamp, count=1), "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except ValueError:
        return None


def _deliver(folded: Folded, *, at: int, alerts: list[Sent], recoveries: list[Sent]) -> Mapping[AlertKey, KeyState]:
    alerts.extend(Sent(at, key, folded.keys[key].streak) for key in folded.alerts)
    recoveries.extend(Sent(at, key, folded.keys[key].streak) for key in folded.recoveries)
    return mark_delivered(folded, alerts=folded.alerts, recoveries=folded.recoveries, now=at)


def _recheck_run(runs: Sequence[GuardRun], starts: list[int], *, after: int, until: int) -> GuardRun | None:
    index = bisect.bisect_right(starts, until) - 1
    return runs[index] if index >= 0 and starts[index] > after else None


def _with_unreachable(threshold: int) -> AlertPolicy:
    thresholds = dict(DEFAULT_POLICY.thresholds)
    thresholds[_K.UNREACHABLE] = threshold
    return replace(DEFAULT_POLICY, thresholds=thresholds)


def _fail(message: str, *, as_json: bool) -> int:
    sys.stderr.write(message + "\n")
    if as_json:
        sys.stdout.write(json.dumps({"ok": False, "error": message}) + "\n")
    return 2


def _warn(journal: Journal, *, rows: Sequence[tuple[int, Sweep]]) -> None:
    phases = rows[0][1].phases
    worst = max(phases, key=lambda p: p.empty_wakes)
    if worst.empty_wakes:
        # Resampling only drops readings, so across an empty wake a streak counts runs, not passes.
        # A guard can slow down exactly while speakers time out, so these sit on the faults.
        sys.stderr.write(
            f"warning: up to {worst.empty_wakes} wakes of a phase found no newer guard run"
            f" (phase +{worst.phase_s} s); a streak across them counts runs, so a threshold in passes"
            " reads late there\n"
        )
    for count, what in (
        (journal.overlapping_starts, "runs started while another unit's run was open; their lines mix"),
        (journal.bad_stamps, "lines had a timestamp that could not be read and were dropped"),
        (journal.orphan_lines, "guard lines were logged outside any run and were dropped"),
        (journal.reordered_runs, "places where a run started before the one logged ahead of it; runs were sorted"),
    ):
        if count:
            sys.stderr.write(f"warning: {count} {what}\n")


def _read(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _default_every_minutes() -> int:
    return _SHIPPED.intervals.site_pass_s // 60


def _thresholds(_ctx: click.Context, _param: click.Parameter, value: str | None) -> list[int] | None:
    """Parse ``--unreachable``: a comma-separated list of thresholds, each at least 1."""
    if value is None:
        return None
    try:
        values = [int(part) for part in value.split(",")]
    except ValueError:
        raise click.BadParameter(f"not a comma-separated list of whole numbers: {value!r}") from None
    if any(threshold < 1 for threshold in values):
        raise click.BadParameter("every threshold must be at least 1")
    return values


@click.command("replay-guard-journal", context_settings=CLICK_CONTEXT_SETTINGS, help=__doc__)
@option("--file", "file_", required=True, help="the saved journal (journalctl -o short-iso or -o json), or - for stdin")
@option(
    "--every",
    type=click.IntRange(min=1),
    default=None,
    help=f"the watchdog's pass interval, minutes ({_default_every_minutes()})",
)
@option("--phase-step", type=click.IntRange(min=1), default=120, help="seconds between wake phases tried (120)")
@option(
    "--unreachable",
    callback=_thresholds,
    default=None,
    help=f"unreachable thresholds to try ({DEFAULT_POLICY.thresholds[SWEPT_KIND]})",
)
@option("--json", "as_json", is_flag=True, help="print the report as JSON")
def _cli(
    *,
    file_: str,
    every: int | None,
    phase_step: int,
    unreachable: list[int] | None,
    as_json: bool,
) -> int:
    every = every if every is not None else _default_every_minutes()
    unreachable = unreachable if unreachable is not None else [DEFAULT_POLICY.thresholds[SWEPT_KIND]]
    try:
        lines = sys.stdin.readlines() if file_ == "-" else _read(Path(file_))
    except OSError as exc:
        return _fail(f"cannot read {file_}: {exc.strerror or exc}", as_json=as_json)
    journal = parse_journal(lines)
    if not journal.runs:
        return _fail(
            f"no guard runs in {file_}: expected systemd 'Starting' lines from journalctl -o short-iso or -o json",
            as_json=as_json,
        )
    if not any(run.speakers for run in journal.runs):
        return _fail(f"no guard run logged a speaker in {file_}: nothing to replay", as_json=as_json)
    every_s = every * 60
    rows = [
        (threshold, sweep(journal.runs, policy=_with_unreachable(threshold), every_s=every_s, phase_step_s=phase_step))
        for threshold in unreachable
    ]
    _warn(journal, rows=rows)
    if as_json:
        sys.stdout.write(json.dumps(_report(journal, every_s=every_s, rows=rows), indent=2) + "\n")
    else:
        sys.stdout.write(_render(journal, every_s=every_s, rows=rows) + "\n")
    return 0


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat()


def _sent(items: Iterable[Sent]) -> list[dict[str, object]]:
    return [{"at": _iso(s.at), "kind": s.key.kind.value, "subject": s.key.subject, "streak": s.streak} for s in items]


def _kinds(counts: Mapping[FindingKind, int]) -> dict[str, int]:
    return {kind.value: n for kind, n in sorted(counts.items())}


def _threshold_row(threshold: int, result: Sweep) -> dict[str, object]:
    worst = result.worst
    return {
        "unreachable": threshold,
        "worst_phase_s": worst.phase_s,
        "alerts_by_phase": [{"phase_s": p.phase_s, "alerts": _kinds(p.alerts_by_kind)} for p in result.phases],
        "passes": worst.replay.passes,
        "counts": _kinds(worst.replay.counts),
        "alerts": len(worst.replay.alerts),
        "recoveries": len(worst.replay.recoveries),
        "sent": _sent(worst.replay.alerts),
    }


def _report(journal: Journal, *, every_s: int, rows: Sequence[tuple[int, Sweep]]) -> dict[str, object]:
    runs = journal.runs
    speakers = Counter(line.speaker for run in runs for line in run.speakers)
    return {
        "ok": True,
        "runs": len(runs),
        "runs_without_speakers": sum(1 for run in runs if not run.speakers),
        "from": _iso(runs[0].at),
        "to": _iso(runs[-1].at),
        "unread_lines": sum(len(run.unread) for run in runs),
        "bad_stamps": journal.bad_stamps,
        "overlapping_starts": journal.overlapping_starts,
        "reordered_runs": journal.reordered_runs,
        "orphan_lines": journal.orphan_lines,
        "speakers": dict(sorted(speakers.items())),
        "every_s": every_s,
        "longest_gap_s": max((b.at - a.at for a, b in itertools.pairwise(runs)), default=None),
        "empty_wakes_by_phase": [p.empty_wakes for p in rows[0][1].phases],
        "thresholds": [_threshold_row(threshold, result) for threshold, result in rows],
    }


def _render(journal: Journal, *, every_s: int, rows: Sequence[tuple[int, Sweep]]) -> str:
    runs = journal.runs
    speakers = Counter(line.speaker for run in runs for line in run.speakers)
    lines = [
        f"{len(runs)} guard runs ({sum(1 for run in runs if not run.speakers)} without a speaker line), "
        f"{_iso(runs[0].at)} to {_iso(runs[-1].at)}, {sum(len(run.unread) for run in runs)} unread lines, "
        f"empty wakes by phase {[p.empty_wakes for p in rows[0][1].phases]}, one pass every {every_s} s",
        "speakers: " + ", ".join(f"{name} ({n} lines)" for name, n in sorted(speakers.items())),
    ]
    for threshold, result in rows:
        lines.extend(_render_row(threshold, result))
    return "\n".join(lines)


def _render_row(threshold: int, result: Sweep) -> list[str]:
    worst = result.worst.replay
    phases = "; ".join(f"+{p.phase_s} s {_kinds(p.alerts_by_kind) or 'none'}" for p in result.phases)
    return [
        f"unreachable {threshold:>3}: {len(worst.alerts)} alerts, {len(worst.recoveries)} recoveries "
        f"(worst phase +{result.worst.phase_s} s; by phase: {phases})",
        *(f"    {_iso(s.at)}  {s.key.kind.value:<14} {s.key.subject}  streak {s.streak}" for s in worst.alerts),
    ]


if __name__ == "__main__":
    sys.exit(main())
