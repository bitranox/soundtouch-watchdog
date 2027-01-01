"""The wedge repair: one POWER press for a speaker stuck in setup, and what it did.

A wedged speaker answers ``/now_playing`` with ``SETUP`` or ``EVENT_IN_WRONG_STATE`` and plays
nothing until its state machine is moved on. The front-panel POWER key moves it on; it is a
toggle, so the repair presses only a speaker that read wedged twice, never a second time in one
window. The key is sent as the button sends it, a press and then its release. The firmware acts on
the press, so one whose release was never taken counts as a press.

What the speaker does with the key is read right after it (:func:`after_press`) and judged again by
the next regular pass old enough (:func:`judge_wedge`). A speaker the read right after the press
finds woken into playback, on its own station or in the house zone, or the judging pass finds so
when that read could not tell, was most likely not wedged in the way the reads said, and turns the
preset and POWER-press repairs off until a person resets it (:attr:`WedgeRecord.latches`). A press
that did not clear the speaker, judged still wedged or never read well enough to judge, holds that
one speaker against any further press until a person resets it (:attr:`WedgeRecord.holds_speaker`):
a second toggle on a box one press did not fix may switch it off, so such a case only alerts.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from .ahead_note import AheadNote, counted_from, said_since, said_when
from .findings import FindingKind
from .readings import RADIO_SOURCE
from .repair_types import Refusal, RefusalReason
from .watch import AlertKey

if TYPE_CHECKING:
    from .readings import SpeakerReading

__all__ = [
    "PRESSABLE_AGAIN",
    "STANDBY_SOURCE",
    "AfterPress",
    "PressAttempt",
    "PressFailure",
    "WedgePolicy",
    "WedgeRecord",
    "WedgeResult",
    "after_press",
    "judge_wedge",
    "release_step",
    "wedge_alert_key",
    "zone_device",
]

#: What a speaker released from its hold may again: its press's window still counts from the press.
PRESSABLE_AGAIN: Final = "it may be pressed again once that press's window ends"

#: The source a speaker that is switched off names: what a cleared wedge reads after its press.
STANDBY_SOURCE: Final = "STANDBY"


class PressFailure(StrEnum):
    """Why a POWER press did not succeed, told apart by what the speaker can have done with it."""

    NOT_SENT = "not-sent"
    """No connection was made for the press: nothing reached the speaker, so nothing was pressed."""
    REFUSED = "refused"
    """The speaker answered the press with a client error (4xx) and took no key."""
    NO_RELEASE = "no-release"
    """The press was taken but its release was not: the speaker acts on the press alone."""
    UNKNOWN = "unknown"
    """The press was sent, but no answer said it was taken: a timeout, a cut answer, a server error,
    or an answer neither 2xx nor 4xx."""


@dataclass(frozen=True, slots=True)
class PressAttempt:
    """One POWER press sent to a speaker, press and release, and whether both were taken.

    A success says only that the speaker took the key; what it did with it is read afterwards.

    Attributes:
        detail: One line: what was sent, or why the attempt failed.
        failure: Why it did not succeed; ``None`` when the press and its release were both taken.

    Examples:
        >>> PressAttempt("press and release taken").ok
        True
        >>> PressAttempt("POST /key: timed out", PressFailure.UNKNOWN).may_have_pressed
        True
        >>> PressAttempt("POST /key: connection refused", PressFailure.NOT_SENT).may_have_pressed
        False
    """

    detail: str
    failure: PressFailure | None = None

    @property
    def ok(self) -> bool:
        """The speaker took the press and its release."""
        return self.failure is None

    @property
    def may_have_pressed(self) -> bool:
        """The speaker may have acted on the key: anything but a press that provably never landed."""
        return self.failure not in (PressFailure.NOT_SENT, PressFailure.REFUSED)


class AfterPress(StrEnum):
    """What the speaker read right after its POWER press."""

    UNREAD = "unread"
    """The speaker did not answer the read, or named nothing."""
    STILL_WEDGED = "still-wedged"
    """It still reads wedged: the press did not take."""
    STANDBY = "standby"
    """It reads standby: what a cleared wedge reads."""
    PLAYING = "playing"
    """It woke into playback on a source of its own (its station, AUX, Bluetooth)."""
    ZONE = "zone"
    """It plays another speaker's internet radio stream: it joined the house zone."""

    @property
    def latches(self) -> bool:
        """The speaker woke into playback: the press most likely met no wedge, so repair stops.

        Examples:
            >>> sorted(after.value for after in AfterPress if after.latches)
            ['playing', 'zone']
        """
        return self in (AfterPress.PLAYING, AfterPress.ZONE)

    @property
    def said(self) -> str:
        """What the speaker was read as, for a record's detail: "the speaker <said>".

        Examples:
            >>> AfterPress.STANDBY.said
            'reads standby'
        """
        return _SAID[self]


#: What the speaker was read as, by what it showed, for a record's detail.
_SAID: Final = {
    AfterPress.UNREAD: "did not answer the read",
    AfterPress.STILL_WEDGED: "still reads wedged",
    AfterPress.STANDBY: "reads standby",
    AfterPress.PLAYING: "plays a source of its own",
    AfterPress.ZONE: "plays another speaker's stream: the house zone",
}

#: What a read right after a press shows that does not decide whether the press woke the speaker:
#: no answer, or still wedged at the settle (a box that wakes later than ``settle_s``). The judging
#: pass ends such a press ``woke`` when it reads the speaker playing. Standby decides (the press
#: worked, and later playback may be a person's); playback decides at once (``woke``).
_UNDECIDED_AFTER: Final = frozenset({AfterPress.UNREAD, AfterPress.STILL_WEDGED})


def after_press(reading: SpeakerReading | None) -> AfterPress:
    """Classify the read made right after a press.

    A speaker playing internet radio under another speaker's device id plays that speaker's stream:
    the house zone took it in on its wake. Any other source but standby is playback of its own;
    an answer that names no source is unread, like no answer.

    Args:
        reading: The read after the settle; ``None`` when none was made.

    Returns:
        What it showed.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, NowPlaying, SpeakerReading
        >>> device = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
        >>> zone = NowPlaying(RADIO_SOURCE, "F0F000000009")
        >>> after_press(SpeakerReading(device, reachable=True, info=None, playing=zone)).value
        'unread'
    """
    if reading is None or not reading.reachable or reading.info is None:
        return AfterPress.UNREAD
    if reading.wedged:
        return AfterPress.STILL_WEDGED
    playing = reading.playing
    # An answer with no source (the parse keeps a missing attribute as "") names nothing either.
    if playing is None or not playing.source:
        return AfterPress.UNREAD
    if playing.source == STANDBY_SOURCE:
        return AfterPress.STANDBY
    own = reading.info.device_id or reading.device.device_id
    if playing.source == RADIO_SOURCE and playing.device_id and playing.device_id != own:
        return AfterPress.ZONE
    return AfterPress.PLAYING


def zone_device(reading: SpeakerReading, after: AfterPress) -> str:
    """The device id whose stream a speaker read in the house zone plays; empty for any other read.

    The record keeps the zone's speaker by device id; its report names it from the names it holds then.

    Args:
        reading: The read ``after`` was classified from.
        after: What :func:`after_press` made of it.

    Returns:
        The other speaker's device id when ``after`` is the house zone, else ``""``.
    """
    if after is not AfterPress.ZONE or reading.playing is None:
        return ""
    return reading.playing.device_id


class WedgeResult(StrEnum):
    """How a wedge repair ended, as its record and its report name it."""

    IN_PROGRESS = "in-progress"
    """Both reads were wedged and the press is about to be sent: the write-ahead record."""
    CLEARED = "cleared"
    """A read before the press did not read wedged, or got no answer: nothing was sent."""
    DRY_RUN = "dry-run"
    """Both reads were wedged; a dry run sends no key."""
    PRESS_FAILED = "press-failed"
    """The press provably never landed (not sent, or refused): nothing was pressed."""
    PRESSED = "pressed"
    """Pressed; the next regular pass old enough judges it."""
    WOKE = "woke"
    """Pressed, and the speaker woke into playback: the site latch is set until a reset."""
    HELD = "held"
    """A later pass read the speaker answering, radio ready and not wedged."""
    DID_NOT_HOLD = "did-not-hold"
    """A later pass read the speaker still wedged: it is not pressed again until a reset."""
    NOT_VERIFIED = "not-verified"
    """No regular pass read the speaker well enough to judge before it was given up: held as did-not-hold."""
    INTERRUPTED = "interrupted"
    """The watchdog stopped between the write-ahead record and the press's end: it may have pressed."""


#: The results of a repair that may have pressed: their window stands, whatever the policy.
_MAY_HAVE_PRESSED: Final = frozenset(
    {
        WedgeResult.PRESSED,
        WedgeResult.WOKE,
        WedgeResult.HELD,
        WedgeResult.DID_NOT_HOLD,
        WedgeResult.NOT_VERIFIED,
        WedgeResult.INTERRUPTED,
    }
)

#: The results of a step that sent no key: a read did not read wedged, or the press was never sent.
#: They hold their speaker back one judging age (``back_off_s``), not a window: a read that missed
#: a really wedged speaker costs it one regular pass, while a pass inside that age (a recheck)
#: does not spend the step's reads on a speaker flapping in and out of setup again.
_SENT_NO_KEY: Final = frozenset({WedgeResult.CLEARED, WedgeResult.PRESS_FAILED})

#: The results of a press that has no verdict yet, whatever its age, and how a refusal says so.
_NOT_ENDED: Final = {WedgeResult.IN_PROGRESS: "has not ended", WedgeResult.PRESSED: "is not judged yet"}

#: The results that carry what a read after the press showed: the one right after it, or, for a
#: press that read could not tell and the judging pass found woken, that pass's.
_AFTER_A_PRESS: Final = _MAY_HAVE_PRESSED - {WedgeResult.INTERRUPTED}

#: The results of a press that did not clear its speaker: still wedged when judged, or never read
#: well enough to judge. Not verified counts as not cleared: nothing showed the press cleared it.
_HOLDS_SPEAKER: Final = frozenset({WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED})

#: The results that end a repair and owe the owner a report; a cleared wedge sent nothing, so it
#: owes none: the pass's log line and the wedged alert's note (:mod:`.wedge_notes`) say so.
_REPORTED: Final = _MAY_HAVE_PRESSED - {WedgeResult.PRESSED} | {WedgeResult.DRY_RUN, WedgeResult.PRESS_FAILED}


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgePolicy:
    """What the owner switched on for the wedge repair.

    Attributes:
        enabled: The wedge repair may run at all: repair enabled with ``wedged`` listed.
        dry_run: Read twice, but send no key.
        window_s: Seconds after a press before the same speaker may be pressed again.
        back_off_s: Seconds a step that sent no key holds its speaker back from the next one: the
            account repair's judging age (the last ``verify_after_s``).
        settle_s: Seconds between the two reads, and between the press and the read after it.
    """

    enabled: bool
    dry_run: bool
    window_s: int
    back_off_s: int
    settle_s: int


@dataclass(frozen=True, slots=True, kw_only=True)
class WedgeRecord:
    """One speaker's last wedge repair, as the state keeps it.

    Attributes:
        at: Epoch seconds the repair started. It names the press in its report and never moves; its
            age and its window run from :attr:`counts_from`.
        name: The speaker's name, for its report.
        account: The speaker's account; ``None`` when it reported none.
        result: How it ended, so far.
        after: What the read right after the press showed; ``None`` before a press. For a press
            the judging pass read awake, what that pass showed.
        playing_device: The device id the read that found it in the house zone named as playing.
        detail: One line: what happened.
        reported: A notifier took its report.
        released: ``release-speaker`` released the speaker this press held; only a press that did not
            clear it (``did-not-hold``, ``not-verified``) is ever released.
        dry_reads: A ``cleared`` step's reads were a dry run's; ``False`` for every other result (a
            ``dry-run`` record is a dry run's by its result). See :attr:`by_dry_run`.
        ahead: What the passes noted that saw ``at`` lie after this host's time; ``None`` when none
            did, or when it no longer matters (:meth:`~.account_repair.AccountRepairs.with_times_ahead_noted`).
    """

    at: int
    name: str
    account: str | None
    result: WedgeResult
    after: AfterPress | None = None
    playing_device: str = ""
    detail: str = ""
    reported: bool = False
    released: bool = False
    dry_reads: bool = False
    ahead: AheadNote | None = None

    def __post_init__(self) -> None:
        """Refuse a record no repair writes: one that cannot be told apart from another result.

        Raises:
            ValueError: The read after the press is missing after a press, or kept without one;
                a speaker read awake not recorded woke, or one recorded woke not read awake; a
                playing device named without the house zone; a release of a press that held no
                speaker; a dry run's reads kept on a record that is not ``cleared``.
        """
        if self.dry_reads and self.result is not WedgeResult.CLEARED:
            raise ValueError(f"only a cleared step records that its reads were a dry run's, not {self.result.value}")
        if self.released and self.result not in _HOLDS_SPEAKER:
            raise ValueError(f"a {self.result.value} wedge record held no speaker, so none was released")
        if (self.after is not None) != (self.result in _AFTER_A_PRESS):
            missing = "is missing" if self.after is None else "is kept without a press"
            raise ValueError(f"a {self.result.value} wedge record's read after the press {missing}")
        awake = self.after is not None and self.after.latches
        if awake != (self.result is WedgeResult.WOKE):
            raise ValueError("a speaker read awake after its press is recorded woke, and only such a speaker")
        if self.playing_device and self.after is not AfterPress.ZONE:
            raise ValueError("only a speaker read in the house zone names the device it plays")

    @property
    def counts_from(self) -> int:
        """The time this repair's age and window are counted from: the note's while there is one, else ``at``."""
        return counted_from(self.at, self.ahead)

    @property
    def latches(self) -> bool:
        """The repair sets the site latch until a reset: the speaker woke, or the press was cut off.

        Examples:
            >>> WedgeRecord(at=0, name="Speaker 1", account=None, result=WedgeResult.INTERRUPTED).latches
            True
        """
        return self.result in (WedgeResult.WOKE, WedgeResult.INTERRUPTED)

    @property
    def holds_alert(self) -> bool:
        """The speaker's ``wedged`` alert waits for this press's verdict."""
        return self.result is WedgeResult.PRESSED

    @property
    def unjudged(self) -> bool:
        """Nobody knows yet whether this press woke its speaker: the read after it did not decide it.

        Until a pass judged it, no other speaker is pressed: a press that wakes one into playback
        stops them all.

        Examples:
            >>> pressed = WedgeRecord(
            ...     at=0, name="Speaker 1", account=None, result=WedgeResult.PRESSED, after=AfterPress.UNREAD
            ... )
            >>> pressed.unjudged, replace(pressed, after=AfterPress.STANDBY).unjudged
            (True, False)
        """
        return self.result is WedgeResult.PRESSED and self.after in _UNDECIDED_AFTER

    @property
    def may_have_pressed(self) -> bool:
        """A key may have reached the speaker: the one repair a pass makes was made.

        A cleared step, a press never sent and a dry run sent none, so a pass that ends in one of
        them may still repair an account.

        Examples:
            >>> cleared = WedgeRecord(at=0, name="Speaker 1", account=None, result=WedgeResult.CLEARED)
            >>> cleared.may_have_pressed, replace(cleared, result=WedgeResult.INTERRUPTED).may_have_pressed
            (False, True)
        """
        return self.result in _MAY_HAVE_PRESSED

    @property
    def by_dry_run(self) -> bool:
        """The step ran under a dry-run policy: a ``dry-run`` record, or a ``cleared`` one whose reads were a dry run's.

        Examples:
            >>> cleared = WedgeRecord(at=0, name="Speaker 1", account=None, result=WedgeResult.CLEARED)
            >>> cleared.by_dry_run, replace(cleared, dry_reads=True).by_dry_run
            (False, True)
        """
        return self.result is WedgeResult.DRY_RUN or self.dry_reads

    def window_end(self, policy: WedgePolicy) -> int | None:
        """When this record stops holding its speaker back from a step run under ``policy``.

        A step that may have pressed keeps ``window_s``; a dry run's keeps it only against another
        dry run, so it never holds back the first live press; a step that sent no key keeps one
        judging age (``back_off_s``). A press not ended and a held speaker are not windows: see
        :meth:`window_problem`.

        Args:
            policy: The window, the back-off and whether this step is a dry run.

        Returns:
            Epoch seconds the hold ends; ``None`` when this record holds back no step under ``policy``.

        Examples:
            >>> live = WedgePolicy(enabled=True, dry_run=False, window_s=600, back_off_s=70, settle_s=5)
            >>> cleared = WedgeRecord(at=0, name="Speaker 1", account=None, result=WedgeResult.CLEARED)
            >>> cleared.window_end(live), replace(cleared, dry_reads=True).window_end(live)
            (70, None)
        """
        if self.result in _MAY_HAVE_PRESSED:
            return self.counts_from + policy.window_s
        if self.by_dry_run and not policy.dry_run:
            return None
        if self.result is WedgeResult.DRY_RUN:
            return self.counts_from + policy.window_s
        if self.result in _SENT_NO_KEY:
            return self.counts_from + policy.back_off_s
        return None

    def kept(self, *, now: int, window_s: int) -> bool:
        """Whether the state must keep this record: something still needs it.

        Its press has not ended or not been judged, its report is owed, it holds the speaker's
        alert or the speaker itself, or its window is open. Past all of that the record holds
        nothing, whether or not the speaker's account is still known, so it is dropped and a
        state without a wedge record is saved as 0.2.0 saved it.

        Args:
            now: Epoch seconds of the pass.
            window_s: Seconds after a repair before the same speaker may be pressed again.

        Returns:
            Whether to keep it.

        Examples:
            >>> held = WedgeRecord(
            ...     at=0, name="Speaker 1", account="A", result=WedgeResult.HELD, after=AfterPress.STANDBY,
            ...     reported=True,
            ... )
            >>> held.kept(now=599, window_s=600), held.kept(now=600, window_s=600)
            (True, False)
        """
        needed = self.result in _NOT_ENDED or self.owes_report or self.holds_alert or self.holds_speaker
        return needed or self.counts_from + window_s > now

    @property
    def holds_speaker(self) -> bool:
        """The press did not clear the speaker: it is not pressed again until ``release-speaker`` releases it.

        Examples:
            >>> stuck = WedgeRecord(
            ...     at=0, name="Speaker 1", account=None, result=WedgeResult.DID_NOT_HOLD, after=AfterPress.STILL_WEDGED
            ... )
            >>> stuck.holds_speaker, replace(stuck, released=True).holds_speaker
            (True, False)
        """
        return self.result in _HOLDS_SPEAKER and not self.released

    @property
    def owes_report(self) -> bool:
        """The repair ended in a result the owner is told, and no notifier took it yet."""
        return not self.reported and self.result in _REPORTED

    def window_problem(self, subject: str, *, now: int, policy: WedgePolicy) -> Refusal | None:
        """Why the speaker may not be pressed now because of this record: its hold, its window, or its report owed.

        A press still to be judged, or not ended, keeps the window open however old it is: an
        ``in-progress`` record is the write-ahead of a press that may be running; a press that did not
        clear the speaker holds it however old it is, until ``release-speaker`` releases it, and its
        window still counts after that; any other record holds its speaker back until its
        :meth:`window_end`.

        Args:
            subject: The speaker's device id, as the finding names it.
            now: Epoch seconds of this pass.
            policy: The window, the back-off and whether this is a dry run.

        Returns:
            ``IN_WINDOW``, ``HELD_UNTIL_RELEASED`` or ``REPORT_OWED``; ``None`` when this record does
            not stop a press.

        Examples:
            >>> policy = WedgePolicy(enabled=True, dry_run=False, window_s=600, back_off_s=70, settle_s=5)
            >>> record = WedgeRecord(
            ...     at=0, name="Speaker 1", account=None, result=WedgeResult.HELD, after=AfterPress.STANDBY,
            ...     reported=True,
            ... )
            >>> record.window_problem("F0F000000001", now=599, policy=policy).reason.value
            'in-window'
            >>> record.window_problem("F0F000000001", now=600, policy=policy) is None
            True
        """
        if self.result in _NOT_ENDED:
            detail = f"the press {said_when(self.at, now=now)} {_NOT_ENDED[self.result]}"
            return Refusal(RefusalReason.IN_WINDOW, subject, detail)
        if self.holds_speaker:
            pressed = said_when(self.at, now=now)
            detail = f"the {self.result.value} press {pressed} did not clear it; release-speaker releases it"
            return Refusal(RefusalReason.HELD_UNTIL_RELEASED, subject, detail)
        end = self.window_end(policy)
        if end is not None and end > now:
            detail = f"the {self.result.value} wedge repair {said_since(self.at, now=now)}"
            return Refusal(RefusalReason.IN_WINDOW, subject, detail)
        if self.owes_report:
            detail = f"the {self.result.value} wedge repair is not reported yet"
            return Refusal(RefusalReason.REPORT_OWED, subject, detail)
        return None


def judge_wedge(
    record: WedgeRecord, reading: SpeakerReading | None, *, now: int, min_age_s: int, give_up_after_s: int
) -> WedgeRecord:
    """Judge a press awaiting its verdict by a regular pass's reading of the speaker.

    Only a press at least ``min_age_s`` old is judged. ``did-not-hold`` when the speaker answers
    wedged. ``woke`` when the read right after the press did not decide the wake (``unread``, or
    ``still-wedged``: a box that wakes later than the settle) and this reading finds it playing,
    read as :func:`after_press` reads it (its own source, or the house zone), exactly as if the
    read right after the press had seen it; a press that read saw in standby (the press worked)
    is not turned ``woke`` by later playback, which may be a person's. ``held`` when it answers
    with its radio source ready, not wedged, and not woken. A speaker that was not read, or
    answered with its radio not ready, is waited for, and given up ``not-verified`` once the press
    is ``give_up_after_s`` old.

    Args:
        record: The speaker's record; anything but ``pressed`` is returned unchanged.
        reading: The pass's reading of the speaker; ``None`` when it was not read.
        now: Epoch seconds of the pass.
        min_age_s: How old a press must be before a reading judges it: the last ``verify_after_s``.
        give_up_after_s: How old a press is when its speaker stops being waited for.

    Returns:
        The record after the judgement.

    Examples:
        >>> pressed = WedgeRecord(
        ...     at=0, name="Speaker 1", account=None, result=WedgeResult.PRESSED, after=AfterPress.STANDBY
        ... )
        >>> judge_wedge(pressed, None, now=3600, min_age_s=70, give_up_after_s=3600).result.value
        'not-verified'
        >>> judge_wedge(pressed, None, now=3599, min_age_s=70, give_up_after_s=3600).result.value
        'pressed'
    """
    age_s = now - record.counts_from
    if record.result is not WedgeResult.PRESSED or age_s < min_age_s:
        return record
    if reading is not None and reading.reachable and reading.info is not None:
        if reading.wedged:
            return replace(record, result=WedgeResult.DID_NOT_HOLD, detail="the speaker still reads wedged")
        # The read right after the press can miss a wake (no answer at the settle, or a box that
        # wakes later): a speaker this pass reads playing then woke as surely as one read so then.
        # A press that read saw in standby worked; playback since is no wake of its, and latching on
        # it would stop every repair with an urgent mail each time a person plays something before
        # the judgement.
        seen = after_press(reading)
        if record.after in _UNDECIDED_AFTER and seen.latches:
            said = f"a regular pass {age_s} s after the press read the speaker {seen.said}"
            detail = f"{record.detail}; {said}" if record.detail else said
            zone = zone_device(reading, seen)
            return replace(record, result=WedgeResult.WOKE, after=seen, playing_device=zone, detail=detail)
        if reading.radio_ready:
            detail = "the speaker answers with its radio source ready and not wedged"
            return replace(record, result=WedgeResult.HELD, detail=detail)
    if age_s >= give_up_after_s:
        detail = f"the speaker was not read well enough to judge within {give_up_after_s} s"
        return replace(record, result=WedgeResult.NOT_VERIFIED, detail=detail)
    return record


def release_step(device_id: str) -> str:
    """What a person does for a speaker a press did not clear: the one manual way out of the hold.

    The watchdog never presses a held speaker again (POWER is a toggle), so a person restarts it,
    the next step after a press, and then releases the hold by naming the speaker.

    Examples:
        >>> release_step("F0F000000001").endswith("`soundtouch-watchdog release-speaker F0F000000001`")
        True
    """
    return (
        "restart the speaker (pull its power plug, then plug it back in), then run "
        f"`soundtouch-watchdog release-speaker {device_id}`"
    )


def wedge_alert_key(device_id: str) -> AlertKey:
    """The alert a press on ``device_id`` holds until its verdict, and whose report it carries.

    Examples:
        >>> wedge_alert_key("F0F000000001").kind.value
        'wedged'
    """
    return AlertKey(FindingKind.WEDGED, device_id)
