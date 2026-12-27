"""Last-known-good: what only a remembered healthy speaker reveals, and when to take a new one.

:mod:`.classify` compares a speaker with the service's copy of its presets, so it sees a button
the speaker lost while the service still holds it, and one the service lost while the speaker
holds it. It cannot see a button BOTH lost: the two sides agree. A speaker's last-known-good
(:class:`.Baseline`) remembers the button was there. It also tells a lost or changed account
binding from one that was never set, and it is why a speaker the service stopped listing is still
watched: every speaker with a last-known-good is expected.

A speaker's last-known-good is replaced only by a reading that is complete and clean: it answered,
its radio source is READY, it is not wedged, the service's copy was read, it is known by its own
id, and the pass raised nothing about it that reaches the owner. A change both sides agree on (a
station swapped in the player) therefore becomes the new last-known-good silently. A speaker that
reports no account (firmware 20) gets one too, so it stays watched once the service drops it; its
last-known-good then judges neither the account binding nor lost buttons, since the service's copy
it was read against is the shared 'default' one.
"""

from __future__ import annotations

from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING

from .findings import Finding, FindingKind
from .readings import RowVerdict, ServiceStatus
from .watch import AlertKey, Baseline

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from .readings import DeviceListing, DeviceRef, SiteReading, SpeakerReading

__all__ = [
    "ACCOUNT_ENDING_CHARS",
    "Incomplete",
    "account_ending_width",
    "baseline_findings",
    "incomplete",
    "is_unlisted",
    "lost_on_both_sides",
    "merge_findings",
    "promote",
    "shortened_account",
    "shortened_among",
    "taken_from",
]

#: The fewest last characters of an account id shown, unless ``alerts.account_ending_chars`` says
#: otherwise: the one default the settings and every record carrying a width of its own take.
ACCOUNT_ENDING_CHARS = 4


class Incomplete(StrEnum):
    """Why a reading cannot be taken as a last-known-good; the value says it to a person.

    Checked in this order, so a reading is named by the first reason that holds.
    """

    DID_NOT_ANSWER = "did not answer"
    RADIO_NOT_READY = "its radio source is not READY"
    WEDGED = "it is wedged"
    NO_STORED_COPY = "the service's copy of its presets was not read"
    NO_OWN_ID = "it is known only by its address"


def incomplete(reading: SpeakerReading) -> Incomplete | None:
    """Why ``reading`` cannot be taken as a last-known-good; ``None`` when it is complete.

    A complete reading answered, its radio source is READY, it is not wedged, the service's copy
    of its presets was read, and it is known by its own id (never by an address, decision 15).
    :func:`promote` and ``accept`` both take a last-known-good only from a complete reading.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading
        >>> incomplete(SpeakerReading(DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"), reachable=False)).value
        'did not answer'
    """
    if not reading.reachable or reading.info is None:
        return Incomplete.DID_NOT_ANSWER
    if not reading.radio_ready:
        return Incomplete.RADIO_NOT_READY
    if reading.wedged:
        return Incomplete.WEDGED
    if reading.stored_rows is None:
        return Incomplete.NO_STORED_COPY
    if reading.device.device_id == reading.device.ip:
        return Incomplete.NO_OWN_ID
    return None


def taken_from(reading: SpeakerReading, *, now: int) -> Baseline:
    """The last-known-good a complete reading gives, named as the speaker calls itself now.

    Args:
        reading: A resolved, complete reading (:func:`incomplete` answers ``None``).
        now: Epoch seconds it is taken at.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerInfo, SpeakerReading
        >>> one = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> info = SpeakerInfo(one.device_id, "Kitchen", "1000001", "")
        >>> taken_from(SpeakerReading(one, reachable=True, info=info), now=60).device.name
        'Kitchen'
    """
    info = reading.info
    name = info.name if info is not None and info.name else reading.device.name
    account = info.account if info is not None else ""
    return Baseline(replace(reading.device, name=name), account, reading.presets, now)


def baseline_findings(
    site: SiteReading, baselines: Mapping[str, Baseline], *, listing: DeviceListing, account_ending_chars: int
) -> tuple[Finding, ...]:
    """What each speaker's last-known-good reveals about this pass.

    Args:
        site: One pass's reading.
        baselines: Each speaker's last-known-good, by device id.
        listing: The service's device list this pass; only consulted when the service is up,
            since otherwise the list was not read.
        account_ending_chars: The fewest last characters of an account id a changed or lost
            binding shows; more when the old and the new account end alike
            (``alerts.account_ending_chars``).

    Returns:
        ``short`` for buttons gone from the speaker AND the service's copy; ``fell-off`` for an
        account binding lost or changed, and for a speaker the device list no longer holds.

    A speaker is listed when the list names its id, or when it answered at an address the list
    holds without an id. When it did not answer and the list holds its last address without an
    id, nobody can tell whether that entry is this speaker, so nothing is claimed unless another
    box identified itself there.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import (
        ...     DeviceListing, DeviceRef, ServiceReading, SiteReading, SpeakerReading)
        >>> one = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> known = {one.device_id: Baseline(one, "1000001", (), taken_at=0)}
        >>> site = SiteReading(ServiceReading(ServiceStatus.UP), (SpeakerReading(one, reachable=False),))
        >>> [f.detail for f in baseline_findings(site, known, listing=DeviceListing(()), account_ending_chars=4)]
        ["no longer in the service's device list"]
    """
    readings = tuple(r.resolved() for r in site.speakers)
    found: list[Finding] = []
    for device_id, baseline in sorted(baselines.items()):
        own = [r for r in readings if r.device.device_id == device_id]
        name = next((r.info.name for r in own if r.info is not None and r.info.name), baseline.device.name)
        if site.service.status is ServiceStatus.UP and is_unlisted(baseline.device, listing, readings):
            unlisted = "no longer in the service's device list"
            found.append(Finding(FindingKind.FELL_OFF, device_id, name, unlisted, accept_may_fix=True))
        for reading in own:
            found.extend(_against(reading, baseline, account_ending_chars=account_ending_chars))
    return tuple(found)


def merge_findings(findings: Iterable[Finding]) -> tuple[Finding, ...]:
    """One finding per alert key, in first-seen order, naming every distinct detail.

    ``accept`` may settle the merged finding when it may settle any of its parts.

    Examples:
        >>> a = Finding(FindingKind.SHORT, "F0F000000001", "Speaker 1", "button(s) 2 missing")
        >>> b = Finding(FindingKind.SHORT, "F0F000000001", "Speaker 1", "button(s) 3 gone")
        >>> merge_findings([a, b, a])[0].detail
        'button(s) 2 missing; button(s) 3 gone'
    """
    first: dict[AlertKey, Finding] = {}
    details: dict[AlertKey, list[str]] = {}
    settles: set[AlertKey] = set()
    for finding in findings:
        key = AlertKey.of(finding)
        first.setdefault(key, finding)
        if finding.accept_may_fix:
            settles.add(key)
        # Compared whole, never split on the separator: a detail may contain it itself.
        if finding.detail not in details.setdefault(key, []):
            details[key].append(finding.detail)
    return tuple(
        replace(finding, detail="; ".join(details[key]), accept_may_fix=key in settles)
        for key, finding in first.items()
    )


def promote(
    baselines: Mapping[str, Baseline], site: SiteReading, findings: Iterable[Finding], *, now: int
) -> Mapping[str, Baseline]:
    """Take a new last-known-good from every complete, clean reading; keep the rest.

    Args:
        baselines: Each speaker's last-known-good, by device id.
        site: One pass's reading.
        findings: Everything the pass found; a speaker with a finding that reaches the owner is
            not promoted, while an expected ``unregistered`` does not hold it back.
        now: Epoch seconds of the pass.

    Returns:
        The last-known-goods after the pass.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import (
        ...     DeviceRef, ServiceReading, SiteReading, SpeakerInfo, SpeakerReading)
        >>> one = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> info = SpeakerInfo(one.device_id, "Kitchen", "1000001", "")
        >>> clean = SpeakerReading(one, reachable=True, info=info, radio_ready=True, stored_rows=())
        >>> taken = promote({}, SiteReading(ServiceReading(ServiceStatus.UP), (clean,)), (), now=100)
        >>> taken[one.device_id].device.name, taken[one.device_id].taken_at
        ('Kitchen', 100)
    """
    # A weak Wi-Fi link says nothing about what the speaker holds.
    raised = {f.subject for f in findings if f.kind.alerts and f.kind is not FindingKind.WIFI_LINK}
    promoted = dict(baselines)
    for reading in (r.resolved() for r in site.speakers):
        if reading.device.device_id in raised or incomplete(reading) is not None:
            continue
        promoted[reading.device.device_id] = taken_from(reading, now=now)
    return promoted


def is_unlisted(device: DeviceRef, listing: DeviceListing, readings: tuple[SpeakerReading, ...]) -> bool:
    """Whether the device list no longer holds a speaker with a last-known-good.

    Only meaningful while the service is up (otherwise the list was not read). See
    :func:`baseline_findings` for how an entry named only by its address counts.

    Args:
        device: The speaker as its last-known-good recorded it.
        listing: The service's device list this pass.
        readings: This pass's readings, resolved.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceListing, DeviceRef
        >>> is_unlisted(DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"), DeviceListing(()), ())
        True
    """
    # The client keys every entry by its address, so an address in the list says nothing about
    # WHOSE it is: only an entry without an id stands for whoever answers there.
    if any(entry.device_id == device.device_id for entry in listing.devices):
        return False
    by_address = {entry.ip for entry in listing.devices if entry.device_id == entry.ip}
    answered = [r.device.ip for r in readings if r.info is not None and r.device.device_id == device.device_id]
    if answered:
        return not by_address.intersection(answered)
    return device.ip not in by_address or any(
        r.info is not None and r.device.ip == device.ip and r.device.device_id != device.ip for r in readings
    )


def _against(reading: SpeakerReading, baseline: Baseline, *, account_ending_chars: int) -> list[Finding]:
    info = reading.info
    # As in classify: nothing about a speaker's stored state is judged while its radio source
    # mounts or it is wedged, and observe does not clear a fell-off from such a reading either.
    if not reading.reachable or info is None or not reading.radio_ready or reading.wedged:
        return []
    found: list[Finding] = []
    if baseline.account and info.account != baseline.account:
        width = account_ending_width((baseline.account, info.account), shortest=account_ending_chars)
        was = shortened_account(baseline.account, width=width)
        detail = (
            f"account binding changed (was {was}, now {shortened_account(info.account, width=width)})"
            if info.account
            else f"account binding lost (was {was})"
        )
        found.append(_about(reading, FindingKind.FELL_OFF, detail))
    lost = lost_on_both_sides(reading, baseline)
    if lost:
        detail = f"button(s) {', '.join(map(str, lost))} gone from the speaker and the service since last-known-good"
        found.append(_about(reading, FindingKind.SHORT, detail))
    return found


def lost_on_both_sides(reading: SpeakerReading, baseline: Baseline) -> tuple[int, ...]:
    """The buttons ``baseline`` holds that ``reading`` holds neither on the speaker nor as an OK copy row.

    Args:
        reading: The speaker as a pass read it.
        baseline: Its last-known-good.

    Returns:
        The buttons, in order; none when the speaker reports no account or its copy was not read.
    """
    info = reading.info
    # Without an account the service's copy is 'default', not this speaker's: no claim about it.
    if info is None or not info.account or reading.stored_rows is None:
        return ()
    # A service row that cannot recall its button (empty content) does not hold it. Such a button
    # is then reported twice, on purpose: the stored-copy comparison says the row and the speaker
    # disagree, and this says nothing recalls the button any more, which the other cannot.
    held = {p.slot for p in reading.presets} | {r.slot for r in reading.stored_rows if r.verdict is RowVerdict.OK}
    return tuple(sorted({p.slot for p in baseline.presets} - held))


def _about(reading: SpeakerReading, kind: FindingKind, detail: str) -> Finding:
    # Named as the speaker calls itself now: the name in its last-known-good may be stale.
    name = reading.info.name if reading.info is not None and reading.info.name else reading.device.name
    return Finding(kind, reading.device.device_id, name, detail, accept_may_fix=True)


def account_ending_width(accounts: Iterable[str | None], *, shortest: int) -> int:
    """How many last characters of each account id tell these accounts apart.

    A few characters tell accounts apart without showing them; accounts ending alike get the
    shortest longer ending that tells them apart, up to the whole id. Empty and unknown accounts
    are left out.

    Args:
        accounts: The account ids shown side by side.
        shortest: The fewest characters shown (``alerts.account_ending_chars``).

    Returns:
        The number of last characters to show of each.

    Examples:
        >>> account_ending_width(["1000001", "1000002"], shortest=4)
        4
        >>> account_ending_width(["1000001", "2000001"], shortest=4)
        7
    """
    distinct = {account for account in accounts if account}
    width = shortest
    longest = max((len(account) for account in distinct), default=width)
    while width < longest and len({account[-width:] for account in distinct}) < len(distinct):
        width += 1
    return width


def shortened_account(account: str, *, width: int) -> str:
    """An account id as messages and the command output show it: its last ``width`` characters.

    Messages may go to a public ntfy topic; the owner needs to tell accounts apart, not read them
    (decision 13). :func:`account_ending_width` picks a width that does.

    Examples:
        >>> shortened_account("1000001", width=4)
        '...0001'
    """
    return f"...{account[-width:]}"


def shortened_among(account: str, *, among: Iterable[str | None], shortest: int) -> str:
    """``account`` as shown beside ``among``: by the ending that tells them all apart.

    Args:
        account: The account id shown.
        among: The account ids shown beside it; empty and unknown ones are left out.
        shortest: The fewest characters shown (``alerts.account_ending_chars``).

    Returns:
        Its ending (:func:`shortened_account`).

    Examples:
        >>> shortened_among("1000001", among=["2000001", None], shortest=4)
        '...1000001'
        >>> shortened_among("1000001", among=[], shortest=4)
        '...0001'
    """
    return shortened_account(account, width=account_ending_width((account, *among), shortest=shortest))
