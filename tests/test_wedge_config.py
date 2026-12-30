"""The wedge repair's settings, their load checks, and ``serve`` pressing through the composed presser.

``wedged`` is a repair kind of its own: off and a dry run unless listed with repair enabled and
both ``dry_run`` switches false, ``[watchdog.repair.wedged]`` holding its own. While it is listed the
load refuses a confirm hold of 0 and a repair budget below one press (three reads, the press and
both settles: 130 s at the default timeouts, after the clock step's share); ``serve`` and
``self-check`` refuse it when no notifier carries both the ``wedged`` alert and the repair reports;
a replaced state file starts latched. ``serve`` presses through the composed presser, end to end
over the in-process site.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from lib_layered_config import Config
from message_levels import every_message
from pydantic import ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.notifier_config import ACCOUNT_SHORT_UNROUTED, WEDGED_UNROUTED
from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    WedgedRepairSettings,
    load_watchdog_settings,
    one_press_s,
    pass_config,
    serve_config,
    state_file,
    wedge_repair_policy,
)
from soundtouch_watchdog.adapters.memory.account_fixtures import SERVICE, TARGET, account_site
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import FileStateStore, state_store_opener
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.composition import AppServices, build_testing, key_presser_for
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RepairMode
from soundtouch_watchdog.domain.wedge_repair import WedgePolicy, WedgeResult
from soundtouch_watchdog.domain.wedge_watch import WedgeWatchPolicy

if TYPE_CHECKING:
    from click.testing import CliRunner

    from soundtouch_watchdog.domain.account_repair import AccountRepairs

REACHABLE = "http://192.0.2.10:8000"
WEDGED_ONLY = ["wedged"]
#: Long enough for one slow pass (195 s at the default budgets) plus the default repair budget (150 s).
ROOMY = {"pass_deadline_s": 360}


def _repair(**repair: Any) -> dict[str, Any]:
    return {"enabled": True, "dry_run": False, "kinds": WEDGED_ONLY, **repair}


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


def _problems(repair: dict[str, Any], **sections: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _load(repair, **sections)
    return " ".join(str(refused.value).split())


# --- the switches -----------------------------------------------------------------------------------


def test_wedged_is_accepted_and_a_dry_run_until_its_own_switch_says_live() -> None:
    dry = _load(_repair()).repair
    live = _load(_repair(wedged={"dry_run": False})).repair
    assert dry.kinds == (FindingKind.WEDGED,)
    assert (dry.repairs_wedges, dry.presses_power) == (True, False)
    assert (live.repairs_wedges, live.presses_power) == (True, True)
    assert dry.repair_modes == ((FindingKind.WEDGED, RepairMode.DRY_RUN),)
    assert live.repair_modes == ((FindingKind.WEDGED, RepairMode.LIVE),)


@pytest.mark.parametrize(
    "repair",
    [
        _repair(enabled=False, wedged={"dry_run": False}),
        _repair(dry_run=True, wedged={"dry_run": False}),
        _repair(kinds=["clock-reset"], wedged={"dry_run": False}),
    ],
    ids=["off", "master-dry", "not-listed"],
)
def test_nothing_but_all_three_switches_presses(repair: dict[str, Any]) -> None:
    settings = _load(repair)
    assert not settings.repair.presses_power
    assert key_presser_for(settings) is None


def test_the_shipped_wedged_table_is_a_dry_run_with_a_five_second_settle_and_a_three_minute_wait() -> None:
    shipped = WedgedRepairSettings(dry_run=True, settle_s=5, look_every_s=60, press_after_s=180)
    assert WatchdogSettings().repair.wedged == shipped


@pytest.mark.parametrize("dry_run", [True, False])
def test_serve_looks_between_its_passes_as_the_settings_say(*, dry_run: bool) -> None:
    settings = _load(_repair(wedged={"dry_run": dry_run, "look_every_s": 90, "press_after_s": 240}))
    expected = WedgeWatchPolicy(look_every_s=90, press_after_s=240)
    assert serve_config(settings, notifiers=["email"]).wedge_watch == expected


@pytest.mark.parametrize("repair", [_repair(enabled=False), _repair(kinds=["clock-reset"])], ids=["off", "not-listed"])
def test_serve_never_looks_while_the_wedge_repair_is_off(repair: dict[str, Any]) -> None:
    assert serve_config(_load(repair), notifiers=["email"]).wedge_watch is None


def test_a_wait_shorter_than_one_look_interval_is_refused() -> None:
    problems = _problems(_repair(wedged={"look_every_s": 120, "press_after_s": 119}))
    assert "repair.wedged.press_after_s (119 s) must be at least repair.wedged.look_every_s (120 s)" in problems
    equal = _load(_repair(wedged={"look_every_s": 120, "press_after_s": 120}))
    assert equal.repair.wedged.press_after_s == 120


def test_the_pass_reads_the_wedge_policy_from_the_settings() -> None:
    settings = _load(_repair(wedged={"dry_run": False, "settle_s": 7}, window_s=7200, verify_after_s=[10, 90]))
    # A step that sent no key holds its speaker back one judging age: the last verify_after_s.
    expected = WedgePolicy(enabled=True, dry_run=False, window_s=7200, back_off_s=90, settle_s=7)
    assert wedge_repair_policy(settings) == expected
    assert pass_config(settings, notifiers=()).wedge_repair == expected
    assert pass_config(WatchdogSettings(), notifiers=()).wedge_repair.enabled is False


def test_a_live_presser_is_bounded_like_one_speaker_read() -> None:
    settings = _load(_repair(wedged={"dry_run": False}))
    presser = key_presser_for(settings)
    assert presser is not None
    assert presser.call_budget_s == settings.timeouts.speaker_budget_s


# --- what the load refuses ------------------------------------------------------------------------


def test_a_wedge_repair_without_a_confirm_hold_is_refused() -> None:
    problems = _problems(_repair(), alerts={"confirm_hold_s": 0})
    assert "repair.enabled with wedged in repair.kinds needs alerts.confirm_hold_s above 0" in problems


def test_one_press_is_three_reads_the_press_and_two_settles() -> None:
    assert one_press_s(WatchdogSettings()) == 130.0  # 4 x 30 s + 2 x 5 s
    settled = _load(_repair(wedged={"settle_s": 10}, repair_budget_s=140))
    assert one_press_s(settled) == 140.0  # 4 x 30 s + 2 x 10 s


@pytest.mark.parametrize(("budget", "refused"), [(129, True), (130, False)])
def test_the_budget_must_carry_one_press(budget: int, *, refused: bool) -> None:
    repair = _repair(repair_budget_s=budget)
    refusal = _refusal(repair)
    if refused:
        assert refusal is not None
        assert "to cover one press" in refusal
        assert "at least 130" in refusal
    else:
        assert refusal is None


@pytest.mark.parametrize(("budget", "refused"), [(159, True), (160, False)])
def test_a_dry_run_clock_re_read_counts_before_the_press(budget: int, *, refused: bool) -> None:
    # The clock step runs first; a dry-run clock re-read charges one speaker read (30 s).
    repair = _repair(kinds=["clock-reset", "wedged"], clock={"dry_run": True}, repair_budget_s=budget)
    refusal = _refusal(repair)
    if refused:
        assert refusal is not None
        assert "at least 160" in refusal
    else:
        assert refusal is None


def test_a_replaced_state_file_starts_latched_while_wedged_is_listed(tmp_path: Path) -> None:
    settings = _load(_repair(), state={"directory": str(tmp_path / "state")})
    store = state_store_opener()(settings, create=True)
    assert type(store).__name__ == "LatchingFileStateStore"
    unlisted = _load({"enabled": True, "kinds": ["clock-reset"]}, state={"directory": str(tmp_path / "s2")})
    assert type(state_store_opener()(unlisted, create=True)) is FileStateStore


# --- serve and self-check refuse a wedge repair whose alert or report reaches nobody -----------------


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
@pytest.mark.parametrize("ntfy", [{"muted_kinds": ["wedged"]}, {"repairs": False}], ids=["alert-muted", "reports-off"])
def test_a_wedge_repair_whose_alert_or_report_reaches_nobody_is_refused(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, *, command: list[str], ntfy: dict[str, Any]
) -> None:
    code, stderr = _cli(home_site, cli_runner, command, data=_data(tmp_path, repair=_repair(), ntfy=ntfy))
    assert code == 78  # EX_CONFIG
    said = " ".join(stderr.split())
    assert WEDGED_UNROUTED in said
    assert ACCOUNT_SHORT_UNROUTED not in said


# --- serve presses through the composed presser -------------------------------------------------------

T0 = 1_790_520_000
SITE_S = 600
SETUP = f'<nowPlaying deviceID="{TARGET.device_id}" source="SETUP"/>'.encode()
STANDBY = f'<nowPlaying deviceID="{TARGET.device_id}" source="STANDBY"/>'.encode()


def _serve_settings(tmp_path: Path, *, live: bool) -> WatchdogSettings:
    return WatchdogSettings(
        service_url=SERVICE,
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=SITE_S, station_pass_s=86_400, pass_deadline_s=360),
        alerts=AlertSettings(site="home", confirm_hold_s=300, min_interval_s=0),
        messages=every_message({"ntfy": {"start": False}}),
        state=StateSettings(directory=str(tmp_path / "state")),
        repair=RepairSettings(
            enabled=True, dry_run=False, kinds=(FindingKind.WEDGED,), wedged=WedgedRepairSettings(dry_run=not live)
        ),
    )


@dataclass
class Rig:
    """A serve loop over the account site with its target wedged."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock = field(default_factory=lambda: FakeClock(T0))
    waited: list[float] = field(default_factory=list[float])

    def run(self, *, minutes: int) -> SpyNotifier:
        """Run for about that long: the loop looks once a minute, so it waits once a minute."""
        notifier = SpyNotifier("ntfy")
        store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        ports = ServePorts(
            open_site=lambda: site_opener(transport=self.site.transport(), clock=self.clock)(self.settings),
            store=store,
            notifiers=(notifier,),
            clock=self.clock,
            key_presser=key_presser_for(self.settings, transport=self.site.transport()),
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=self.clock.monotonic)
        seams = ServeSeams(deadline=deadline, repair_wait=self.waited.append)
        loop = ServeLoop(ports, serve_config(self.settings, notifiers=["ntfy"]), seams=seams)
        loop.run(ClockedStop(self.clock, waits=minutes))
        return notifier

    def repairs(self) -> AccountRepairs:
        store = FileStateStore(state_file(self.settings.state), clock=self.clock, create=True)
        with store.lock():
            return store.load().account_repairs


def _no_exit(code: int) -> None:
    raise AssertionError(f"the pass deadline ended the process ({code})")


def _rig(tmp_path: Path, *, live: bool) -> Rig:
    site = account_site()
    speaker = site.speakers[TARGET.ip]
    speaker.now_playing = SETUP
    speaker.after_press = (200, STANDBY)
    return Rig(site=site, settings=_serve_settings(tmp_path, live=live))


def test_serve_presses_a_confirmed_wedge_once_and_reports_its_verdict(tmp_path: Path) -> None:
    rig = _rig(tmp_path, live=True)
    notifier = rig.run(minutes=22)
    assert rig.site.keys == [(TARGET.ip, "press", "POWER"), (TARGET.ip, "release", "POWER")]
    assert rig.waited == [5, 5]
    record = rig.repairs().wedges[TARGET.device_id]
    assert (record.result, record.reported) == (WedgeResult.HELD, True)
    assert any(f"{TARGET.name} ({TARGET.device_id}): POWER press at " in m.body for m in notifier.sent)


def test_serve_without_a_live_presser_reads_twice_and_presses_nothing(tmp_path: Path) -> None:
    rig = _rig(tmp_path, live=False)
    rig.run(minutes=22)
    assert rig.site.keys == []
    assert rig.waited == [5]
    assert rig.repairs().wedges[TARGET.device_id].result is WedgeResult.DRY_RUN


def test_config_md_quotes_the_wedged_refusal_as_the_code_says_it() -> None:
    config_md = (Path(__file__).resolve().parents[1] / "CONFIG.md").read_text(encoding="utf-8")
    assert " ".join(WEDGED_UNROUTED.split()) in " ".join(config_md.replace("> ", "").split())
