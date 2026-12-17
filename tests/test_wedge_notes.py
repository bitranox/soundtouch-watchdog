"""The note a wedged alert carries while a hold, or a step that sent no key, keeps its speaker unpressed.

Driven through :func:`wedge_notes` over every result, so a result that starts or stops being
noted shows up as a row that no longer matches.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.domain.account_repair import AccountRepairs
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.watch import AlertKey
from soundtouch_watchdog.domain.wedge_notes import wedge_notes
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgePolicy, WedgeRecord, WedgeResult

TARGET = "F0F000000001"
AT = 1_790_519_120
LIVE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, settle_s=5)
DRY = replace(LIVE, dry_run=True)
KEY = AlertKey(FindingKind.WEDGED, TARGET)
AFTER = {
    WedgeResult.PRESSED: AfterPress.STANDBY,
    WedgeResult.WOKE: AfterPress.PLAYING,
    WedgeResult.HELD: AfterPress.STANDBY,
    WedgeResult.DID_NOT_HOLD: AfterPress.STILL_WEDGED,
    WedgeResult.NOT_VERIFIED: AfterPress.UNREAD,
}
DETAIL = "read 2 before the press did not read wedged"

UNTIL = "; it may be read for a press again after 2026-09-27 20:25 UTC"
RELEASE = (
    "the watchdog will not press it again (POWER is a toggle); restart the speaker (pull its power plug, then "
    f"plug it back in), then run `soundtouch-watchdog release-speaker {TARGET}`"
)

#: result: the note under a live policy and under a dry run; "" when none
NOTED = {
    WedgeResult.IN_PROGRESS: ("", ""),
    WedgeResult.CLEARED: (f"not pressed: at 2026-09-27 14:25 UTC {DETAIL}, so no key was sent{UNTIL}",) * 2,
    WedgeResult.DRY_RUN: (
        "",
        f"dry run: at 2026-09-27 14:25 UTC both reads read it wedged; a live repair would have pressed POWER{UNTIL}",
    ),
    WedgeResult.PRESS_FAILED: (f"not pressed: the POWER press at 2026-09-27 14:25 UTC was not sent ({DETAIL}){UNTIL}",)
    * 2,
    WedgeResult.PRESSED: ("", ""),
    WedgeResult.WOKE: ("", ""),
    WedgeResult.HELD: ("", ""),
    WedgeResult.DID_NOT_HOLD: (f"held: its POWER press at 2026-09-27 14:25 UTC ended did-not-hold, and {RELEASE}",) * 2,
    WedgeResult.NOT_VERIFIED: (f"held: its POWER press at 2026-09-27 14:25 UTC ended not-verified, and {RELEASE}",) * 2,
    WedgeResult.INTERRUPTED: ("", ""),
}


def _repairs(result: WedgeResult) -> AccountRepairs:
    record = WedgeRecord(
        at=AT, name="Speaker 1", account=None, result=result, after=AFTER.get(result), detail=DETAIL, reported=True
    )
    return AccountRepairs.empty().wedge_recorded(TARGET, record)


def test_the_table_covers_every_result() -> None:
    assert set(NOTED) == set(WedgeResult)


@pytest.mark.parametrize("result", list(WedgeResult))
@pytest.mark.parametrize("policy", [LIVE, DRY], ids=["live", "dry"])
def test_a_hold_or_a_step_that_sent_no_key_is_noted_on_the_wedged_alert(
    result: WedgeResult, policy: WedgePolicy
) -> None:
    live, dry = NOTED[result]
    said = dry if policy.dry_run else live
    notes = wedge_notes(_repairs(result), now=AT + policy.window_s - 1, policy=policy, tz=UTC)
    assert notes == ({KEY: said} if said else {})


@pytest.mark.parametrize("result", [WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED])
def test_a_held_speaker_s_note_stands_past_the_window_until_it_is_released(result: WedgeResult) -> None:
    later = AT + 10 * LIVE.window_s
    assert KEY in wedge_notes(_repairs(result), now=later, policy=LIVE, tz=UTC)
    released = _repairs(result).hold_released(TARGET)
    assert wedge_notes(released, now=later, policy=LIVE, tz=UTC) == {}


@pytest.mark.parametrize("result", [WedgeResult.CLEARED, WedgeResult.PRESS_FAILED])
def test_the_note_ends_with_the_window(result: WedgeResult) -> None:
    assert wedge_notes(_repairs(result), now=AT + LIVE.window_s, policy=LIVE, tz=UTC) == {}


def test_nothing_is_noted_while_the_wedge_repair_is_off() -> None:
    off = replace(LIVE, enabled=False)
    assert wedge_notes(_repairs(WedgeResult.CLEARED), now=AT, policy=off, tz=UTC) == {}
