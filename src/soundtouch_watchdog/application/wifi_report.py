"""Build the daily Wi-Fi report from the stored samples, and remember which day ``serve`` owes.

One speaker is folded at a time while its samples stream past, so memory holds the report and
never the samples. The database is closed before any access point is looked up: a read left open
would keep the sampler's log from being folded back into the file.

``serve`` builds the report between a pass and its delivery, outside the state lock. The read is
given :data:`READ_BUDGET_S`. A report that is not read by then, cannot be read, or meets any other
error on the way is not sent and costs the pass nothing: the log says why, the day stays owed, and
:mod:`.wifi_report_retry` says when it is tried again. When the tries have failed for
:data:`TELL_AFTER_S`, a short note says so in the report's place, once for each day's report.

A database that is missing is no error here: the report then says that no sample was stored, which
is what the owner has to hear.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain.errors import (
    WIFI_STORE_REFUSALS,
    DatabaseMissingError,
    WifiReportTooSlowError,
)
from ..domain.text import describe_exception, exception_text, scrubbed_traceback, without_url_secrets
from ..domain.wifi_fold import FoldRules, fold_speaker, ranked
from ..domain.wifi_pace import LOOK_AHEAD_S, LOOK_BACK_S
from ..domain.wifi_report import OTHER_LINKS, WifiReport, day_windows
from ..domain.wifi_report_due import ReportDue
from ..domain.wifi_report_message import ReportNotMade

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from datetime import date

    from ..domain.wifi_report import DayWindow, Link, Reading, SignalLimits, SpeakerReport
    from ..domain.wifi_report_due import ReportTime
    from .ports import AccessPointNames, OpenSamples, SampleReader

__all__ = [
    "READ_BUDGET_S",
    "TELL_AFTER_S",
    "WifiOwed",
    "WifiReportConfig",
    "WifiReportPorts",
    "WifiReporter",
    "WifiSettled",
    "build_report",
]

logger = logging.getLogger(__name__)

#: How long ``serve`` may read samples for one report.
READ_BUDGET_S = 25.0
#: How long a day's report has to have failed before the owner is told: a database locked for a
#: moment is not worth a message.
TELL_AFTER_S = 3600


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReportConfig:
    """What the report covers and how it is read.

    Attributes:
        site: The site's name.
        due: The time of day it is due, and the zone its days are cut in.
        days: How many days it covers.
        interval_s: Seconds between two samples.
        limits: The signal levels' limits.
        unknown_minutes: The unknown minutes from which that is a day's trouble.
        access_points: The names set by hand, by radio address; they win over a looked-up name.
    """

    site: str
    due: ReportTime
    days: int
    interval_s: int
    limits: SignalLimits
    unknown_minutes: int
    access_points: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiReportPorts:
    """What the report is read through.

    Attributes:
        open_samples: Opens the stored samples for reading.
        names: Looks access points up; ``None`` when the settings switch that off.
        monotonic: The clock the read's budget is measured on.
    """

    open_samples: OpenSamples
    names: AccessPointNames | None
    monotonic: Callable[[], float] = time.monotonic


def build_report(
    config: WifiReportConfig,
    ports: WifiReportPorts,
    *,
    windows: Sequence[DayWindow],
    budget_s: float | None = None,
) -> WifiReport:
    """The report over ``windows``.

    Args:
        config: What the report covers.
        ports: What it is read through.
        windows: The days, oldest first; at least one.
        budget_s: How long the read may take; ``None`` for as long as it takes.

    Returns:
        The report. A speaker without a sample in the windows is left out.

    Raises:
        DatabaseMissingError: No sample was ever stored.
        DatabaseNewerError: A newer release wrote the database.
        DatabaseOlderError: ``serve`` has not migrated the database yet.
        SqliteTooOldError: The linked SQLite is older than the store's floor.
        WifiReportTooSlowError: The read took longer than ``budget_s``.
        WifiStoreError: The database refused the open or a read, or a stored sample is damaged.
    """
    limit = _ReadLimit(budget_s, ports.monotonic)
    rules = FoldRules(
        windows=tuple(windows),
        interval_s=config.interval_s,
        tz=config.due.tz,
        unknown_minutes=config.unknown_minutes,
    )
    with ports.open_samples() as reader:
        speakers = _speakers(reader, rules, limit)
    return WifiReport(
        site=config.site,
        interval_s=config.interval_s,
        limits=config.limits,
        windows=tuple(windows),
        speakers=speakers,
        access_points=_names(config, ports.names, speakers),
    )


class _ReadLimit:
    # Bounds a read by looking at the clock between two samples: SQLite steps a row at a time.
    def __init__(self, budget_s: float | None, monotonic: Callable[[], float]) -> None:
        self._budget_s = budget_s
        self._monotonic = monotonic
        self._started = monotonic()

    def over(self, readings: Iterable[Reading]) -> Iterator[Reading]:
        for reading in readings:
            if self._budget_s is not None and self._monotonic() - self._started > self._budget_s:
                raise WifiReportTooSlowError(self._budget_s)
            yield reading


def _speakers(reader: SampleReader, rules: FoldRules, limit: _ReadLimit) -> tuple[SpeakerReport, ...]:
    # The samples around the window tell how far apart those inside were taken, whatever today's setting
    # is; the last one before it also says which radio the first day started on.
    since, until = rules.windows[0].start - LOOK_BACK_S, rules.windows[-1].end + LOOK_AHEAD_S
    # Read first: a speaker that leaves while the samples are read is told so by the next report.
    in_set = reader.wifi_set_ids()
    folded = (
        fold_speaker(
            device_id,
            limit.over(reader.readings(device_id, since=since, until=until)),
            rules=rules,
            in_set=device_id in in_set,
        )
        for device_id in reader.device_ids()
    )
    return ranked([speaker for speaker in folded if speaker is not None])


def _names(
    config: WifiReportConfig, names: AccessPointNames | None, speakers: Sequence[SpeakerReport]
) -> Mapping[str, str]:
    by_hand = config.access_points
    used = {link for speaker in speakers for link in _radios(speaker)} - {OTHER_LINKS}
    unnamed = sorted({link.bssid for link in used} - by_hand.keys())
    if names is None or not unnamed:
        return by_hand
    near = sorted({speaker.address for speaker in speakers if speaker.address})
    return {**names.look_up(unnamed, near=near), **by_hand}


def _radios(speaker: SpeakerReport) -> Iterator[Link]:
    yield from speaker.links
    # The first change may come from a radio the speaker was on before the window only.
    yield from (change.before for day in speaker.days for change in day.changes)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSettled:
    """What a pass writes about the report.

    Attributes:
        day: The day now settled.
        after: The day the state held when the pass decided, so a state changed since is left alone.
    """

    day: date
    after: date | None


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiOwed:
    """What one pass owes of the daily report.

    Attributes:
        due: The day to report, or the day to settle without a report.
        report: The report of that day; ``None`` when none is owed or tried, or it could not be built.
        offered_to: The notifiers it, or the note in its place, may be sent to in this pass.
        after: The day the state held.
        settled: The last day settled before it, by the state or by what the loop knows was delivered.
        not_made: What is sent in the report's place, when it could not be made for long enough.
    """

    due: ReportDue
    report: WifiReport | None = None
    offered_to: frozenset[str] = frozenset()
    after: date | None = None
    settled: date | None = None
    not_made: ReportNotMade | None = None

    @property
    def unbuilt(self) -> bool:
        """It was to be sent to somebody and could not be built."""
        return self.due.day is not None and bool(self.offered_to) and self.report is None

    def to_record(self, *, delivered: bool) -> WifiSettled | None:
        """What to record: the day delivered, or the day settled without a report; ``None`` for nothing."""
        # The note about a report that could not be made settles nothing: the report stays owed.
        told = delivered and self.report is not None and self.not_made is None
        day = self.due.day if told else self.due.settle
        return None if day is None else WifiSettled(day=day, after=self.after)


@dataclass(slots=True, kw_only=True)
class _Failing:
    day: date
    since: int
    told: bool = False


class WifiReporter:
    """The daily report as ``serve``'s loop asks for it, on the loop's own thread.

    The built report is kept until its day is settled, so a report no notifier took is
    sent again without reading the samples again.
    """

    def __init__(self, config: WifiReportConfig, ports: WifiReportPorts) -> None:
        """Keep the settings and the ports; nothing is read until a report is owed."""
        self._config = config
        self._ports = ports
        self._built: WifiReport | None = None
        self._told: date | None = None
        self._logged: set[tuple[date, str]] = set()
        self._why = ""
        self._failing: _Failing | None = None

    @property
    def budget_s(self) -> float:
        """The longest one report can take: its read and the look-up of its access points."""
        return READ_BUDGET_S + (0.0 if self._ports.names is None else self._ports.names.budget_s)

    def reschedule(self, due: ReportTime) -> None:
        """Take another time of day for the report from now on; a day already settled stays settled.

        Args:
            due: When each day's report is due.
        """
        self._config = replace(self._config, due=due)

    def due(self, settled: date | None, *, now: int) -> ReportDue:
        """What is owed at ``now``.

        Args:
            settled: The last day settled, as the state holds it.
            now: Epoch seconds.

        Returns:
            The day to report, or the day to record. A day that was delivered while its record
            could not be written is recorded now and not sent again.
        """
        due = self._config.due.due(settled, now=now)
        return ReportDue(settle=due.day) if due.day is not None and due.day == self._told else due

    def settled_before(self, day: date, *, recorded: date | None) -> date | None:
        """The last day settled before ``day``.

        Args:
            day: The day owed.
            recorded: The last day settled, as the state holds it.

        Returns:
            The recorded day, or the later one that was delivered while its record could not be written.
        """
        told = self._told
        return told if told is not None and recorded is not None and recorded < told < day else recorded

    def report(self, day: date) -> WifiReport | None:
        """The report of ``day``, built once and kept; ``None`` when it cannot be built now.

        Args:
            day: The last day it covers.

        Returns:
            The report. Why there is none is logged, once per day and reason.
        """
        if self._built is None or self._built.day != day:
            self._built = self._build(day)
        return self._built

    def delivered(self, day: date) -> None:
        """Remember that ``day``'s report reached a notifier, and drop it."""
        self._told = day
        self._built = None

    def nothing_to_tell(self, day: date) -> None:
        """End ``day`` without a message: its report was built and no notifier wants it.

        The failed tries are forgotten and the day is not judged again, as after a delivered report.

        Args:
            day: The day the report is for.
        """
        self.made()
        self.delivered(day)

    def not_composed(self, day: date, exc: Exception) -> None:
        """Log an error nobody foresaw while ``day``'s built report was put into a message.

        Args:
            day: The day the report is for.
            exc: What was raised.
        """
        self._log(day, exc, what="put into a message", reason=describe_exception(exc), level=logging.ERROR)

    def not_made(self, day: date, *, now: int) -> ReportNotMade | None:
        """What to tell the owner after a try at ``day``'s report that just failed.

        Args:
            day: The day the report is for.
            now: Epoch seconds.

        Returns:
            Why there is no report, once every try since the last report that was made has failed
            for :data:`TELL_AFTER_S`; ``None`` before that and once the day's note was delivered.
        """
        failing = self._failing
        if failing is None or failing.day != day:
            # The next day's report failing as well is the same trouble: tries a day apart would
            # otherwise each count as a first one, and nobody would ever be told.
            failing = self._failing = _Failing(day=day, since=now if failing is None else failing.since)
        # A clock set back starts the wait anew instead of stretching it.
        failing.since = min(failing.since, now)
        if failing.told or now - failing.since < TELL_AFTER_S:
            return None
        return ReportNotMade(site=self._config.site, day=day, reason=self._why)

    def made(self) -> None:
        """Forget the failed tries: a report was built and put into a message."""
        self._failing = None

    def not_made_told(self) -> None:
        """Remember that the note reached a notifier, so that day's is not sent again."""
        if self._failing is not None:
            self._failing.told = True

    def _build(self, day: date) -> WifiReport | None:
        try:
            return self._read(day)
        except (*WIFI_STORE_REFUSALS, WifiReportTooSlowError) as exc:
            self._log(day, exc, what="built", reason=exception_text(exc), level=logging.WARNING)
        except Exception as exc:
            # The pass waits with its alerts: whatever this is, it costs the report alone.
            self._log(day, exc, what="built", reason=describe_exception(exc), level=logging.ERROR)
        return None

    def _read(self, day: date) -> WifiReport:
        windows = day_windows(day, days=self._config.days, tz=self._config.due.tz)
        try:
            return build_report(self._config, self._ports, windows=windows, budget_s=READ_BUDGET_S)
        except DatabaseMissingError:
            return WifiReport(
                site=self._config.site, interval_s=self._config.interval_s, limits=self._config.limits, windows=windows
            )

    def _log(self, day: date, exc: Exception, *, what: str, reason: str, level: int) -> None:
        reason = self._why = without_url_secrets(reason)
        # Once per day and reason; an earlier day's reasons are of no use any more.
        self._logged = {told for told in self._logged if told[0] == day}
        if (day, reason) in self._logged:
            return
        self._logged.add((day, reason))
        logger.log(
            level,
            "the Wi-Fi report for %s could not be %s and stays owed: %s",
            day,
            what,
            reason,
            extra={"wifi_report_traceback": scrubbed_traceback(exc)},
        )
