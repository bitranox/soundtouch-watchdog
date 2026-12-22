"""Every kind of message, as the plain text it was before messages carried a document, byte for byte.

The text is the message: ntfy sends nothing else, and an owner's filters and habits read it. When
the composers moved to building a document and rendering the text from it, the text was to stay
exactly what it was. These bodies were recorded from the composers before that move, one message
of each kind with every part a pass can carry, so a renderer that drops a blank line, an indent or
a word turns them red.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import owed_reports, with_clock_reports
from soundtouch_watchdog.domain.digest import DigestContext, Message, VersionChange, compose_digest
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor, with_held_note
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, fold, record_delivery
from soundtouch_watchdog.domain.readings import DeviceRef, Preset
from soundtouch_watchdog.domain.self_report import (
    CorruptReport,
    SelfNotes,
    Start,
    compose_failing,
    compose_start,
    compose_test_alert,
    with_self_notes,
)
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState

K = FindingKind
T0 = 1_789_998_000  # 2026-09-21 13:40 UTC
ACCOUNT_A = "3a1f9c0e8b2d4f6a8c0e2b4d6f8a1c3e"
ACCOUNT_B = "7d2e4f6a8c0e2b4d6f8a1c3e5a7b9c0d"
KITCHEN, BATH, HALL, OLD, LOST = "F0F000000001", "F0F000000002", "F0F000000003", "F0F000000004", "F0F000000005"
ACCOUNTS: dict[str, str | None] = {KITCHEN: ACCOUNT_A, BATH: ACCOUNT_A, HALL: ACCOUNT_B, OLD: "", LOST: None}
PRESET = Preset(slot=1, name="Radio", source="LOCAL_INTERNET_RADIO", location="/x", stream="http://s.example/a")


def _state(finding: Finding, *, streak: int, since: int) -> KeyState:
    return replace(KeyState.first(finding, now=since), streak=streak, last_seen_at=T0)


def _folded() -> Folded:
    alerting = [
        (Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing", accept_may_fix=True), 3, T0 - 7200),
        (Finding(K.SHORT, BATH, "Bath", "button(s) 1 missing"), 1, T0),
        (Finding(K.UNREACHABLE, HALL, "Hall", "did not answer"), 2, T0 - 600),
        (Finding(K.CLOCK_RESET, OLD, "Old one", "clock reads 2015-01-01"), 1, T0),
        (Finding(K.WEDGED, LOST, "Lost", "stuck in setup"), 1, T0),
        (Finding(K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", "no answer on /health"), 4, T0 - 1800),
    ]
    back = Finding(K.UNREACHABLE, KITCHEN, "Kitchen", "did not answer")
    keys = {AlertKey.of(finding): _state(finding, streak=streak, since=since) for finding, streak, since in alerting}
    keys[AlertKey.of(back)] = replace(_state(back, streak=0, since=T0), alerted=True, cleared_at=T0)
    return Folded(
        keys=keys,
        alerts=tuple(sorted(AlertKey.of(finding) for finding, _, _ in alerting)),
        recoveries=(AlertKey.of(back),),
        pending=(),
        recheck_at=None,
    )


def _first_pass() -> dict[str, Baseline]:
    return {
        KITCHEN: Baseline(DeviceRef("192.0.2.1", KITCHEN, "Kitchen"), ACCOUNT_A, (PRESET,) * 6, T0),
        HALL: Baseline(DeviceRef("192.0.2.3", HALL, "Hall"), ACCOUNT_B, (PRESET,), T0),
        OLD: Baseline(DeviceRef("192.0.2.4", OLD, "Old one"), "", (), T0),
    }


def _repaired(message: Message | None) -> Message | None:
    held = ClockRepairRecord(
        at=T0,
        result=ClockRepairResult.HELD,
        clock_before=1_420_070_405,
        source="ntp.example",
        clock_after=T0 + 25,
        detail="ntp.example rc 0",
        reported=False,
    )
    refused = ClockRepairRecord(
        at=T0,
        result=ClockRepairResult.NOT_CONNECTED,
        clock_before=None,
        source=None,
        clock_after=None,
        detail="192.0.2.4 rc 255: ssh: connect timed out",
        reported=False,
        fix="ssh-keygen -R 192.0.2.4",
    )
    reports = owed_reports({OLD: held, HALL: refused}, names={OLD: "Old one", HALL: "Hall"}, window_s=21_600)
    return with_clock_reports(message, reports, site="home", tz=UTC)


def _everything() -> Message | None:
    context = DigestContext(
        site="home",
        accounts=ACCOUNTS,
        account_ending_chars=4,
        tz=UTC,
        version_change=VersionChange("1.0", "1.1", at=T0 - 9000),
    )
    digest = compose_digest(_folded(), context, first_pass=_first_pass())
    corrupt = CorruptReport(moved_to="/var/lib/x/state.json.corrupt", found_at=T0)
    notes = SelfNotes(corrupt=corrupt, recovered=True, failed_in_a_row=3)
    return _repaired(with_self_notes(digest, notes=notes, site="home", tz=UTC))


def _start() -> Message:
    corrupt = CorruptReport(moved_to="/s.corrupt", found_at=T0)
    return compose_start(Start(started_at=T0, last_pass_at=None, state_read=True, corrupt=corrupt), site="home", tz=UTC)


def _failing() -> Message:
    return compose_failing(site="home", consecutive=3, error="OSError: disk full")


def _test_alert() -> Message:
    return compose_test_alert(site="home", host="pi", notifier="email", at=T0, tz=UTC)


def _nothing_taken() -> Message | None:
    quiet = Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None)
    return compose_digest(
        quiet, DigestContext(site="home", accounts={KITCHEN: ACCOUNT_A}, account_ending_chars=4, tz=UTC), first_pass={}
    )


def _repairs_alone() -> Message | None:
    return _repaired(None)


def _recoveries_only() -> Message | None:
    back = (
        Finding(K.UNREACHABLE, HALL, "Hall", "did not answer"),
        Finding(K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", "no answer on /health"),
    )
    keys = {AlertKey.of(f): replace(_state(f, streak=0, since=T0), alerted=True, cleared_at=T0) for f in back}
    recoveries = tuple(sorted(AlertKey.of(f) for f in back))
    folded = Folded(keys=keys, alerts=(), recoveries=recoveries, pending=(), recheck_at=None)
    return compose_digest(folded, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))


def _all_taken() -> Message | None:
    quiet = Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None)
    accounts: dict[str, str | None] = {KITCHEN: ACCOUNT_A, HALL: ACCOUNT_B, OLD: ""}
    return compose_digest(
        quiet, DigestContext(site="home", accounts=accounts, account_ending_chars=4, tz=UTC), first_pass=_first_pass()
    )


def _digest_then_repairs() -> Message | None:
    short = Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing")
    keys = {AlertKey.of(short): _state(short, streak=1, since=T0)}
    folded = Folded(keys=keys, alerts=(AlertKey.of(short),), recoveries=(), pending=(), recheck_at=None)
    return _repaired(
        compose_digest(folded, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))
    )


def _policy(scope: UnreachableScope) -> AlertPolicy:
    return AlertPolicy(
        thresholds=dict.fromkeys(FindingKind, 1), cooldown_s=21_600, confirm_hold_s=0, unreachable_scope=scope
    )


def _seen(*, every_speaker_read: bool) -> Observed:
    every_kind = frozenset(FindingKind)
    return Observed(
        speakers={KITCHEN: every_kind, BATH: every_kind, HALL: every_kind},
        device_list=True,
        registry=True,
        registry_read=True,
        stations=frozenset(),
        pinned=None,
        all_speakers_read=every_speaker_read,
    )


#: Two speakers away, the service down and a short speaker: what the site-wide unreachable key folds.
DOWN = (
    Finding(K.UNREACHABLE, HALL, "Hall", "did not answer"),
    Finding(K.UNREACHABLE, BATH, "Bath", "connection refused"),
    Finding(K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", "no answer on /health"),
    Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing", accept_may_fix=True),
)


def _site_unreachable() -> Message | None:
    # unreachable_scope = "site": the policy folds every unreachable speaker into one site key.
    folded = fold({}, DOWN, _seen(every_speaker_read=False), now=T0, policy=_policy(UnreachableScope.SITE))
    return compose_digest(folded, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))


def _site_unreachable_recovered() -> Message | None:
    policy = _policy(UnreachableScope.SITE)
    first = fold({}, DOWN[:2], _seen(every_speaker_read=False), now=T0 - 600, policy=policy)
    keys = record_delivery(first.keys, first, alerts=first.alerts, recoveries=(), now=T0 - 600)
    back = fold(keys, (), _seen(every_speaker_read=True), now=T0, policy=policy)
    return compose_digest(back, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))


def _wider_account_ending() -> Message | None:
    # alerts.account_ending_chars = 6: every account label, the summary's too, shows six characters.
    context = DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=6, tz=UTC)
    return compose_digest(_folded(), context, first_pass=_first_pass())


def _owed_alert_cleared() -> Message | None:
    # The hourly floor held the alert back and its fault cleared before the floor opened: the alert
    # goes out together with its recovery.
    policy = _policy(UnreachableScope.SPEAKER)
    first = fold({}, DOWN[:1], _seen(every_speaker_read=False), now=T0 - 600, policy=policy)
    later = fold(first.keys, (), _seen(every_speaker_read=True), now=T0, policy=policy)
    return compose_digest(later, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))


def _floor() -> MessageFloor:
    floor = MessageFloor(last_sent_at=T0 - 3000).holding("[home] soundtouch-watchdog: started", at=T0 - 2400)
    return floor.holding("[home] soundtouch-watchdog: 3 passes failed in a row", at=T0 - 1200)


def _held_note_alone() -> Message | None:
    return with_held_note(None, _floor(), site="home", interval_s=3600, tz=UTC)


def _held_note_many() -> Message | None:
    # More held than the note names one by one, and an interval that is no whole minute.
    floor = MessageFloor(last_sent_at=T0 - 3500)
    for minute in range(12):
        floor = floor.holding(f"[home] soundtouch-watchdog: started ({minute})", at=T0 - 3000 + 60 * minute)
    return with_held_note(None, floor, site="home", interval_s=90, tz=UTC)


def _held_note_ahead() -> Message | None:
    # The note rides ahead of a whole pass's message: the watchdog's notes, the digest, clock repairs.
    short = Finding(K.SHORT, KITCHEN, "Kitchen", "button(s) 3 missing")
    keys = {AlertKey.of(short): _state(short, streak=1, since=T0)}
    folded = Folded(keys=keys, alerts=tuple(keys), recoveries=(), pending=(), recheck_at=None)
    digest = compose_digest(folded, DigestContext(site="home", accounts=ACCOUNTS, account_ending_chars=4, tz=UTC))
    noted = with_self_notes(digest, notes=SelfNotes(recovered=True, failed_in_a_row=3), site="home", tz=UTC)
    return with_held_note(_repaired(noted), _floor(), site="home", interval_s=3600, tz=UTC)


EVERYTHING = (
    "[home] soundtouch-watchdog: 6 alerts, 1 recovered; watching 5 speakers; the state file was corrupt; "
    "passes complete again; 2 clock repairs",
    "\n".join(
        [
            "The state file was corrupt and was moved aside to /var/lib/x/state.json.corrupt at 2026-09-21 13:40 UTC; "
            "a fresh state was started, so every speaker's last-known-good is taken anew.",
            "Passes complete again, after 3 failed in a row.",
            "",
            "The AfterTouch service changed from 1.0 to 1.1 at 2026-09-21 11:10 UTC; "
            "faults that began since may come from it.",
            "",
            "Site",
            "  service-down",
            "    AfterTouch service: no answer on /health (4 passes since 2026-09-21 13:10 UTC)",
            "    Fix: Look at the AfterTouch container.",
            "Account ...1c3e",
            "  short",
            "    Kitchen: button(s) 3 missing (3 passes since 2026-09-21 11:40 UTC)",
            "    Bath: button(s) 1 missing (since 2026-09-21 13:40 UTC)",
            "    Fix: Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
            "  Recovered",
            "    Kitchen: unreachable, fine again",
            "Account ...9c0d",
            "  unreachable",
            "    Hall: did not answer (2 passes since 2026-09-21 13:30 UTC)",
            "    Fix: Look at the speaker's power and network. If it answers but its radio source stays not READY, "
            "re-run the soundtouch-decloud migration step for that source.",
            "No account (firmware 20)",
            "  clock-reset",
            "    Old one: clock reads 2015-01-01 (since 2026-09-21 13:40 UTC)",
            "    Fix: The watchdog sets the clock over ssh while [watchdog.repair] is enabled, lists clock-reset "
            "in kinds and no dry_run holds it; by hand: the soundtouch-decloud clock step. HTTPS stations fail "
            "until then.",
            "Account not known",
            "  wedged",
            "    Lost: stuck in setup (since 2026-09-21 13:40 UTC)",
            "    Fix: Press POWER on the speaker once; its state machine is stuck in setup.",
            "",
            "If a change above was deliberate, run `soundtouch-watchdog accept` to make it the new last-known-good.",
            "",
            "Last-known-good taken so far:",
            "Account ...1c3e",
            "  Kitchen: 6 presets",
            "Account ...9c0d",
            "  Hall: 1 preset",
            "No account (firmware 20)",
            "  Old one: 0 presets",
            "Last-known-good not yet taken (a fault or no answer held it back): Bath, Lost",
            "",
            "Clock repairs:",
            "  Hall: not-connected",
            "    Clock before: not read",
            "    Tried: 192.0.2.4 rc 255: ssh: connect timed out",
            "    Fix: ssh-keygen -R 192.0.2.4",
            "    Source used: none",
            "    Clock after: not read",
            "    Next attempt: on the next pass",
            "  Old one: held",
            "    Clock before: 2015-01-01 00:00:05 UTC, 4281 d 13 h behind the watchdog's time",
            "    Tried: ntp.example rc 0",
            "    Source used: ntp.example",
            "    Clock after: 2026-09-21 13:40:25 UTC",
            "    Next attempt: only if the clock is reset again, not before 2026-09-21 19:40 UTC",
        ]
    ),
)
START = (
    "[home] soundtouch-watchdog: started; the state file was corrupt",
    "Started at 2026-09-21 13:40 UTC; how long it was not running is not known: its state file was corrupt.\n"
    "The state file was corrupt and was moved aside to /s.corrupt at 2026-09-21 13:40 UTC; a fresh state was "
    "started, so every speaker's last-known-good is taken anew.",
)
FAILING = (
    "[home] soundtouch-watchdog: 3 passes failed in a row",
    "The last 3 passes failed; the latest with: OSError: disk full\n"
    "It keeps trying; a message follows once a pass completes again.",
)
TEST_ALERT = (
    "[home] soundtouch-watchdog: TEST message via email",
    "This is a test message from soundtouch-watchdog on pi at 2026-09-21 13:40 UTC, sent through the email "
    "notifier.\nNothing is wrong: it only shows that this notifier reaches you.",
)
NOTHING_TAKEN = (
    "[home] soundtouch-watchdog: watching 1 speaker",
    "Last-known-good taken so far: none\n"
    "Last-known-good not yet taken (a fault or no answer held it back): F0F000000001",
)
REPAIRS_ALONE = (
    "[home] soundtouch-watchdog: 2 clock repairs",
    EVERYTHING[1].split("\n\n")[-1],  # the reports alone are the last block of everything
)
# The three below were recorded later, but from the same 057a595 sources the others came from.
RECOVERIES_ONLY = (
    "[home] soundtouch-watchdog: 2 recovered",
    "Site\n"
    "  Recovered\n"
    "    AfterTouch service: service-down, fine again\n"
    "Account ...9c0d\n"
    "  Recovered\n"
    "    Hall: unreachable, fine again",
)
ALL_TAKEN = (
    "[home] soundtouch-watchdog: watching 3 speakers",
    "Last-known-good taken so far:\n"
    "Account ...1c3e\n"
    "  Kitchen: 6 presets\n"
    "Account ...9c0d\n"
    "  Hall: 1 preset\n"
    "No account (firmware 20)\n"
    "  Old one: 0 presets",
)
DIGEST_THEN_REPAIRS = (
    "[home] soundtouch-watchdog: 1 alert; 2 clock repairs",
    "Account ...1c3e\n"
    "  short\n"
    "    Kitchen: button(s) 3 missing (since 2026-09-21 13:40 UTC)\n"
    "    Fix: Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.\n"
    "\n"
    "Clock repairs:\n"
    "  Hall: not-connected\n"
    "    Clock before: not read\n"
    "    Tried: 192.0.2.4 rc 255: ssh: connect timed out\n"
    "    Fix: ssh-keygen -R 192.0.2.4\n"
    "    Source used: none\n"
    "    Clock after: not read\n"
    "    Next attempt: on the next pass\n"
    "  Old one: held\n"
    "    Clock before: 2015-01-01 00:00:05 UTC, 4281 d 13 h behind the watchdog's time\n"
    "    Tried: ntp.example rc 0\n"
    "    Source used: ntp.example\n"
    "    Clock after: 2026-09-21 13:40:25 UTC\n"
    "    Next attempt: only if the clock is reset again, not before 2026-09-21 19:40 UTC",
)

# The four below were recorded from main 9fb0aad, before it was merged into this branch.
SITE_UNREACHABLE = (
    "[home] soundtouch-watchdog: 3 alerts",
    "\n".join(
        [
            "Site",
            "  service-down",
            "    AfterTouch service: no answer on /health (since 2026-09-21 13:40 UTC)",
            "    Fix: Look at the AfterTouch container.",
            "  unreachable",
            "    Speakers: Bath, Hall (Bath: connection refused; Hall: did not answer) (since 2026-09-21 13:40 UTC)",
            "    Fix: Look at the speaker's power and network. If it answers but its radio source stays not READY, "
            "re-run the soundtouch-decloud migration step for that source.",
            "Account ...1c3e",
            "  short",
            "    Kitchen: button(s) 3 missing (since 2026-09-21 13:40 UTC)",
            "    Fix: Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
            "",
            "If a change above was deliberate, run `soundtouch-watchdog accept` to make it the new last-known-good.",
        ]
    ),
)
SITE_UNREACHABLE_RECOVERED = (
    "[home] soundtouch-watchdog: 1 recovered",
    "\n".join(
        [
            "Site",
            "  Recovered",
            "    Speakers: unreachable, fine again",
        ]
    ),
)
WIDER_ACCOUNT_ENDING = (
    "[home] soundtouch-watchdog: 6 alerts, 1 recovered; watching 5 speakers",
    "\n".join(
        [
            "Site",
            "  service-down",
            "    AfterTouch service: no answer on /health (4 passes since 2026-09-21 13:10 UTC)",
            "    Fix: Look at the AfterTouch container.",
            "Account ...8a1c3e",
            "  short",
            "    Kitchen: button(s) 3 missing (3 passes since 2026-09-21 11:40 UTC)",
            "    Bath: button(s) 1 missing (since 2026-09-21 13:40 UTC)",
            "    Fix: Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
            "  Recovered",
            "    Kitchen: unreachable, fine again",
            "Account ...7b9c0d",
            "  unreachable",
            "    Hall: did not answer (2 passes since 2026-09-21 13:30 UTC)",
            "    Fix: Look at the speaker's power and network. If it answers but its radio source stays not READY, "
            "re-run the soundtouch-decloud migration step for that source.",
            "No account (firmware 20)",
            "  clock-reset",
            "    Old one: clock reads 2015-01-01 (since 2026-09-21 13:40 UTC)",
            "    Fix: The watchdog sets the clock over ssh while [watchdog.repair] is enabled, lists clock-reset "
            "in kinds and no dry_run holds it; by hand: the soundtouch-decloud clock step. HTTPS stations fail "
            "until then.",
            "Account not known",
            "  wedged",
            "    Lost: stuck in setup (since 2026-09-21 13:40 UTC)",
            "    Fix: Press POWER on the speaker once; its state machine is stuck in setup.",
            "",
            "If a change above was deliberate, run `soundtouch-watchdog accept` to make it the new last-known-good.",
            "",
            "Last-known-good taken so far:",
            "Account ...8a1c3e",
            "  Kitchen: 6 presets",
            "Account ...7b9c0d",
            "  Hall: 1 preset",
            "No account (firmware 20)",
            "  Old one: 0 presets",
            "Last-known-good not yet taken (a fault or no answer held it back): Bath, Lost",
        ]
    ),
)
OWED_ALERT_CLEARED = (
    "[home] soundtouch-watchdog: 1 alert, 1 recovered",
    "\n".join(
        [
            "Account ...9c0d",
            "  unreachable",
            "    Hall: did not answer (since 2026-09-21 13:30 UTC)",
            "    Fix: Look at the speaker's power and network. If it answers but its radio source stays not READY, "
            "re-run the soundtouch-decloud migration step for that source.",
            "  Recovered",
            "    Hall: unreachable, fine again",
        ]
    ),
)

# The three held-back notes below were recorded from main 9fb0aad too (the hourly floor).
HELD_NOTE_ALONE = (
    "[home] soundtouch-watchdog: 2 messages held back",
    "\n".join(
        [
            "Held back by the limit of one message every 60 min: 2 messages, 2026-09-21 13:00 UTC to 2026-09-21 "
            "13:20 UTC.",
            "  2026-09-21 13:00 UTC  started",
            "  2026-09-21 13:20 UTC  3 passes failed in a row",
            "None of it is still open.",
        ]
    ),
)
HELD_NOTE_MANY = (
    "[home] soundtouch-watchdog: 12 messages held back",
    "\n".join(
        [
            "Held back by the limit of one message every 90 s: 12 messages, 2026-09-21 12:50 UTC to 2026-09-21 "
            "13:01 UTC.",
            "  2026-09-21 12:50 UTC  started (0)",
            "  2026-09-21 12:51 UTC  started (1)",
            "  2026-09-21 12:52 UTC  started (2)",
            "  2026-09-21 12:53 UTC  started (3)",
            "  2026-09-21 12:54 UTC  started (4)",
            "  2026-09-21 12:55 UTC  started (5)",
            "  2026-09-21 12:56 UTC  started (6)",
            "  2026-09-21 12:57 UTC  started (7)",
            "  2026-09-21 12:58 UTC  started (8)",
            "  2026-09-21 12:59 UTC  started (9)",
            "  and 2 more",
            "None of it is still open.",
        ]
    ),
)
HELD_NOTE_AHEAD = (
    "[home] soundtouch-watchdog: 1 alert; passes complete again; 2 clock repairs; 2 messages held back",
    "\n".join(
        [
            "Held back by the limit of one message every 60 min: 2 messages, 2026-09-21 13:00 UTC to 2026-09-21 "
            "13:20 UTC.",
            "  2026-09-21 13:00 UTC  started",
            "  2026-09-21 13:20 UTC  3 passes failed in a row",
            "What of it is still open is in this message.",
            "",
            "Passes complete again, after 3 failed in a row.",
            "",
            "Account ...1c3e",
            "  short",
            "    Kitchen: button(s) 3 missing (since 2026-09-21 13:40 UTC)",
            "    Fix: Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
            "",
            "Clock repairs:",
            "  Hall: not-connected",
            "    Clock before: not read",
            "    Tried: 192.0.2.4 rc 255: ssh: connect timed out",
            "    Fix: ssh-keygen -R 192.0.2.4",
            "    Source used: none",
            "    Clock after: not read",
            "    Next attempt: on the next pass",
            "  Old one: held",
            "    Clock before: 2015-01-01 00:00:05 UTC, 4281 d 13 h behind the watchdog's time",
            "    Tried: ntp.example rc 0",
            "    Source used: ntp.example",
            "    Clock after: 2026-09-21 13:40:25 UTC",
            "    Next attempt: only if the clock is reset again, not before 2026-09-21 19:40 UTC",
        ]
    ),
)

#: Every builder with the subject and body it gave before messages carried a document.
CASES = {
    "everything": (_everything, EVERYTHING),
    "start": (_start, START),
    "failing": (_failing, FAILING),
    "test-alert": (_test_alert, TEST_ALERT),
    "nothing-taken": (_nothing_taken, NOTHING_TAKEN),
    "repairs-alone": (_repairs_alone, REPAIRS_ALONE),
    "recoveries-only": (_recoveries_only, RECOVERIES_ONLY),
    "all-taken": (_all_taken, ALL_TAKEN),
    "digest-then-repairs": (_digest_then_repairs, DIGEST_THEN_REPAIRS),
    "site-unreachable": (_site_unreachable, SITE_UNREACHABLE),
    "site-unreachable-recovered": (_site_unreachable_recovered, SITE_UNREACHABLE_RECOVERED),
    "wider-account-ending": (_wider_account_ending, WIDER_ACCOUNT_ENDING),
    "owed-alert-cleared": (_owed_alert_cleared, OWED_ALERT_CLEARED),
    "held-note-alone": (_held_note_alone, HELD_NOTE_ALONE),
    "held-note-many": (_held_note_many, HELD_NOTE_MANY),
    "held-note-ahead": (_held_note_ahead, HELD_NOTE_AHEAD),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_each_kind_of_message_keeps_its_recorded_subject_and_body(name: str) -> None:
    build, (subject, body) = CASES[name]
    message = build()
    assert message is not None
    assert (message.subject, message.body) == (subject, body)


@pytest.mark.parametrize("name", sorted(CASES))
def test_each_kind_of_message_carries_the_document_its_body_is_the_text_of(name: str) -> None:
    build, _ = CASES[name]
    message = build()
    assert message is not None
    assert message.document is not None
    assert message.document.title == message.subject
    assert render_text(message.document) == message.body
