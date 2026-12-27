"""The digest: everything one pass made due, as ONE message an owner can act on.

One deliberate delete in the player makes every speaker of an account short at once, so a pass
sends a single message, grouped by account, that names each fix once per group, says how long
each fault has stood, and hints at ``accept`` when the change may have been the owner's own. The
message may go to a public ntfy topic, so an account is shown only by its last few characters
(``alerts.account_ending_chars``, 4 by default).

Groups come in a fixed order: the site first (a service fault may explain every speaker fault
below it), then each account, then speakers whose account is not known. Within a group, alerts
come by kind, then subject, so the same pass always reads the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from itertools import groupby
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .baseline import account_ending_width
from .mail_document import (
    AlertGroup,
    Alerts,
    Document,
    Fault,
    FirstPassSummary,
    Note,
    Recovery,
    Summary,
    Taken,
    TakenGroup,
)
from .mail_text import render_text
from .message_part import MessagePart
from .text import Clipped, plural, strip_control_characters

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import tzinfo

    from .mail_document import Block
    from .policy import Folded
    from .watch import AlertKey, Baseline, KeyState

__all__ = [
    "FIELD_LIMIT",
    "TOOL",
    "DigestContext",
    "Message",
    "VersionChange",
    "clean_field",
    "compose_digest",
    "shown_at",
    "shown_not_before",
]

#: The watchdog's name, as every message's subject starts after the site: ``[site] soundtouch-watchdog: ...``.
TOOL: Final = "soundtouch-watchdog"

_ACCEPT_HINT = "If a change above was deliberate, run `soundtouch-watchdog accept` to make it the new last-known-good."
#: The most characters :func:`clean_field` keeps of one field: a speaker's or the service's text
#: must not swamp the message (ntfy turns a body over 4 KiB into an attachment).
FIELD_LIMIT = 300

# A group sorts by (rank, account): the site first, then accounts by id, then speakers that
# report no account, then speakers whose account is not known.
_Group = tuple[int, str]
_SITE_GROUP: _Group = (0, "")
_NO_ACCOUNT_GROUP: _Group = (2, "")
_UNKNOWN_GROUP: _Group = (3, "")


@dataclass(frozen=True, slots=True)
class Message:
    """One message for the notifiers.

    Attributes:
        subject: One line naming the site and what the message holds.
        body: The text, plain, one fault per line.
        urgent: Something needs the owner; a recovery or a summary alone does not.
        document: The message as structure, which the body is the plain text of
            (:func:`~.mail_text.render_text`); a notifier that sends HTML renders it from this.
            ``None`` for a message built from text alone, which is sent as text alone.
    """

    subject: str
    body: str
    urgent: bool
    document: Document | None = None

    def followed_by(self, other: Message, *, subject: str, urgent: bool) -> Message:
        """This message with ``other`` after it, one blank line between, under ``subject``.

        Args:
            other: The message whose text follows.
            subject: The combined message's subject.
            urgent: Whether the combined message is urgent.

        Returns:
            One message. Its document holds both documents' blocks, and its body is that
            document's text; when either has no document, the bodies are joined as text and the
            combined message has none, so it is sent as text alone.

        Examples:
            >>> both = Message(subject="a", body="x", urgent=False).followed_by(
            ...     Message(subject="b", body="y", urgent=True), subject="a; b", urgent=True
            ... )
            >>> both.body.splitlines(), both.document is None
            (['x', '', 'y'], True)
        """
        if self.document is None or other.document is None:
            return Message(subject=subject, body=f"{self.body}\n\n{other.body}", urgent=urgent)
        document = self.document.followed_by(other.document, title=subject)
        return Message(subject=subject, body=render_text(document), urgent=urgent, document=document)


@dataclass(frozen=True, slots=True)
class VersionChange:
    """The AfterTouch service's latest version change, kept until a later one replaces it.

    Attributes:
        old: The version before the change.
        new: The version after it.
        at: Epoch seconds of the first pass that saw the new version.
    """

    old: str
    new: str
    at: int


#: No due alert has a repair note.
_NO_NOTES: Mapping[AlertKey, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class DigestContext:
    """What the digest needs besides the fold.

    Attributes:
        site: The site's name, shown in every subject.
        accounts: Every expected speaker's account, by resolved device id (the keys
            ``first_pass`` uses); ``""`` for a speaker that reports none, ``None`` for one whose
            account nothing has said (it never answered and has no last-known-good). Such a
            speaker, and one missing here, is grouped as "Account not known". The first-pass
            summary counts and names every speaker here.
        account_ending_chars: The fewest last characters of an account id a group label shows;
            more when two accounts end alike (``alerts.account_ending_chars``).
        tz: The zone times are shown in; ``None`` for the host's own, its daylight-saving rules
            applied to each time.
        version_change: The service's latest version change; ``None`` when none is known. It is
            said when a due alert's fault began at or after it, which it may explain.
        repair_notes: What account repair says about a due alert's fault, by key: the outcome of
            its account's repair that did not put it right (did not hold, spread, interrupted)
            or whose held alert this pass released (whatever it came to), a refusal that will
            stand until a person acts, or that repair is latched off (:func:`~.account_report.repair_notes`).
        repair_latch: The line saying account repair is latched off for the site; empty while it
            is on. Every message the pass sends carries it; it alone sends nothing.
        ending_width: The number of last characters every account in the message is shown by,
            when the caller already chose one: a watched pass sizes it over every account it
            names (its repair records and views included), so the group labels match its repair
            reports, notes and latch line. ``None`` sizes it here over ``accounts`` and the
            first-pass summary, from ``account_ending_chars``.
    """

    site: str
    accounts: Mapping[str, str | None]
    account_ending_chars: int
    tz: tzinfo | None = None
    version_change: VersionChange | None = None
    repair_notes: Mapping[AlertKey, str] = field(default_factory=lambda: _NO_NOTES)
    repair_latch: str = ""
    ending_width: int | None = None


def compose_digest(
    folded: Folded, context: DigestContext, *, first_pass: Mapping[str, Baseline] | None = None
) -> Message | None:
    """Compose the message for one pass, or ``None`` when it has nothing to say.

    Every field a speaker or the service reported is stripped of control characters and bounded
    before it joins a line, so none of it can forge a line of its own.

    Args:
        folded: The pass as the alert policy folded it; its due alerts and recoveries are told.
        context: Site, accounts, time zone and any service version change.
        first_pass: While the first-pass summary is due, every last-known-good taken so far,
            by device id, so an install that starts broken is visible; ``None`` otherwise. The
            summary says how many speakers are watched (every expected one) and names each that
            has none yet.

    Returns:
        The message, or ``None`` when nothing is due and no summary is. A version
        change alone sends nothing: it only explains faults that come with it.

    Examples:
        >>> from soundtouch_watchdog.domain.policy import Folded
        >>> quiet = Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None)
        >>> compose_digest(quiet, DigestContext(site="home", accounts={}, account_ending_chars=4)) is None
        True
    """
    alerts, recoveries = sorted(folded.alerts), sorted(folded.recoveries)
    if not alerts and not recoveries and first_pass is None:
        return None
    width = _ending_width(context, first_pass)
    blocks: list[Block] = [*_version_note(context, [folded.keys[k] for k in alerts])]
    if alerts or recoveries:
        blocks.append(Alerts(_groups(alerts, recoveries, folded.keys, context, width)))
    if any(folded.keys[key].accept_may_fix for key in alerts):
        blocks.append(Note((_ACCEPT_HINT,)))
    if first_pass is not None:
        blocks.append(_first_pass_summary(first_pass, folded, context, width))
    if context.repair_latch:
        blocks.append(Note((context.repair_latch,)))
    watching = None if first_pass is None else len(context.accounts.keys() | first_pass.keys())
    subject = _subject(context.site, alerts=len(alerts), recoveries=len(recoveries), watching=watching)
    document = Document(
        title=subject,
        summary=Summary(site=context.site, alerts=len(alerts), recoveries=len(recoveries), watching=watching),
        blocks=tuple(blocks),
        parts=_parts(alerts=alerts, recoveries=recoveries, first_pass=first_pass is not None),
    )
    return Message(subject=subject, body=render_text(document), urgent=bool(alerts), document=document)


def _ending_width(context: DigestContext, first_pass: Mapping[str, Baseline] | None) -> int:
    if context.ending_width is not None:
        return context.ending_width
    accounts = [*context.accounts.values(), *(b.account for b in (first_pass or {}).values())]
    return account_ending_width(accounts, shortest=context.account_ending_chars)


def _version_note(context: DigestContext, due: Sequence[KeyState]) -> list[Note]:
    change = context.version_change
    if change is None or not any(state.first_seen_at >= change.at for state in due):
        return []
    old, new, when = clean_field(change.old), clean_field(change.new), shown_at(change.at, context.tz)
    line = f"The AfterTouch service changed from {old} to {new} at {when}; faults that began since may come from it."
    return [Note((line,))]


def _groups(
    alerts: Sequence[AlertKey],
    recoveries: Sequence[AlertKey],
    states: Mapping[AlertKey, KeyState],
    context: DigestContext,
    width: int,
) -> tuple[AlertGroup, ...]:
    # The keys arrive sorted by kind, then subject, and keep that order inside each group.
    return tuple(
        AlertGroup(
            label=_label(group, width),
            faults=tuple(_fault(k, states[k], context) for k in alerts if _key_group(k, context) == group),
            recoveries=tuple(
                _recovery(k, states[k], context.tz) for k in recoveries if _key_group(k, context) == group
            ),
        )
        for group in sorted({_key_group(key, context) for key in (*alerts, *recoveries)})
    )


def _fault(key: AlertKey, state: KeyState, context: DigestContext) -> Fault:
    return Fault(
        subject=key.subject,
        name=clean_field(state.subject_name),
        kind=key.kind,
        detail=clean_field(state.detail),
        since=shown_at(state.first_seen_at, context.tz),
        streak=state.streak,
        repair_note=clean_field(context.repair_notes.get(key, "")),
    )


def _recovery(key: AlertKey, state: KeyState, tz: tzinfo | None) -> Recovery:
    at = None if state.cleared_at is None else shown_at(state.cleared_at, tz)
    return Recovery(subject=key.subject, name=clean_field(state.subject_name), kind=key.kind, at=at)


def _first_pass_summary(
    first_pass: Mapping[str, Baseline], folded: Folded, context: DigestContext, width: int
) -> FirstPassSummary:
    taken = sorted(first_pass.values(), key=lambda b: (_account_group(b.account), b.device.device_id))
    groups = tuple(
        TakenGroup(
            label=_label(group, width),
            speakers=tuple(Taken(name=clean_field(b.device.name), presets=len(b.presets)) for b in baselines),
        )
        for group, baselines in groupby(taken, key=lambda b: _account_group(b.account))
    )
    names = _latest_names(folded.keys)
    missing = sorted(context.accounts.keys() - first_pass.keys())
    return FirstPassSummary(
        groups=groups, missing=tuple(clean_field(names.get(device_id, device_id)) for device_id in missing)
    )


def _parts(*, alerts: Sequence[AlertKey], recoveries: Sequence[AlertKey], first_pass: bool) -> frozenset[MessagePart]:
    held = ((MessagePart.ALERTS, bool(alerts)), (MessagePart.RECOVERIES, bool(recoveries)))
    return frozenset(part for part, present in (*held, (MessagePart.BASELINE_SUMMARY, first_pass)) if present)


def _latest_names(states: Mapping[AlertKey, KeyState]) -> dict[str, str]:
    # A speaker held back has no baseline to name it; a fault on it may still carry its name.
    # Several keys may name one speaker, from different passes: the latest reading's name wins.
    names: dict[str, str] = {}
    for key, state in sorted(states.items(), key=lambda item: (item[1].last_seen_at, item[0])):
        names[key.subject] = state.subject_name
    return names


def _subject(site: str, *, alerts: int, recoveries: int, watching: int | None) -> str:
    due = [plural(alerts, "alert")] if alerts else []
    if recoveries:
        due.append(f"{recoveries} recovered")
    parts = [", ".join(due)] if due else []
    if watching is not None:
        parts.append(f"watching {plural(watching, 'speaker')}")
    return f"[{site}] {TOOL}: {'; '.join(parts)}"


def _key_group(key: AlertKey, context: DigestContext) -> _Group:
    if not key.names_a_speaker:
        return _SITE_GROUP
    return _account_group(context.accounts.get(key.subject))


def _account_group(account: str | None) -> _Group:
    if account is None:
        return _UNKNOWN_GROUP
    return (1, account) if account else _NO_ACCOUNT_GROUP


def _label(group: _Group, width: int) -> str:
    if group == _SITE_GROUP:
        return "Site"
    if group == _NO_ACCOUNT_GROUP:
        return "No account (firmware 20)"
    if group == _UNKNOWN_GROUP:
        return "Account not known"
    return f"Account ...{clean_field(group[1][-width:])}"


def clean_field(text: str) -> str:
    """``text`` made safe to join a line: control characters stripped, bounded to one field's length.

    What had to be cut is a :class:`~.text.Clipped`, which another language is said from in full.

    Examples:
        >>> clean_field("Kitchen\\nFAKE: fine"), len(clean_field("x" * 1000))
        ('KitchenFAKE: fine', 300)
    """
    cleaned = strip_control_characters(text)
    return cleaned if len(cleaned) <= FIELD_LIMIT else Clipped(cleaned, FIELD_LIMIT)


def shown_at(epoch: int, tz: tzinfo | None) -> str:
    """``epoch`` as a message shows it, in ``tz`` or the host's own zone (``None``).

    Examples:
        >>> from datetime import timezone
        >>> shown_at(0, timezone.utc)
        '1970-01-01 00:00 UTC'
    """
    moment = datetime.fromtimestamp(epoch, tz=tz) if tz is not None else datetime.fromtimestamp(epoch).astimezone()
    return moment.strftime("%Y-%m-%d %H:%M %Z")


def shown_not_before(epoch: int, tz: tzinfo | None) -> str:
    """:func:`shown_at` of the first whole minute at or after ``epoch``, for a time nothing happens before.

    A message shows whole minutes, and the minute ``epoch`` lies in begins before it: shown, that
    minute would promise something up to 59 s too early.

    Examples:
        >>> from datetime import timezone
        >>> shown_not_before(60, timezone.utc), shown_not_before(61, timezone.utc)
        ('1970-01-01 00:01 UTC', '1970-01-01 00:02 UTC')
    """
    return shown_at(-(-epoch // 60) * 60, tz)
