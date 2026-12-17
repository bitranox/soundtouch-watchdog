"""Why the wedge repair did not press a speaker whose ``wedged`` alert goes out: one note per alert.

A speaker a press did not clear is held: the watchdog will not press it again, and its ``wedged``
alert keeps going out with a note naming the manual next step (restart it, then
``release-speaker``). A wedge record whose step sent no key keeps the speaker's window open
(``window_s``), so a speaker that flaps in and out of setup is read for a press once per window
rather than on every pass. While that window stands, the speaker's ``wedged`` alert carries a note
saying why it was not pressed and when it may be tried again: its last step read it not wedged, or
its press was never sent, or (in a dry run) a live repair would have pressed it. Notes are taken
afresh each pass, so one never outlives the record it names.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from .digest import shown_at
from .wedge_repair import WedgeResult, release_step, wedge_alert_key

if TYPE_CHECKING:
    from datetime import tzinfo

    from .account_repair import AccountRepairs
    from .watch import AlertKey
    from .wedge_repair import WedgePolicy, WedgeRecord

__all__ = ["wedge_notes"]

#: What each step that sent no key says, by its result; ``{at}`` is when the step ran.
_NO_KEY: Final = {
    WedgeResult.CLEARED: "not pressed: at {at} {detail}, so no key was sent",
    WedgeResult.PRESS_FAILED: "not pressed: the POWER press at {at} was not sent ({detail})",
}
_DRY_RUN: Final = "dry run: at {at} both reads read it wedged; a live repair would have pressed POWER"


def wedge_notes(repairs: AccountRepairs, *, now: int, policy: WedgePolicy, tz: tzinfo | None) -> dict[AlertKey, str]:
    """The note for each speaker's ``wedged`` alert while its hold, or a step that sent no key, keeps it unpressed.

    Args:
        repairs: The repairs as the pass leaves them.
        now: Epoch seconds of this pass.
        policy: The wedge repair's policy: nothing is noted while it is off.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The note by the speaker's ``wedged`` alert key, for each speaker that has one.

    Examples:
        >>> from .account_repair import AccountRepairs
        >>> from .wedge_repair import WedgePolicy, WedgeRecord
        >>> from datetime import UTC
        >>> cleared = WedgeRecord(
        ...     at=0, name="Speaker 1", account=None, result=WedgeResult.CLEARED,
        ...     detail="read 2 before the press did not read wedged",
        ... )
        >>> policy = WedgePolicy(enabled=True, dry_run=False, window_s=3600, settle_s=5)
        >>> repairs = AccountRepairs.empty().wedge_recorded("F0F000000001", cleared)
        >>> list(wedge_notes(repairs, now=60, policy=policy, tz=UTC).values())  # doctest: +NORMALIZE_WHITESPACE
        ['not pressed: at 1970-01-01 00:00 UTC read 2 before the press did not read wedged, so no key was sent;
          it may be read for a press again after 1970-01-01 01:00 UTC']
        >>> wedge_notes(repairs, now=3600, policy=policy, tz=UTC)
        {}
    """
    if not policy.enabled:
        return {}
    notes: dict[AlertKey, str] = {}
    for device_id, record in repairs.wedges.items():
        note = _note(device_id, record, now=now, policy=policy, tz=tz)
        if note:
            notes[wedge_alert_key(device_id)] = note
    return notes


def _note(device_id: str, record: WedgeRecord, *, now: int, policy: WedgePolicy, tz: tzinfo | None) -> str:
    if record.holds_speaker:
        at = shown_at(record.at, tz)
        return (
            f"held: its POWER press at {at} ended {record.result.value}, and the watchdog will not press it again "
            f"(POWER is a toggle); {release_step(device_id)}"
        )
    until = record.at + policy.window_s
    if until <= now:
        return ""
    if record.result is WedgeResult.DRY_RUN and policy.dry_run:
        said = _DRY_RUN
    elif record.result in _NO_KEY:
        said = _NO_KEY[record.result]
    else:
        return ""
    at = shown_at(record.at, tz)
    return f"{said.format(at=at, detail=record.detail)}; it may be read for a press again after {shown_at(until, tz)}"
