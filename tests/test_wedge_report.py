"""The wedge repair report: which presses owe one, what it says, how it is routed and settled.

Driven with records built through the domain's own constructors and the real routing and record
functions; nothing is patched.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

import pytest

from soundtouch_watchdog.application.serve import SendRecord, recorded_state
from soundtouch_watchdog.application.state import CorruptNotices, FailingPasses, StoredState
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome
from soundtouch_watchdog.domain.account_repair import AccountRepairs, latch_words
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.policy import Folded
from soundtouch_watchdog.domain.readings import ServiceReading, ServiceStatus, SiteReading
from soundtouch_watchdog.domain.routing import (
    DueParts,
    NotifierSwitches,
    RepairReports,
    Routed,
    Settled,
    settle,
    with_routed_repairs,
)
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
from soundtouch_watchdog.domain.wedge_report import (
    WedgeRepairKey,
    mark_wedge_reported,
    owed_wedge_reports,
    with_wedge_reports,
)

T0 = 1_790_000_000
SPEAKER = "F0F000000001"
OTHER = "F0F000000002"
MASTER = "F0F000000009"
NAMES = {SPEAKER: "Kitchen", OTHER: "Hall", MASTER: "Living room"}
#: A site that lists every repair kind.
EVERY = latch_words({FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET})


def _record(result: WedgeResult, *, at: int = T0, reported: bool = False) -> WedgeRecord:
    after = AfterPress.STANDBY if result in _AFTER else None
    if result is WedgeResult.WOKE:
        return WedgeRecord(
            at=at,
            name="Kitchen",
            account="1000001",
            result=result,
            after=AfterPress.ZONE,
            playing_device=MASTER,
            detail="5 s later the speaker plays another speaker's stream: the house zone",
            reported=reported,
        )
    return WedgeRecord(at=at, name="Kitchen", account="1000001", result=result, after=after, reported=reported)


_AFTER = {WedgeResult.PRESSED, WedgeResult.HELD, WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED}


def _repairs(**records: WedgeRecord) -> AccountRepairs:
    return replace(AccountRepairs.empty(), wedges={SPEAKER: records["speaker"], **_other(records)})


def _other(records: dict[str, WedgeRecord]) -> dict[str, WedgeRecord]:
    return {OTHER: records["other"]} if "other" in records else {}


OWED = [
    WedgeResult.DRY_RUN,
    WedgeResult.PRESS_FAILED,
    WedgeResult.WOKE,
    WedgeResult.HELD,
    WedgeResult.DID_NOT_HOLD,
    WedgeResult.NOT_VERIFIED,
    WedgeResult.INTERRUPTED,
]
NOT_OWED = [WedgeResult.IN_PROGRESS, WedgeResult.CLEARED, WedgeResult.PRESSED]


def test_every_ended_press_and_only_those_owe_a_report() -> None:
    assert set(OWED) | set(NOT_OWED) == set(WedgeResult)
    owed = {r: owed_wedge_reports(_repairs(speaker=_record(r)), names=NAMES, words=EVERY) for r in WedgeResult}
    assert [r for r in WedgeResult if owed[r]] == OWED
    assert (
        owed_wedge_reports(_repairs(speaker=_record(WedgeResult.HELD, reported=True)), names=NAMES, words=EVERY) == ()
    )


def test_a_report_names_the_speaker_its_press_and_what_it_read() -> None:
    (report,) = owed_wedge_reports(_repairs(speaker=_record(WedgeResult.WOKE)), names=NAMES, words=EVERY)
    message = with_wedge_reports(None, [report], site="home", tz=None)
    assert message is not None
    assert message.subject == "[home] soundtouch-watchdog: 1 wedge repair"
    (line,) = message.body.strip().splitlines()[-1:]
    assert line.startswith(f"Kitchen ({SPEAKER}): POWER press at ")
    assert "result woke" in line
    assert f"the house zone plays the stream of Living room ({MASTER})" in line
    assert (
        "preset and POWER-press repair is off until repair-reset (the clock repair is not latched and keeps running)"
        in line
    )


def test_a_zone_speaker_no_name_is_known_for_is_named_by_its_device_id() -> None:
    (report,) = owed_wedge_reports(_repairs(speaker=_record(WedgeResult.WOKE)), names={}, words=EVERY)
    message = with_wedge_reports(None, [report], site="home", tz=None)
    assert message is not None
    assert f"; the house zone plays the stream of {MASTER}; " in message.body


#: kinds: what a latching press's line says of the latch
LATCHED: dict[tuple[FindingKind, ...], str] = {
    (FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET): (
        "preset and POWER-press repair is off until repair-reset (the clock repair is not latched and keeps running)"
    ),
    (FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED): "preset and POWER-press repair is off until repair-reset;",
    (FindingKind.WEDGED,): "POWER-press repair is off until repair-reset;",
}


@pytest.mark.parametrize("kinds", list(LATCHED), ids=["+".join(k.value for k in kinds) for kinds in LATCHED])
@pytest.mark.parametrize("result", [WedgeResult.WOKE, WedgeResult.INTERRUPTED], ids=["woke", "interrupted"])
def test_a_latching_press_names_the_configured_repairs(result: WedgeResult, kinds: tuple[FindingKind, ...]) -> None:
    words = latch_words(kinds)
    (report,) = owed_wedge_reports(_repairs(speaker=_record(result)), names=NAMES, words=words)
    message = with_wedge_reports(None, [report], site="home", tz=None)
    assert message is not None
    line = message.body.strip().splitlines()[-1]
    assert LATCHED[kinds] in line + ";"
    assert ("clock repair" in line) is (FindingKind.CLOCK_RESET in kinds)


#: result: how its line opens after the speaker
OPENS = {
    WedgeResult.DRY_RUN: "would have pressed POWER at 2026-09-21 14:13 UTC (a dry run sends no key); result dry-run",
    WedgeResult.PRESS_FAILED: "POWER press not sent at 2026-09-21 14:13 UTC; result press-failed",
    WedgeResult.WOKE: "POWER press at 2026-09-21 14:13 UTC; result woke",
    WedgeResult.HELD: "POWER press at 2026-09-21 14:13 UTC; result held",
    WedgeResult.DID_NOT_HOLD: "POWER press at 2026-09-21 14:13 UTC; result did-not-hold",
    WedgeResult.NOT_VERIFIED: "POWER press at 2026-09-21 14:13 UTC; result not-verified",
    WedgeResult.INTERRUPTED: "POWER press at 2026-09-21 14:13 UTC; result interrupted",
}


def test_the_opens_table_covers_every_owed_report() -> None:
    assert list(OPENS) == OWED


@pytest.mark.parametrize("result", OWED, ids=[r.value for r in OWED])
def test_a_line_says_a_press_only_where_one_was_sent(result: WedgeResult) -> None:
    (report,) = owed_wedge_reports(_repairs(speaker=_record(result)), names=NAMES, words=EVERY)
    message = with_wedge_reports(None, [report], site="home", tz=UTC)
    assert message is not None
    line = message.body.strip().splitlines()[-1]
    assert line.startswith(f"Kitchen ({SPEAKER}): {OPENS[result]}")


@pytest.mark.parametrize(
    ("result", "held"),
    [(WedgeResult.DID_NOT_HOLD, True), (WedgeResult.NOT_VERIFIED, True), (WedgeResult.HELD, False)],
    ids=["did-not-hold", "not-verified", "held"],
)
def test_a_press_that_did_not_clear_names_the_manual_step(result: WedgeResult, held: bool) -> None:
    (report,) = owed_wedge_reports(_repairs(speaker=_record(result)), names=NAMES, words=EVERY)
    message = with_wedge_reports(None, [report], site="home", tz=None)
    assert message is not None
    line = message.body.strip().splitlines()[-1]
    assert f"result {result.value}" in line
    assert ("the watchdog will not press it again (POWER is a toggle)" in line) is held
    assert line.endswith(f"then run `soundtouch-watchdog release-speaker {SPEAKER}`") is held


@pytest.mark.parametrize(
    "result", [WedgeResult.DID_NOT_HOLD, WedgeResult.NOT_VERIFIED], ids=["did-not-hold", "not-verified"]
)
def test_a_report_still_owed_after_release_speaker_no_longer_says_the_speaker_is_held(result: WedgeResult) -> None:
    # A report stays owed while no notifier took it (mail delivery failing); release-speaker ends
    # the hold in between, so the report that goes out later says so instead of the manual step.
    released = _repairs(speaker=_record(result)).hold_released(SPEAKER)
    (report,) = owed_wedge_reports(released, names=NAMES, words=EVERY)
    message = with_wedge_reports(None, [report], site="home", tz=None)
    assert message is not None
    line = message.body.strip().splitlines()[-1]
    assert line.startswith(f"Kitchen ({SPEAKER}): POWER press at ")
    assert f"result {result.value}" in line
    assert "the watchdog will not press it again" not in line
    assert "release-speaker " not in line
    assert line.endswith("released since; it may be pressed again once that press's window ends")


@pytest.mark.parametrize(("result", "urgent"), [(WedgeResult.WOKE, True), (WedgeResult.HELD, False)])
def test_only_a_speaker_that_woke_makes_the_reports_urgent(result: WedgeResult, urgent: bool) -> None:
    reports = owed_wedge_reports(
        _repairs(speaker=_record(result), other=_record(WedgeResult.DID_NOT_HOLD)), names=NAMES, words=EVERY
    )
    message = with_wedge_reports(None, reports, site="home", tz=None)
    assert message is not None
    assert message.urgent is urgent
    assert message.subject == "[home] soundtouch-watchdog: 2 wedge repairs"


def test_a_delivery_marks_only_the_press_it_carried() -> None:
    carried = WedgeRepairKey(SPEAKER, T0)
    repairs = _repairs(speaker=_record(WedgeResult.HELD), other=_record(WedgeResult.HELD))
    marked = mark_wedge_reported(repairs, [carried])
    assert (marked.wedges[SPEAKER].reported, marked.wedges[OTHER].reported) == (True, False)
    newer = _repairs(speaker=_record(WedgeResult.HELD, at=T0 + 600))
    assert not mark_wedge_reported(newer, [carried]).wedges[SPEAKER].reported


def test_a_notifier_carries_the_reports_only_where_its_repairs_switch_is_on() -> None:
    reports = RepairReports(
        wedge=owed_wedge_reports(_repairs(speaker=_record(WedgeResult.HELD)), names=NAMES, words=EVERY)
    )
    on = with_routed_repairs(Routed(message=None), switches=NotifierSwitches(), reports=reports, site="home", tz=None)
    off = with_routed_repairs(
        Routed(message=None),
        switches=NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.REPAIRS}),
        reports=reports,
        site="home",
        tz=None,
    )
    assert on.wedge_repairs == (WedgeRepairKey(SPEAKER, T0),)
    assert on.message is not None
    assert (off.wedge_repairs, off.message) == ((), None)


def test_a_report_settles_when_a_carrier_took_it_or_nobody_carries_it() -> None:
    key = WedgeRepairKey(SPEAKER, T0)
    routed = {"email": Routed(message=None)}
    carried = with_routed_repairs(
        routed["email"],
        switches=NotifierSwitches(),
        reports=RepairReports(
            wedge=owed_wedge_reports(_repairs(speaker=_record(WedgeResult.HELD)), names=NAMES, words=EVERY)
        ),
        site="home",
        tz=None,
    )
    due = DueParts(wedge_repairs=frozenset({key}))
    assert settle({"email": carried}, taken={"email"}, due=due).wedge_repairs == {key}
    failed = settle({"email": carried}, taken=set(), due=due)
    assert (failed.wedge_repairs, failed.complete) == (frozenset(), False)
    assert settle(routed, taken=set(), due=due).wedge_repairs == {key}


def _outcome(state: StoredState) -> PassOutcome:
    return PassOutcome(
        kind=PassKind.STATION,
        now=T0,
        site=SiteReading(service=ServiceReading(ServiceStatus.UP), speakers=()),
        findings=(),
        folded=Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None),
        routed={},
        state=state,
        duration_s=0.0,
    )


def test_the_delivery_record_marks_a_settled_press_reported() -> None:
    loaded = replace(StoredState.fresh(), account_repairs=_repairs(speaker=_record(WedgeResult.HELD)))
    settled = Settled(
        alerts=frozenset(),
        recoveries=frozenset(),
        first_pass=False,
        corrupt=False,
        recovered=False,
        clock_repairs=frozenset(),
        account_repairs=frozenset(),
        complete=True,
        wedge_repairs=frozenset({WedgeRepairKey(SPEAKER, T0)}),
    )
    assert settled.anything
    state = recorded_state(
        loaded,
        _outcome(loaded),
        SendRecord(delivery=None, settled=settled, notices=CorruptNotices(), configured=()),
        at=T0 + 5,
        failing=FailingPasses(),
    )
    assert state.account_repairs.wedges[SPEAKER].reported
