"""The delivery record marks an account repair report a carrier took, by compare and mark.

``recorded_state`` writes the marks over the state loaded again under the lock: only the record of
the repair the delivery carried is marked reported, so a newer repair of the account, made while
the message was out, stays owed.
"""

from __future__ import annotations

from dataclasses import replace

from soundtouch_watchdog.application.serve import SendRecord, recorded_state
from soundtouch_watchdog.application.state import CorruptNotices, FailingPasses, StoredState
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs
from soundtouch_watchdog.domain.account_report import AccountRepairKey
from soundtouch_watchdog.domain.policy import Folded
from soundtouch_watchdog.domain.readings import ServiceReading, ServiceStatus, SiteReading
from soundtouch_watchdog.domain.repair_types import RepairResult
from soundtouch_watchdog.domain.routing import Settled

ACCOUNT = "1000001"
T0 = 1_790_000_000
HELD = AccountRepairRecord(
    at=T0,
    result=RepairResult.HELD,
    target="F0F000000001",
    writes=(),
    before={"F0F000000001": ()},
    after={"F0F000000001": ()},
    pending_verify=(),
    detail="every speaker of the account holds the written buttons",
)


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


def _settled(*keys: AccountRepairKey) -> Settled:
    return Settled(
        alerts=frozenset(),
        recoveries=frozenset(),
        first_pass=False,
        corrupt=False,
        recovered=False,
        clock_repairs=frozenset(),
        complete=True,
        account_repairs=frozenset(keys),
    )


def _with(record: AccountRepairRecord) -> StoredState:
    return replace(StoredState.fresh(), account_repairs=AccountRepairs(records={ACCOUNT: record}, views={}))


def test_a_report_a_carrier_took_is_marked_reported() -> None:
    loaded = _with(HELD)
    state = recorded_state(
        loaded,
        _outcome(loaded),
        SendRecord(
            delivery=None, settled=_settled(AccountRepairKey(ACCOUNT, T0)), notices=CorruptNotices(), configured=()
        ),
        at=T0 + 5,
        failing=FailingPasses(),
    )
    assert state.account_repairs.records[ACCOUNT].reported


def test_a_newer_repair_made_while_the_message_was_out_stays_owed() -> None:
    newer = _with(replace(HELD, at=T0 + 600))
    state = recorded_state(
        newer,
        _outcome(_with(HELD)),
        SendRecord(
            delivery=None, settled=_settled(AccountRepairKey(ACCOUNT, T0)), notices=CorruptNotices(), configured=()
        ),
        at=T0 + 700,
        failing=FailingPasses(),
    )
    assert state.account_repairs.records[ACCOUNT].owes_report
