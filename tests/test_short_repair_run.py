"""One ``short`` store against the in-process speakers and service: re-read, write ahead, store, settle.

The store runs through the account step as an adopt does (``run_repair``): the same budget, re-read,
precondition, write-ahead record and settle, the next regular pass judging every speaker of the
account. What differs is driven here: the write goes to the target's own ``storePreset``, stores
are spaced ``STORE_GAP_S`` apart, the short repair's own dry-run flag decides, the re-read refuses
a peer that no longer holds the station (the delete's own transient) while the target, which
lacks it by definition, is not asked, and the judgement needs the target's own button to hold
what was stored. The record keeps the kind it repaired, which names the alert it holds, and the
state file keeps that kind only for a store.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pydantic_core
import pytest

from soundtouch_watchdog.adapters.aftertouch.client import ServiceCallLimits
from soundtouch_watchdog.adapters.aftertouch.repair_writer import HttpRepairWriter
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    NOW,
    PEER,
    SERVICE,
    SIX,
    STREAMS,
    TARGET,
    account_site,
    orion_preset,
    orion_rows,
    presets_body,
    speaker_reading,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.preset_storer import HttpPresetStorer, preset_body
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.account_repair import (
    STORE_GAP_S,
    AccountRepairPorts,
    AccountRepairRun,
    run_repair,
)
from soundtouch_watchdog.application.site import read_address
from soundtouch_watchdog.application.state import StoredState
from soundtouch_watchdog.domain.account_repair import AccountRepairPolicy, AccountRepairs, judge_repair
from soundtouch_watchdog.domain.ahead_note import NotedTime
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair import RepairPlan
from soundtouch_watchdog.domain.repair_types import (
    AccountView,
    RefusalReason,
    RepairAction,
    RepairResult,
    RepairWrite,
    SpeakerView,
)
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from soundtouch_watchdog.application.site import SiteAccess
    from soundtouch_watchdog.domain.readings import Preset

FULL = orion_rows()
WHOLE = stored_body(FULL)
MIN_AGE_S = 70
#: One wave of re-reads (30 s speaker + 30 s service), one store (20 s, the storer's own bound, not
#: the adopt writer's 30 s) and the settle (5 s).
ONE_STORE_S = 85
ENDING = f"...{ACCOUNT[-4:]}"


def _without(*slots: int) -> tuple[Preset, ...]:
    return tuple(p for p in SIX if p.slot not in slots)


def _store_plan(*slots: int, from_peers: tuple[int, ...] = (), peer: tuple[Preset, ...] = SIX) -> RepairPlan:
    # The target lacks ``slots`` on the speaker; every copy holds them, and the peer holds ``peer``
    # (all six by default).
    lacking = slots or (3,)
    target = _without(*lacking)
    writes = tuple(
        RepairWrite(RepairAction.STORE, TARGET, row.slot, row.location, row.name) for row in FULL if row.slot in lacking
    )
    view = AccountView(
        NotedTime(NOW - 600),
        speakers={
            TARGET.device_id: SpeakerView(presets=target, stored=FULL, slot_since={}),
            PEER.device_id: SpeakerView(presets=peer, stored=FULL, slot_since={}),
        },
    )
    return RepairPlan(
        account=ACCOUNT,
        kind=FindingKind.SHORT,
        target=TARGET,
        writes=writes,
        planned_from=speaker_reading(TARGET, presets=target, rows=FULL),
        account_devices=(TARGET, PEER),
        quiet_view=view,
        from_peers=from_peers,
    )


class _Rig:
    """The account served with the target short of button 3 (or more), the repairs as saved, the waits."""

    def __init__(self, site: FakeSite, access: SiteAccess) -> None:
        self.site = site
        self.access = access
        self.saved: list[AccountRepairs] = []
        self.waited: list[float] = []

    def short_of(self, *slots: int) -> None:
        self.site.speakers[TARGET.ip].presets = presets_body(_without(*slots))

    def run(
        self,
        *,
        dry_run: bool = True,
        short_dry_run: bool = False,
        storer: bool = True,
        writer: bool = True,
        budget_s: float = 150.0,
    ) -> AccountRepairRun:
        limits = ServiceCallLimits(budget_s=30.0, max_body_bytes=65_536)
        adopts = HttpRepairWriter(SERVICE, timeout_s=5.0, limits=limits, transport=self.site.transport())
        stores = HttpPresetStorer(timeout_s=5.0, budget_s=20.0, transport=self.site.transport()) if storer else None
        ports = AccountRepairPorts(
            writer=adopts if writer else None, wait=self.waited.append, monotonic=ManualMonotonic(1000.0), storer=stores
        )
        policy = AccountRepairPolicy(
            enabled=True, dry_run=dry_run, window_s=21_600, plan=None, ending_chars=4, short_dry_run=short_dry_run
        )
        return AccountRepairRun(
            policy=policy,
            ending_width=4,
            budget_s=budget_s,
            whole_budget_s=600.0,
            budget_advice=lambda needed: f"raise it to {needed:g}",
            read_budget_s=30.0,
            service_budget_s=30.0,
            max_parallel=4,
            settle_s=5,
            quiet_s=180,
            site=self.access,
            clock=FixedClock(NOW),
            ports=ports,
            save=self.saved.append,
        )

    def posts(self) -> list[str]:
        return [request for request in self.site.requests if request.startswith("POST ")]


@pytest.fixture
def rig() -> Iterator[_Rig]:
    site = account_site()
    for device in (TARGET, PEER):
        site.stored[device.ip] = WHOLE
    with site_opener(transport=site.transport(), clock=FixedClock(NOW))(
        WatchdogSettings(service_url=SERVICE)
    ) as access:
        rig = _Rig(site, access)
        rig.short_of(3)
        yield rig


# --- live, dry and the gap ------------------------------------------------------------------------


def test_a_live_store_writes_ahead_stores_the_copy_s_bytes_and_settles(rig: _Rig) -> None:
    plan = _store_plan()
    result = run_repair(plan, rig.run(), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.NOT_VERIFIED
    assert rig.site.stored_presets == [(TARGET.ip, 3)]
    assert rig.site.store_bodies == [preset_body(plan.writes[0])]
    assert rig.waited == [5]
    assert [saved.records[ACCOUNT].result for saved in rig.saved] == [RepairResult.IN_PROGRESS]
    assert rig.saved[0].records[ACCOUNT].kind is FindingKind.SHORT
    record = result.repairs.records[ACCOUNT]
    assert (record.kind, record.pending_verify) == (
        FindingKind.SHORT,
        tuple(sorted((TARGET.device_id, PEER.device_id))),
    )
    assert result.outcome.detail == f"stored button 3 on {TARGET.name} of account {ENDING} (button 3 from its own copy)"
    assert not [post for post in rig.posts() if "adopt" in post]


def test_stores_are_spaced_by_the_gap_and_the_settle_follows_the_last(rig: _Rig) -> None:
    rig.short_of(3, 5)
    result = run_repair(_store_plan(3, 5, from_peers=(5,)), rig.run(), AccountRepairs.empty())
    assert rig.site.stored_presets == [(TARGET.ip, 3), (TARGET.ip, 5)]
    assert rig.waited == [STORE_GAP_S, 5]
    assert result.outcome.detail.endswith("(button 3 from its own copy; button 5 from the other speakers)")


@pytest.mark.parametrize(
    ("dry_run", "short_dry_run", "stored"),
    [(False, True, False), (True, False, True)],
    ids=["account-live-short-dry", "account-dry-short-live"],
)
def test_the_short_repair_s_own_dry_run_decides(rig: _Rig, *, dry_run: bool, short_dry_run: bool, stored: bool) -> None:
    result = run_repair(_store_plan(), rig.run(dry_run=dry_run, short_dry_run=short_dry_run), AccountRepairs.empty())
    assert bool(rig.site.stored_presets) is stored
    assert (result.outcome.result is RepairResult.DRY_RUN) is not stored


def test_a_dry_store_names_the_speaker_the_source_and_what_the_live_store_reserves(rig: _Rig) -> None:
    result = run_repair(_store_plan(), rig.run(short_dry_run=True, budget_s=ONE_STORE_S), AccountRepairs.empty())
    assert (rig.posts(), rig.saved, rig.waited) == ([], [], [])
    assert result.outcome.detail == (
        f"would store button 3 on {TARGET.name} of account {ENDING} (button 3 from its own copy) "
        f"(the live repair's {ONE_STORE_S} s fit the budget)"
    )


def test_a_store_plan_without_a_storer_runs_dry(rig: _Rig) -> None:
    result = run_repair(_store_plan(), rig.run(storer=False), AccountRepairs.empty())
    assert result.outcome.result is RepairResult.DRY_RUN
    assert rig.site.stored_presets == []


def test_an_adopt_plan_with_ports_that_carry_only_a_storer_runs_dry(rig: _Rig) -> None:
    # serve carries a storer and no writer while only the short repair is live: an adopt the
    # account policy calls live still has nothing to adopt through, and must not reach it.
    thin = orion_rows(3)
    for device in (TARGET, PEER):
        rig.site.stored[device.ip] = stored_body(thin)
    rig.short_of()
    row = FULL[2]
    view = AccountView(
        NotedTime(NOW - 600),
        speakers={
            TARGET.device_id: SpeakerView(presets=SIX, stored=thin, slot_since={}),
            PEER.device_id: SpeakerView(presets=SIX, stored=thin, slot_since={}),
        },
    )
    plan = replace(
        _store_plan(),
        kind=FindingKind.ACCOUNT_SHORT,
        writes=(RepairWrite(RepairAction.ADOPT, TARGET, 3, row.location, row.name),),
        planned_from=speaker_reading(TARGET, presets=SIX, rows=thin),
        quiet_view=view,
    )
    result = None
    raised: ValueError | None = None
    try:
        result = run_repair(plan, rig.run(dry_run=False, writer=False), AccountRepairs.empty())
    except ValueError as error:
        raised = error
    assert raised is None, f"the adopt reached ports without a writer: {raised}"
    assert result is not None
    assert result.outcome.result is RepairResult.DRY_RUN
    assert rig.site.adopted == []


def test_two_stores_reserve_the_gap_between_them(rig: _Rig) -> None:
    rig.short_of(3, 5)
    needed = 2 * ONE_STORE_S - 60 - 5 + STORE_GAP_S
    result = run_repair(_store_plan(3, 5), rig.run(budget_s=needed - 0.5), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.detail == f"needs {needed:g} s, {needed - 0.5:g} s left"
    assert run_repair(_store_plan(3, 5), rig.run(budget_s=needed), AccountRepairs.empty()).outcome.refusal is None


def test_a_store_that_reached_no_speaker_keeps_nothing_and_says_so(rig: _Rig) -> None:
    rig.site.store_answers(TARGET.ip, status=None)
    result = run_repair(_store_plan(), rig.run(), AccountRepairs.empty())
    refusal = result.outcome.refusal
    assert refusal is not None
    assert refusal.reason is RefusalReason.NOTHING_WRITTEN
    assert refusal.detail.startswith(f"nothing written to {TARGET.name}'s buttons: not-sent at button 3: ")
    assert result.repairs == AccountRepairs.empty()
    assert rig.saved[-1] == AccountRepairs.empty()


# --- the re-read ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("from_peers", "reason", "said"),
    [
        pytest.param(
            (), RefusalReason.NOT_QUIET, f"{PEER.name} changed since the account was last seen whole", id="own-copy"
        ),
        pytest.param(
            (3,), RefusalReason.ACCOUNT_DIVERGES, f"{PEER.name} does not hold Station 3 on button 3", id="from-peers"
        ),
    ],
)
def test_a_peer_that_lost_the_station_by_the_re_read_refuses_the_store(
    rig: _Rig, from_peers: tuple[int, ...], reason: RefusalReason, said: str
) -> None:
    # The delete's own transient: the peer still held it at the pass, no longer at the re-read. A
    # store from the peers needs every peer to hold it; one from the own copy is refused as a change.
    rig.site.speakers[PEER.ip].presets = presets_body(_without(3))
    result = run_repair(_store_plan(from_peers=from_peers), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert (result.outcome.refusal.reason, result.outcome.refusal.detail) == (reason, said)
    assert rig.site.stored_presets == []


def test_a_peer_lacking_the_button_since_the_pass_does_not_refuse_a_store_from_the_own_copy(rig: _Rig) -> None:
    # Both speakers lost button 3 while every copy holds it: the peer lacking it does not block.
    rig.site.speakers[PEER.ip].presets = presets_body(_without(3))
    result = run_repair(_store_plan(peer=_without(3)), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is None, result.outcome.refusal
    assert rig.site.stored_presets == [(TARGET.ip, 3)]


def test_a_peer_holding_another_station_at_the_re_read_refuses_a_store_from_the_own_copy(rig: _Rig) -> None:
    other = (*_without(3), orion_preset(3, STREAMS[0]))
    rig.site.speakers[PEER.ip].presets = presets_body(other)
    result = run_repair(_store_plan(peer=other), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.ACCOUNT_DIVERGES
    assert result.outcome.refusal.detail == f"{PEER.name} holds another station than Station 3 on button 3"
    assert rig.site.stored_presets == []


def test_a_peer_copy_that_lost_the_row_by_the_re_read_refuses_the_store(rig: _Rig) -> None:
    rig.site.stored[PEER.ip] = stored_body(orion_rows(3))
    result = run_repair(_store_plan(), rig.run(), AccountRepairs.empty())
    assert result.outcome.refusal is not None
    assert result.outcome.refusal.reason is RefusalReason.ACCOUNT_DIVERGES
    assert result.outcome.refusal.detail == f"{PEER.name}'s copy does not hold Station 3 on button 3"


# --- the judgement --------------------------------------------------------------------------------


def _judged(rig: _Rig, repairs: AccountRepairs) -> RepairResult:
    readings = {d.device_id: read_address(rig.access, (d,), service_up=True)[0] for d in (TARGET, PEER)}
    return judge_repair(repairs.records[ACCOUNT], readings, now=NOW + MIN_AGE_S, min_age_s=MIN_AGE_S).result


def test_a_store_the_share_carried_to_the_target_s_button_held(rig: _Rig) -> None:
    rig.site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()})
    assert _judged(rig, run_repair(_store_plan(), rig.run(), AccountRepairs.empty()).repairs) is RepairResult.HELD


def test_a_store_the_target_s_button_does_not_hold_did_not_hold(rig: _Rig) -> None:
    # Taken and kept nowhere: every copy still holds the station, the target's button does not.
    repairs = run_repair(_store_plan(), rig.run(), AccountRepairs.empty()).repairs
    assert _judged(rig, repairs) is RepairResult.DID_NOT_HOLD


# --- the record's kind ----------------------------------------------------------------------------


def test_a_store_record_holds_the_short_alert_of_every_speaker_of_the_account(rig: _Rig) -> None:
    repairs = run_repair(_store_plan(), rig.run(), AccountRepairs.empty()).repairs
    assert repairs.held_keys() == {AlertKey(FindingKind.SHORT, d.device_id) for d in (TARGET, PEER)}


def _store_file(tmp_path: Path) -> FileStateStore:
    store = FileStateStore(tmp_path / "state.json", clock=FixedClock(NOW), create=True)
    with store.lock():
        store.load()
    return store


def _saved(store: FileStateStore, repairs: AccountRepairs) -> dict[str, object]:
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=repairs))
    document = pydantic_core.from_json(store.path.read_bytes())
    return document["account_repairs"]["records"][ACCOUNT]


def test_a_store_record_keeps_its_kind_through_a_reload_and_an_adopt_s_file_names_none(
    rig: _Rig, tmp_path: Path
) -> None:
    repairs = run_repair(_store_plan(), rig.run(), AccountRepairs.empty()).repairs
    store = _store_file(tmp_path)
    assert _saved(store, repairs).get("kind") == "short"
    with store.lock():
        assert store.load().account_repairs == repairs
    adopt = replace(repairs, records={ACCOUNT: replace(repairs.records[ACCOUNT], kind=FindingKind.ACCOUNT_SHORT)})
    assert "kind" not in _saved(store, adopt)


def test_a_record_of_a_kind_no_preset_repair_puts_right_is_corrupt(rig: _Rig, tmp_path: Path) -> None:
    repairs = run_repair(_store_plan(), rig.run(), AccountRepairs.empty()).repairs
    store = _store_file(tmp_path)
    _saved(store, repairs)
    document = pydantic_core.from_json(store.path.read_bytes())
    document["account_repairs"]["records"][ACCOUNT]["kind"] = "wedged"
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice is not None
    assert loaded.account_repairs.records == {}


def test_a_store_the_speaker_answered_with_an_error_is_not_reported_stored(rig: _Rig) -> None:
    errors = b'<errors deviceID="F0F000000001"><error name="CLIENT_XML_ERROR">invalid preset</error></errors>'
    rig.site.store_answers(TARGET.ip, body=errors)
    result = run_repair(_store_plan(), rig.run(), AccountRepairs.empty())
    # It may have written, so the next pass judges it; the report says nothing was stored.
    assert result.outcome.result is RepairResult.NOT_VERIFIED
    assert result.outcome.detail == (
        f"stored nothing on {TARGET.name} of account {ENDING}; stopped at button 3: "
        "POST /storePreset button 3: the speaker answered an error (CLIENT_XML_ERROR)"
    )
