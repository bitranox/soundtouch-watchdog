"""The short repair's settings, their load checks, and ``serve`` storing through the composed storer.

``short`` is a repair kind of its own: accepted only beside ``account-short`` (its plan runs in the
account step, after the account repair), off and a dry run unless listed with repair enabled and
both ``dry_run`` switches false, ``[watchdog.repair.short]`` holding its own. While it is listed the
load sizes the repair budget by the larger of an adopt and a store of all six buttons (252.5 s at
the default timeouts, above the adopt's 245 s); ``serve`` and ``self-check`` refuse it when no
notifier carries both the ``short`` alert and the repair reports. ``serve`` stores through the
composed storer, end to end over the in-process site, with the account repair itself still dry.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from lib_layered_config import Config
from pydantic import ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.notifier_config import ACCOUNT_SHORT_UNROUTED, SHORT_UNROUTED
from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    AlertSettings,
    Intervals,
    MessagesSettings,
    RepairSettings,
    ShortRepairSettings,
    StateSettings,
    Timeouts,
    WatchdogSettings,
    account_repair_policy,
    load_watchdog_settings,
    one_live_short_repair_s,
    pass_config,
    repair_warnings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    ACCOUNT,
    SERVICE,
    SIX,
    TARGET,
    account_site,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.composition import AppServices, build_testing, preset_storer_for, writer_for
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RepairMode

if TYPE_CHECKING:
    from click.testing import CliRunner

    from soundtouch_watchdog.domain.account_repair import AccountRepairs

REACHABLE = "http://192.0.2.10:8000"
BOTH = ["account-short", "short"]
#: Long enough for one slow pass (195 s at the default budgets) plus a store of all six buttons.
ROOMY = {"pass_deadline_s": 450}


def _repair(**repair: Any) -> dict[str, Any]:
    return {"enabled": True, "dry_run": False, "kinds": BOTH, "speaker_service_url": REACHABLE, **repair}


def _load(repair: dict[str, Any], **sections: Any) -> WatchdogSettings:
    watchdog = {"service_url": REACHABLE, "intervals": ROOMY, **sections, "repair": repair}
    return load_watchdog_settings({"watchdog": watchdog}, resolve=lambda _host: ("192.0.2.10",))


def _refusal(repair: dict[str, Any], **sections: Any) -> str | None:
    # The load's refusal, flattened; None when it loads.
    try:
        _load(repair, **sections)
    except ValidationError as refused:
        return " ".join(str(refused).split())
    return None


# --- the switches -----------------------------------------------------------------------------------


def test_short_is_a_dry_run_until_its_own_switch_says_live_whatever_the_account_switch_says() -> None:
    dry = _load(_repair(account={"dry_run": False}, repair_budget_s=253)).repair
    live = _load(_repair(short={"dry_run": False}, repair_budget_s=253)).repair
    assert (dry.repairs_shorts, dry.stores_presets, dry.writes_accounts) == (True, False, True)
    assert (live.repairs_shorts, live.stores_presets, live.writes_accounts) == (True, True, False)
    assert dry.repair_modes == ((FindingKind.ACCOUNT_SHORT, RepairMode.LIVE), (FindingKind.SHORT, RepairMode.DRY_RUN))
    assert live.repair_modes == ((FindingKind.ACCOUNT_SHORT, RepairMode.DRY_RUN), (FindingKind.SHORT, RepairMode.LIVE))


@pytest.mark.parametrize(
    "repair",
    [
        _repair(enabled=False, short={"dry_run": False}, repair_budget_s=253),
        _repair(dry_run=True, short={"dry_run": False}, repair_budget_s=253),
        _repair(kinds=["account-short"], short={"dry_run": False}, repair_budget_s=253),
    ],
    ids=["off", "master-dry", "not-listed"],
)
def test_nothing_but_all_three_switches_stores(repair: dict[str, Any]) -> None:
    settings = _load(repair)
    assert not settings.repair.stores_presets
    assert preset_storer_for(settings) is None


def test_the_shipped_short_table_is_a_dry_run_and_short_is_not_listed() -> None:
    repair = WatchdogSettings().repair
    assert repair.short == ShortRepairSettings(dry_run=True)
    assert repair.kinds == (FindingKind.ACCOUNT_SHORT,)


def test_the_pass_plans_short_on_its_own_dry_run() -> None:
    settings = _load(_repair(short={"dry_run": False}, repair_budget_s=253))
    policy = account_repair_policy(settings)
    assert (policy.enabled, policy.dry_run, policy.short_dry_run) == (True, True, False)
    assert policy.plan is not None
    assert FindingKind.SHORT in policy.plan.kinds
    assert account_repair_policy(_load(_repair())).short_dry_run is True
    config = pass_config(settings, notifiers=())
    assert config.account_repair.policy == policy
    # The latch stops the preset repair, a store included.
    assert config.latch_words.stopped == "preset repair"


def test_a_live_storer_is_bounded_like_one_speaker_read_and_needs_no_live_writer() -> None:
    settings = _load(_repair(short={"dry_run": False}, repair_budget_s=253))
    storer = preset_storer_for(settings)
    assert storer is not None
    assert storer.call_budget_s == settings.timeouts.speaker_budget_s
    assert writer_for(settings) is None


# --- what the load refuses ------------------------------------------------------------------------


def test_a_store_of_six_buttons_is_the_re_read_six_stores_five_gaps_and_the_settle() -> None:
    settings = WatchdogSettings()
    assert one_live_short_repair_s(settings.timeouts, settings.repair) == 252.5  # 60 + 6 x 30 + 5 x 1.5 + 5
    # A store is bounded like one speaker read, never like a service call.
    quick = Timeouts(speaker_budget_s=20.0)
    assert one_live_short_repair_s(quick, settings.repair) == 182.5  # 50 + 6 x 20 + 5 x 1.5 + 5


def test_short_without_account_short_is_refused() -> None:
    # The short repair runs in the account repair's step, which runs only with account-short listed.
    refusal = _refusal(_repair(kinds=["short", "clock-reset"]))
    assert refusal is not None
    assert "short needs account-short listed too" in refusal


@pytest.mark.parametrize(("budget", "refused"), [(252, True), (253, False)])
def test_a_live_short_repair_s_budget_must_carry_a_store_of_six_buttons(budget: int, *, refused: bool) -> None:
    refusal = _refusal(_repair(short={"dry_run": False}, repair_budget_s=budget))
    if refused:
        assert refusal is not None
        assert "the live short repair (repair.dry_run and repair.short.dry_run false)" in refusal
        assert "a store of all 6 preset buttons by the short repair, live or dry (252.5 s:" in refusal
        assert "6 storePreset calls, 6 x timeouts.speaker_budget_s, 180 s; 5 gaps of 1.5 s, 7.5 s" in refusal
        assert "at least 253" in refusal
    else:
        assert refusal is None


@pytest.mark.parametrize(("budget", "refused"), [(252, True), (253, False)])
def test_a_live_account_repair_with_short_listed_dry_is_sized_by_the_store(budget: int, *, refused: bool) -> None:
    # One preset writer per pass: the larger of an adopt (245 s) and a store (252.5 s), not their sum.
    refusal = _refusal(_repair(account={"dry_run": False}, repair_budget_s=budget))
    if refused:
        assert refusal is not None
        assert "the live account repair (repair.dry_run and repair.account.dry_run false)" in refusal
        # The figure is the dry short repair's: the refusal says so, or an owner would switch the
        # account repair dry for a budget it never needed.
        assert "a store of all 6 preset buttons by the short repair, live or dry (252.5 s:" in refusal
        assert "at least 253" in refusal
    else:
        assert refusal is None


def test_a_live_account_repair_without_short_keeps_the_adopt_s_budget() -> None:
    assert _refusal(_repair(kinds=["account-short"], account={"dry_run": False}, repair_budget_s=245)) is None


def test_a_dry_run_names_the_store_it_could_not_carry() -> None:
    warnings = repair_warnings(_load(_repair(repair_budget_s=245)))
    assert len(warnings) == 1
    assert "a store of all 6 preset buttons by the short repair, live or dry (252.5 s:" in warnings[0]
    assert "which the dry-run short repair reserves as the live one would" in warnings[0]
    assert "at least 253" in warnings[0]
    assert repair_warnings(_load(_repair(repair_budget_s=253))) == ()


def test_a_short_repair_without_a_confirm_hold_is_refused() -> None:
    refusal = _refusal(_repair(), alerts={"confirm_hold_s": 0})
    assert refusal is not None
    assert "needs alerts.confirm_hold_s above 0" in refusal


# --- serve and self-check refuse a short repair whose alert or report reaches nobody -----------------


def _cli(home_site: FakeSite, cli_runner: CliRunner, args: list[str], *, data: dict[str, Any]) -> tuple[int, str]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def no_loop(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("serve would have started")

    def services() -> AppServices:
        testing = build_testing(site=home_site, host_addresses={})
        return dataclasses.replace(testing, get_config=get_config, serve_loop=no_loop)

    result = cli_runner.invoke(cli_mod.cli, args, obj=services)
    return result.exit_code, result.stderr


def _data(tmp_path: Path, *, repair: dict[str, Any], ntfy: dict[str, Any]) -> dict[str, Any]:
    watchdog = {"service_url": REACHABLE, "intervals": ROOMY, "ntfy": {"topic": "watchdog-home"}}
    state = {"directory": str(tmp_path / "state")}
    return {"watchdog": {**watchdog, "messages": {"ntfy": ntfy}, "state": state, "repair": repair}}


@pytest.mark.parametrize("command", [["serve"], ["self-check"]])
def test_a_short_repair_whose_alert_reaches_nobody_is_refused(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, *, command: list[str]
) -> None:
    data = _data(tmp_path, repair=_repair(), ntfy={"muted_kinds": ["short"]})
    code, stderr = _cli(home_site, cli_runner, command, data=data)
    assert code == 78  # EX_CONFIG
    said = " ".join(stderr.split())
    assert SHORT_UNROUTED in said
    assert ACCOUNT_SHORT_UNROUTED not in said


def test_config_md_quotes_the_short_refusal_as_the_code_says_it() -> None:
    config_md = (Path(__file__).resolve().parents[1] / "CONFIG.md").read_text(encoding="utf-8")
    assert " ".join(SHORT_UNROUTED.split()) in " ".join(config_md.replace("> ", "").split())


# --- serve stores through the composed storer -------------------------------------------------------

T0 = 1_790_520_000
SITE_S = 600


def _serve_settings(tmp_path: Path) -> WatchdogSettings:
    # The account repair stays dry: only the short repair's own switch is off.
    return WatchdogSettings(
        service_url=SERVICE,
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=450),
        alerts=AlertSettings(site="home", confirm_hold_s=300, min_interval_s=0),
        messages=MessagesSettings.model_validate({"ntfy": {"start": False}}),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=True,
            dry_run=False,
            kinds=(FindingKind.ACCOUNT_SHORT, FindingKind.SHORT),
            speaker_service_url=SERVICE,
            repair_budget_s=253,
            account=AccountRepairSettings(dry_run=True),
            short=ShortRepairSettings(dry_run=False),
        ),
    )


@dataclass
class Rig:
    """A serve loop over the account site, the target short of button 3, every copy whole."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock = field(default_factory=lambda: FakeClock(T0))
    waited: list[float] = field(default_factory=list[float])

    def run(self, *, passes: int) -> SpyNotifier:
        notifier = SpyNotifier("ntfy")
        store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        ports = ServePorts(
            open_site=lambda: site_opener(transport=self.site.transport(), clock=self.clock)(self.settings),
            store=store,
            notifiers=(notifier,),
            clock=self.clock,
            repair_writer=writer_for(self.settings, transport=self.site.transport()),
            preset_storer=preset_storer_for(self.settings, transport=self.site.transport()),
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        seams = ServeSeams(deadline=deadline, repair_wait=self.waited.append)
        loop = ServeLoop(ports, serve_config(self.settings, notifiers=["ntfy"]), seams=seams)
        loop.run(ClockedStop(self.clock, waits=passes - 1))
        return notifier

    def repairs(self) -> AccountRepairs:
        store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        with store.lock():
            return store.load().account_repairs


def _no_exit(code: int) -> None:
    raise AssertionError(f"the pass deadline ended the process ({code})")


def test_serve_stores_a_confirmed_short_through_the_composed_storer_with_the_account_repair_dry(
    tmp_path: Path,
) -> None:
    site = account_site()
    site.stored.update(dict.fromkeys(site.stored, stored_body(orion_rows())))
    site.speakers[TARGET.ip].presets = presets_body(tuple(p for p in SIX if p.slot != 3))
    site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()})
    rig = Rig(site=site, settings=_serve_settings(tmp_path))
    rig.run(passes=3)
    assert rig.site.stored_presets == [(TARGET.ip, 3)]
    assert rig.site.adopted == []
    assert rig.waited == [rig.settings.repair.settle_s]
    assert rig.repairs().records[ACCOUNT].kind is FindingKind.SHORT
