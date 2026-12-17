"""One account window rule for the preset repair and the POWER press.

The account repair refuses an account its last repair still holds back, and a press refuses a
speaker whose account's last preset repair does. Both ask the same record the same question
(:meth:`~soundtouch_watchdog.domain.account_repair.AccountRepairRecord.holds_account`), so for
every record the two answers agree; only the report owed stays the account repair's own concern.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.domain.account_repair import AccountRepairPolicy, AccountRepairRecord, AccountRepairs
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.wedge_repair import WedgePolicy

NOW = 1_790_519_120
TARGET = "F0F000000001"
ACCOUNT = "ACCOUNT-0001"
LIVE = WedgePolicy(enabled=True, dry_run=False, window_s=21_600, back_off_s=70, settle_s=5)


def _record(result: RepairResult, *, at: int, pending: bool) -> AccountRepairRecord:
    return AccountRepairRecord(
        at=at,
        result=result,
        target=TARGET,
        writes=(),
        before={TARGET: ()} if pending else {},
        after={},
        pending_verify=(TARGET,) if pending else (),
        detail="",
        reported=True,
    )


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry"])
@pytest.mark.parametrize(
    ("result", "age_s", "pending"),
    [
        (RepairResult.IN_PROGRESS, 10**7, False),
        (RepairResult.NOT_VERIFIED, LIVE.window_s, True),
        (RepairResult.HELD, LIVE.window_s - 1, False),
        (RepairResult.HELD, LIVE.window_s, False),
        (RepairResult.DRY_RUN, 0, False),
        (RepairResult.DRY_RUN, LIVE.window_s, False),
    ],
    ids=["in-progress", "awaits-verify", "in-window", "window-ended", "dry-run", "dry-run-ended"],
)
def test_the_account_repair_and_the_press_hold_an_account_back_by_one_rule(
    result: RepairResult, age_s: int, pending: bool, dry_run: bool
) -> None:
    record = _record(result, at=NOW - age_s, pending=pending)
    repairs = AccountRepairs(records={ACCOUNT: record}, views={})
    account_policy = AccountRepairPolicy(
        enabled=True, dry_run=dry_run, window_s=LIVE.window_s, plan=None, ending_chars=4
    )
    held = ACCOUNT in repairs.held_back(now=NOW, policy=account_policy)
    pressed = repairs.press_problem(TARGET, ACCOUNT, now=NOW, policy=replace(LIVE, dry_run=dry_run)) is not None
    assert held is pressed
