"""Which notifier carries which part of a message, and what a delivery settles.

Every part a pass, a start or a failing streak can make due has a switch per notifier (owner
decisions 2026-10-12): the owner may want recoveries on the phone and not in the inbox. A
notifier gets its own message, composed by the existing composers from only the parts it
carries. A recovery goes only where its alert would go, and the "passes complete again" note only
where the failing report would go, so a channel never hears "fixed" about something it was
never told. A part no notifier carries is settled at once, so nothing stays owed for ever. A message the
hourly floor holds back (:mod:`.floor`) still carries its parts: they are neither settled at once
nor counted as sent, so they stay owed for the notifier's next message.

Repair reports ride after a notifier's digest where its ``repairs`` switch is on: the clock
repair's (:mod:`.clock_report`), each named by its attempt (device id, start time), and the
account repair's (:mod:`.account_report`), each named by its repair (account, start time), and the
wedge repair's (:mod:`.wedge_report`), each named by its press (device id, start time), so a
delivery settles exactly the reports it carried.

The daily Wi-Fi report (:mod:`.wifi_report_message`) comes last, where the ``wifi_report`` switch
is on. It is one part, not one per speaker: a carrier that took the message settles its day.

A part at the level ``on_error`` is sent only when it tells of something wrong: a start after an
outage or with lost data, a repair that failed, a Wi-Fi report with a speaker that was not fine on a
day nobody was told of yet. What
is held back for that is settled like a part no notifier carries.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple, Protocol

from .account_report import with_account_reports
from .clock_report import with_clock_reports
from .digest import compose_digest
from .findings import FindingKind
from .message_part import MessageLevel, MessagePart
from .self_report import SelfNotes, Start, compose_start, with_self_notes
from .wedge_report import with_wedge_reports
from .wifi_report_message import ReportNotMade, with_wifi_report

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping
    from datetime import date, tzinfo

    from .account_report import AccountRepairKey, AccountReport
    from .clock_report import ClockReport, RepairKey
    from .digest import DigestContext, Message
    from .policy import Folded
    from .watch import AlertKey, Baseline
    from .wedge_report import WedgeRepairKey, WedgeReport
    from .wifi_report import WifiReport

__all__ = [
    "DueParts",
    "MessagePart",
    "MessageRouting",
    "NotifierSwitches",
    "RepairReports",
    "Routed",
    "Settled",
    "route_digest",
    "route_start",
    "settle",
    "with_routed_notes",
    "with_routed_repairs",
    "with_routed_wifi_report",
]


class _RepairReport(Protocol):
    @property
    def worked(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class NotifierSwitches:
    """What one notifier carries.

    Attributes:
        parts: The parts it can be sent; every part by default.
        on_error: Those of ``parts`` it is sent only when they tell of something wrong
            (:class:`~.message_part.MessageLevel`).
        muted_kinds: Alert kinds this notifier never carries, nor their recoveries.
        repair_on: A repair is switched on for any repairable kind (a dry run too), so it makes
            repair reports; while none is, the ``repairs`` switch alone does not keep this notifier
            from being silent (owner 2026-10-21). A report left from before the repair was switched
            off is still carried where the switch is on.
        wifi_on: The Wi-Fi speakers are sampled, so there is a daily Wi-Fi report; while they are
            not, the ``wifi_report`` switch alone does not keep this notifier from being silent.
    """

    parts: frozenset[MessagePart] = frozenset(MessagePart)
    on_error: frozenset[MessagePart] = frozenset()
    muted_kinds: frozenset[FindingKind] = frozenset()
    repair_on: bool = True
    wifi_on: bool = True

    @classmethod
    def at_levels(
        cls,
        levels: Mapping[MessagePart, MessageLevel],
        *,
        muted_kinds: frozenset[FindingKind],
        repair_on: bool,
        wifi_on: bool,
    ) -> NotifierSwitches:
        """The switches these levels stand for.

        Args:
            levels: Each part's level.
            muted_kinds: As the attribute.
            repair_on: As the attribute.
            wifi_on: As the attribute.

        Returns:
            The switches. The first-pass summary never tells of an error, so ``on_error`` switches it off.
        """
        on_error = frozenset(p for p, level in levels.items() if level is MessageLevel.ON_ERROR)
        always = frozenset(p for p, level in levels.items() if level is MessageLevel.ALWAYS)
        on_error -= {MessagePart.BASELINE_SUMMARY}
        return cls(
            parts=always | on_error, on_error=on_error, muted_kinds=muted_kinds, repair_on=repair_on, wifi_on=wifi_on
        )

    def sends(self, part: MessagePart, *, trouble: bool) -> bool:
        """Whether this notifier is sent ``part`` now.

        Args:
            part: The part.
            trouble: Whether what is due of it tells of something wrong.
        """
        return self.carries(part) and (trouble or part not in self.on_error)

    def sends_wifi_report(self, report: WifiReport | ReportNotMade, *, settled: date | None) -> bool:
        """Whether this notifier is sent this daily Wi-Fi report, or the note that it could not be made.

        Args:
            report: The report, or why there is none, which is always trouble.
            settled: The last day settled before it; the days since then decide whether it tells of trouble.
        """
        trouble = isinstance(report, ReportNotMade) or report.tells_of_trouble(settled=settled)
        return self.sends(MessagePart.WIFI_REPORT, trouble=trouble)

    def sent_repairs[R: _RepairReport](self, reports: Iterable[R]) -> tuple[R, ...]:
        """Those of ``reports`` this notifier is sent, in their order: a repair that did not work is trouble."""
        return tuple(r for r in reports if self.sends(MessagePart.REPAIRS, trouble=not r.worked))

    def carries(self, part: MessagePart) -> bool:
        """Whether this notifier is sent ``part`` at all, always or only on an error."""
        return part in self.parts

    def delivers(self, part: MessagePart) -> bool:
        """Whether ``part`` can reach this notifier at all, by the rule that carries it.

        A recovery needs its alert and the recovered note needs the failing report, so neither
        counts on its own; a repair report needs a repair switched on and the Wi-Fi report needs
        sampling switched on; every other part goes where its switch is on.
        """
        if part is MessagePart.REPAIRS:
            return self.repair_on and self.carries(part)
        if part is MessagePart.WIFI_REPORT:
            return self.wifi_on and self.carries(part)
        if part is MessagePart.ALERTS:
            return any(self.carries_alert(kind) for kind in FindingKind)
        if part is MessagePart.RECOVERIES:
            return any(self.carries_recovery(kind) for kind in FindingKind)
        if part is MessagePart.PASSES_COMPLETE_AGAIN:
            return self.carries_recovered_note()
        return self.carries(part)

    def carries_alert(self, kind: FindingKind) -> bool:
        """Whether an alert of ``kind`` goes through this notifier."""
        return kind.alerts and self.carries(MessagePart.ALERTS) and kind not in self.muted_kinds

    def carries_recovery(self, kind: FindingKind) -> bool:
        """Whether a recovery of ``kind`` goes through this notifier: only where its alert would."""
        return self.carries(MessagePart.RECOVERIES) and self.carries_alert(kind)

    def carries_recovered_note(self) -> bool:
        """Whether "passes complete again" goes through this notifier: only where the report would."""
        return self.carries(MessagePart.PASSES_COMPLETE_AGAIN) and self.carries(MessagePart.FAILING_PASSES)

    @property
    def silent(self) -> bool:
        """This notifier carries nothing at all: no part reaches it by its own rule (:meth:`delivers`)."""
        return not any(self.delivers(part) for part in MessagePart)


@dataclass(frozen=True, slots=True)
class MessageRouting:
    """The switches of every configured notifier, by notifier name.

    Attributes:
        by_notifier: Each configured notifier's switches; a notifier that is not configured has
            no entry.
        start_outage_s: Seconds without a completed pass after which a start tells of an outage.
    """

    by_notifier: Mapping[str, NotifierSwitches]
    start_outage_s: int = 3600

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_notifier", MappingProxyType(dict(self.by_notifier)))

    def carriers(self, part: MessagePart) -> tuple[str, ...]:
        """The notifiers whose switch for ``part`` is on, in configuration order."""
        return tuple(name for name, switches in self.by_notifier.items() if switches.carries(part))

    def wants_wifi_report(self, report: WifiReport, *, settled: date | None) -> bool:
        """Whether any notifier is to be sent this report.

        Args:
            report: The report.
            settled: The last day settled before it.
        """
        return any(s.sends_wifi_report(report, settled=settled) for s in self.by_notifier.values())

    def holds_back_start(self, start: Start) -> bool:
        """Whether nobody is sent this start message although some notifier carries it: nothing was wrong.

        Args:
            start: What the start knows about the time before it.
        """
        trouble = start.troubled(outage_s=self.start_outage_s)
        sent = any(s.sends(MessagePart.START, trouble=trouble) for s in self.by_notifier.values())
        return bool(self.carriers(MessagePart.START)) and not sent

    def heard_from(self) -> tuple[str, ...]:
        """The notifiers watched for health: those that carry anything, in configuration order.

        A notifier with every switch off is never sent anything, so its failing streak could never
        end; it counts as not configured for health and its streak is dropped.
        """
        return tuple(name for name, switches in self.by_notifier.items() if not switches.silent)

    def reaches_nobody(self, part: MessagePart) -> bool:
        """Whether ``part`` can reach no notifier at all; so it is with no notifier configured.

        Args:
            part: The part of a message.
        """
        return not any(switches.delivers(part) for switches in self.by_notifier.values())

    def unrouted_kinds(self) -> frozenset[FindingKind]:
        """Alerting kinds no configured notifier carries.

        An empty routing (no notifier configured, or a pass built with no notifier names) has
        nobody to carry anything, so it routes nothing away and its passes judge alerts as they
        always did.
        """
        if not self.by_notifier:
            return frozenset()
        switches = self.by_notifier.values()
        return frozenset(k for k in FindingKind if k.alerts and not any(s.carries_alert(k) for s in switches))

    def unheard_repairs(self, kinds: Iterable[FindingKind]) -> tuple[FindingKind, ...]:
        """Those of ``kinds`` no one notifier carries both the alert and the repair reports of.

        Such a repair runs only after its alert went out, and what a repair that failed did is told
        by its report, so whoever gets the alert must get the reports too.

        Args:
            kinds: The kinds that are repaired after an alert.
        """
        heard = tuple(each for each in self.by_notifier.values() if each.carries(MessagePart.REPAIRS))
        return tuple(kind for kind in kinds if not any(each.carries_alert(kind) for each in heard))

    def deaf_to_links(self) -> tuple[str, ...]:
        """The notifiers that carry ``unreachable`` alerts but no ``wifi-link`` ones, in configuration order.

        A ``wifi-link`` alert may hold an ``unreachable`` one back only where there are none: such a
        notifier would be told of neither.
        """
        return tuple(
            name
            for name, switches in self.by_notifier.items()
            if switches.carries_alert(FindingKind.UNREACHABLE) and not switches.carries_alert(FindingKind.WIFI_LINK)
        )

    @property
    def sends_nothing(self) -> bool:
        """No configured notifier carries anything.

        An empty routing - no notifier configured - sends nothing; serve refuses to start without a
        notifier, so callers that report it guard on having one.
        """
        return all(switches.silent for switches in self.by_notifier.values())


@dataclass(frozen=True, slots=True, kw_only=True)
class Routed:
    """One notifier's message and the parts it carries.

    Attributes:
        message: What this notifier is sent; ``None`` when it carries nothing due.
        alerts: The due alerts in it.
        recoveries: The due recoveries in it.
        first_pass: It carries the first-pass summary.
        corrupt: It carries the corrupt notices: the state file's, the Wi-Fi sample database's, or
            both (one switch, ``corrupt_state``, carries both).
        recovered: It carries "passes complete again".
        clock_repairs: The clock repair reports in it, by attempt.
        account_repairs: The account repair reports in it, by repair.
        wedge_repairs: The wedge repair reports in it, by press.
        wifi_report: It carries the daily Wi-Fi report.
        wifi_report_alone: It carries that report and nothing else, so it does not count against
            the message floor (:mod:`.floor`).
    """

    message: Message | None
    alerts: tuple[AlertKey, ...] = ()
    recoveries: tuple[AlertKey, ...] = ()
    first_pass: bool = False
    corrupt: bool = False
    recovered: bool = False
    clock_repairs: tuple[RepairKey, ...] = ()
    account_repairs: tuple[AccountRepairKey, ...] = ()
    wedge_repairs: tuple[WedgeRepairKey, ...] = ()
    wifi_report: bool = False
    wifi_report_alone: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DueParts:
    """What was due besides alerts, so a part no notifier carries can be settled at once.

    Alerts are not here: the policy never makes due a kind no notifier carries.

    Attributes:
        recoveries: The due recoveries.
        first_pass: The first-pass summary was due.
        corrupt: A corrupt notice was due: the state file's, the Wi-Fi sample database's, or both.
        recovered: "Passes complete again" was due.
        clock_repairs: The owed clock repair reports, by attempt.
        account_repairs: The owed account repair reports, by repair.
        wedge_repairs: The owed wedge repair reports, by press.
        wifi_report: The daily Wi-Fi report was due.
    """

    recoveries: frozenset[AlertKey] = frozenset()
    first_pass: bool = False
    corrupt: bool = False
    recovered: bool = False
    clock_repairs: frozenset[RepairKey] = frozenset()
    account_repairs: frozenset[AccountRepairKey] = frozenset()
    wedge_repairs: frozenset[WedgeRepairKey] = frozenset()
    wifi_report: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Settled:
    """What a delivery settled, part by part.

    Attributes:
        alerts: Alerts one notifier that carried them took.
        recoveries: Recoveries one carrier took, and those no notifier carries.
        first_pass: The first-pass summary is settled.
        corrupt: The corrupt notices are settled, the state file's and the Wi-Fi sample database's.
        recovered: "Passes complete again" is settled.
        clock_repairs: Clock repair reports one carrier took, and those no notifier carries.
        account_repairs: Account repair reports one carrier took, and those no notifier carries.
        wedge_repairs: Wedge repair reports one carrier took, and those no notifier carries.
        complete: Every part that was sent reached at least one notifier.
        wifi_report: The daily Wi-Fi report is settled.
    """

    alerts: frozenset[AlertKey]
    recoveries: frozenset[AlertKey]
    first_pass: bool
    corrupt: bool
    recovered: bool
    clock_repairs: frozenset[RepairKey]
    account_repairs: frozenset[AccountRepairKey]
    complete: bool
    wedge_repairs: frozenset[WedgeRepairKey] = frozenset()
    wifi_report: bool = False

    @property
    def anything(self) -> bool:
        """Whether any part was settled, which is what makes a record worth writing.

        ``complete`` is not a part: it says the parts that were sent all arrived.

        Returns:
            ``True`` when at least one alert, recovery, first-pass summary, corrupt notice,
            "passes complete again", repair report or Wi-Fi report is settled.
        """
        return bool(
            self.alerts
            or self.recoveries
            or self.first_pass
            or self.corrupt
            or self.recovered
            or self.clock_repairs
            or self.account_repairs
            or self.wedge_repairs
            or self.wifi_report
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RepairReports:
    """Every repair report owed after a pass.

    Attributes:
        clock: The owed clock repair reports.
        account: The owed account repair reports.
        wedge: The owed wedge repair reports.
    """

    clock: tuple[ClockReport, ...] = ()
    account: tuple[AccountReport, ...] = ()
    wedge: tuple[WedgeReport, ...] = ()


def route_digest(
    switches: NotifierSwitches, *, folded: Folded, context: DigestContext, first_pass: Mapping[str, Baseline] | None
) -> Routed:
    """One notifier's digest: :func:`compose_digest` over only the parts it carries.

    Args:
        switches: The notifier's switches.
        folded: The pass as the alert policy folded it.
        context: Site, accounts, time zone and any service version change.
        first_pass: The last-known-goods while the first-pass summary is due, else ``None``.

    Returns:
        The message (``None`` when it carries nothing due) and the parts in it.
    """
    alerts = tuple(key for key in folded.alerts if switches.carries_alert(key.kind))
    recoveries = tuple(key for key in folded.recoveries if switches.carries_recovery(key.kind))
    summary = first_pass if switches.carries(MessagePart.BASELINE_SUMMARY) else None
    message = compose_digest(replace(folded, alerts=alerts, recoveries=recoveries), context, first_pass=summary)
    return Routed(message=message, alerts=alerts, recoveries=recoveries, first_pass=summary is not None)


def route_start(switches: NotifierSwitches, *, start: Start, outage_s: int, site: str, tz: tzinfo | None) -> Routed:
    """One notifier's start message: the gap where ``start`` is sent, the corrupt notices where they are carried.

    Args:
        switches: The notifier's switches.
        start: What this start knows about the time before it.
        outage_s: Seconds without a completed pass after which the start tells of an outage.
        site: The site's name.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The message (``None`` when the notifier carries neither) and whether it reports the corrupt
        notices (the state file's, the database's, or both).
    """
    owed = start.damage
    corrupt = owed.troubled and switches.carries(MessagePart.CORRUPT_STATE)
    if switches.sends(MessagePart.START, trouble=start.troubled(outage_s=outage_s)):
        return Routed(message=compose_start(start, site=site, tz=tz, report_corrupt=corrupt), corrupt=corrupt)
    if corrupt:
        return Routed(message=with_self_notes(None, notes=owed, site=site, tz=tz), corrupt=True)
    return Routed(message=None)


def with_routed_notes(
    routed: Routed, *, switches: NotifierSwitches, notes: SelfNotes, site: str, tz: tzinfo | None
) -> Routed:
    """``routed`` with the notes this notifier carries put ahead of its digest (:func:`with_self_notes`).

    Args:
        routed: The notifier's digest.
        switches: The notifier's switches.
        notes: Everything owed about the watchdog itself.
        site: The site's name.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The notifier's message with its notes, and which notes it carries.
    """
    carried = switches.carries(MessagePart.CORRUPT_STATE)
    recovered = notes.recovered and switches.carries_recovered_note()
    kept = SelfNotes(
        corrupt=notes.corrupt if carried else None,
        recovered=recovered,
        failed_in_a_row=notes.failed_in_a_row,
        db_corrupt=notes.db_corrupt if carried else None,
        settings_corrupt=notes.settings_corrupt if carried else None,
    )
    message = with_self_notes(routed.message, notes=kept, site=site, tz=tz)
    return replace(routed, message=message, corrupt=kept.troubled, recovered=recovered)


def with_routed_repairs(
    routed: Routed, *, switches: NotifierSwitches, reports: RepairReports, site: str, tz: tzinfo | None
) -> Routed:
    """``routed`` with the repair reports after its digest, where this notifier carries ``repairs``.

    The clock repair reports come first, then the account repair reports, then the wedge repair reports.

    Args:
        routed: The notifier's digest.
        switches: The notifier's switches.
        reports: Every owed report.
        site: The site's name.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The notifier's message with the reports it carries, and which repairs they are.
    """
    clock = switches.sent_repairs(reports.clock)
    account = switches.sent_repairs(reports.account)
    wedge = switches.sent_repairs(reports.wedge)
    message = with_clock_reports(routed.message, clock, site=site, tz=tz)
    # A digest says why account repair is latched off in its latch line; a report after it need not.
    message = with_account_reports(message, account, site=site, tz=tz, latch_said=routed.message is not None)
    message = with_wedge_reports(message, wedge, site=site, tz=tz)
    return replace(
        routed,
        message=message,
        clock_repairs=tuple(report.key for report in clock),
        account_repairs=tuple(report.key for report in account),
        wedge_repairs=tuple(report.key for report in wedge),
    )


def with_routed_wifi_report(
    routed: Routed, *, switches: NotifierSwitches, report: WifiReport | ReportNotMade | None, settled: date | None
) -> Routed:
    """``routed`` with the daily Wi-Fi report after everything else, where this notifier carries it.

    Args:
        routed: The notifier's message so far.
        switches: The notifier's switches.
        report: The report owed, or why it could not be made; ``None`` when neither is to be told.
        settled: The last day settled before it; the days since then decide whether it tells of trouble.

    Returns:
        The notifier's message, and whether the report is in it.
    """
    if report is None or not switches.sends_wifi_report(report, settled=settled):
        return routed
    return replace(
        routed,
        message=with_wifi_report(routed.message, report),
        wifi_report=True,
        wifi_report_alone=routed.message is None,
    )


def settle(
    routed: Mapping[str, Routed],
    *,
    taken: Collection[str],
    due: DueParts,
    held: Collection[str] = (),
) -> Settled:
    """What a delivery settled: a part one carrier took, or a due part no notifier carries.

    Args:
        routed: Each notifier's message and parts; a ``None`` message was not sent.
        taken: The notifiers that took their message, for all or some of their recipients.
        due: What was due besides alerts.
        held: The notifiers whose message the hourly floor held back: what they carry stays owed,
            and it was not sent, so it does not make the delivery incomplete.

    Returns:
        The settled parts, and whether every part that was sent reached a notifier.
    """
    carrying = {name: r for name, r in routed.items() if r.message is not None}
    sides = _Sides(
        sent=tuple(r for name, r in carrying.items() if name not in held),
        took=tuple(r for name, r in carrying.items() if name in taken and name not in held),
        held=tuple(r for name, r in carrying.items() if name in held),
    )
    # Alerts are never due without a carrier: what settles them is what one carrier took.
    alerts = sides.keys(lambda r: r.alerts, due=frozenset())
    recoveries = sides.keys(lambda r: r.recoveries, due=due.recoveries)
    clock_repairs = sides.keys(lambda r: r.clock_repairs, due=due.clock_repairs)
    account_repairs = sides.keys(lambda r: r.account_repairs, due=due.account_repairs)
    wedge_repairs = sides.keys(lambda r: r.wedge_repairs, due=due.wedge_repairs)
    first_pass = sides.part(lambda r: r.first_pass, was_due=due.first_pass)
    corrupt = sides.part(lambda r: r.corrupt, was_due=due.corrupt)
    recovered = sides.part(lambda r: r.recovered, was_due=due.recovered)
    wifi_report = sides.part(lambda r: r.wifi_report, was_due=due.wifi_report)
    keyed = (alerts, recoveries, clock_repairs, account_repairs, wedge_repairs)
    single = (first_pass, corrupt, recovered, wifi_report)
    return Settled(
        alerts=alerts.settled,
        recoveries=recoveries.settled,
        first_pass=first_pass.settled,
        corrupt=corrupt.settled,
        recovered=recovered.settled,
        clock_repairs=clock_repairs.settled,
        account_repairs=account_repairs.settled,
        complete=all(part.reached for part in (*keyed, *single)),
        wedge_repairs=wedge_repairs.settled,
        wifi_report=wifi_report.settled,
    )


class _Part(NamedTuple):
    settled: bool  # a carrier took it, or it was due and nobody carried it
    reached: bool  # it was not sent, or a carrier took it


@dataclass(frozen=True, slots=True)
class _Keys[K]:
    settled: frozenset[K]  # what a carrier took, and what was due that nobody carried
    reached: bool  # every key that was sent was taken by a carrier


@dataclass(frozen=True, slots=True)
class _Sides:
    sent: tuple[Routed, ...]
    took: tuple[Routed, ...]
    held: tuple[Routed, ...] = ()

    def part(self, has: Callable[[Routed], bool], *, was_due: bool) -> _Part:
        sent = any(has(r) for r in self.sent)
        carried = sent or any(has(r) for r in self.held)
        delivered = any(has(r) for r in self.took)
        return _Part(settled=delivered or (was_due and not carried), reached=delivered or not sent)

    def keys[K](self, get: Callable[[Routed], Iterable[K]], *, due: frozenset[K]) -> _Keys[K]:
        # The keyed analogue of part(): per key, the same rule.
        took = frozenset(key for r in self.took for key in get(r))
        sent = frozenset(key for r in self.sent for key in get(r))
        carried = sent | frozenset(key for r in self.held for key in get(r))
        return _Keys(settled=took | (due - carried), reached=sent <= took)
