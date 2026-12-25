"""The load checks of an account repair: its share of ``repair.repair_budget_s``, and its alert.

A live account repair reserves one re-read, one adopt per button it writes and the settle before
it writes. A plan can write all six preset buttons (a wiped service copy), so the load refuses a
budget below that repair (after the clock step's share: one live clock speaker, or one dry-run
clock re-read) and names the budget, the pass deadline that budget needs and, when delivery
pushes that deadline past the interval, the pass interval too. A dry-run account repair reserves
what the live one would, so it is refused for want of time exactly where the live one would be;
it is not refused at load, ``serve`` warns at start. An account repair needs one notifier that
carries both its alert (no repair without an alert) and its repair reports (whoever gets the
alert must be told of a repair that failed), so ``serve`` and ``self-check`` refuse it otherwise,
a dry run included.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from lib_layered_config import Config
from pydantic import ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.notifier_config import ACCOUNT_SHORT_UNROUTED
from soundtouch_watchdog.adapters.config.watchdog import (
    RepairSettings,
    Timeouts,
    WatchdogSettings,
    budget_advice,
    load_watchdog_settings,
    one_live_account_repair_s,
    repair_warnings,
    serve_config,
)
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.memory.site import FakeSite

REACHABLE = "http://192.0.2.10:8000"
SERVICE = {"service_url": "http://192.0.2.10:8000"}
BOTH = ["account-short", "clock-reset"]
#: A six-button account repair at the default timeouts: re-read 60 s, six adopts 180 s, settle 5 s.
SIX_BUTTONS_S = 245
#: The deadline that budget needs: one slow pass (195 s) plus the budget, and one second.
ROOMY = {"pass_deadline_s": 441}
#: Both repairs live: one clock speaker (95 s) before the six-button account repair.
BOTH_LIVE_S = 340
#: The deadline 340 s needs, and the interval that deadline needs with 70 s of delivery after it.
BOTH_LIVE_INTERVALS = {"pass_deadline_s": 536, "site_pass_s": 607}
#: The least deadline the shipped 150 s budget loads with: one slow pass (195 s) plus 150 s, and one.
SHIPPED_BUDGET = {"pass_deadline_s": 346}


def _repair(**repair: Any) -> dict[str, Any]:
    return {"enabled": True, "dry_run": False, "speaker_service_url": REACHABLE, **repair}


def _live_accounts(**repair: Any) -> dict[str, Any]:
    return _repair(account={"dry_run": False}, **{"repair_budget_s": SIX_BUTTONS_S, **repair})


def _load(repair: dict[str, Any], **sections: Any) -> WatchdogSettings:
    watchdog = {**SERVICE, "intervals": ROOMY, **sections, "repair": repair}
    return load_watchdog_settings({"watchdog": watchdog}, resolve=lambda _host: ("192.0.2.10",))


def _problems(repair: dict[str, Any], **sections: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _load(repair, **sections)
    return str(refused.value)


# --- what one live account repair needs ---------------------------------------------------------


def test_one_live_account_repair_is_its_re_read_six_adopts_and_the_settle() -> None:
    # speaker 30 s + service call 30 s, six adopt calls of 30 s, settle 5 s.
    assert one_live_account_repair_s(Timeouts(), RepairSettings()) == float(SIX_BUTTONS_S)
    short = Timeouts(speaker_budget_s=20.0, service_call_budget_s=10.0)
    assert one_live_account_repair_s(short, RepairSettings(settle_s=8)) == 98.0


def test_the_default_budget_refuses_a_live_account_repair_naming_the_budget_and_the_deadline() -> None:
    # The shipped 150 s and 300 s: a repair of all six buttons needs 245 s and a 441 s deadline.
    problems = _problems(_repair(account={"dry_run": False}), intervals={})
    assert (
        "the live account repair (repair.dry_run and repair.account.dry_run false) needs repair.repair_budget_s "
        "(150 s) to cover a repair of all 6 preset buttons (245 s"
    ) in problems
    for key in ("timeouts.speaker_budget_s", "timeouts.service_call_budget_s", "repair.settle_s"):
        assert key in problems
    assert "6 adopt calls" in problems
    assert "at least 245, with intervals.pass_deadline_s at least 441" in problems
    assert "intervals.site_pass_s at least" not in problems
    assert "one wave of timeouts.max_parallel speakers" in problems


@pytest.mark.parametrize(("budget", "refused"), [(244, True), (245, False)])
def test_a_live_account_repair_s_budget_must_cover_six_buttons(budget: int, *, refused: bool) -> None:
    repair = _live_accounts(repair_budget_s=budget)
    if not refused:
        assert _load(repair).repair.repair_budget_s == budget
        return
    problems = _problems(repair)
    assert "(244 s) to cover a repair of all 6 preset buttons (245 s" in problems
    assert "at least 245" in problems


def test_both_repairs_live_need_one_clock_speaker_and_six_buttons_and_name_the_interval() -> None:
    # The account step gets what the clock step left: 95 s + 245 s at the defaults. The 536 s
    # deadline that needs, plus 70 s of delivery, ends past the 600 s interval.
    problems = _problems(_live_accounts(kinds=BOTH, repair_budget_s=150), intervals={})
    assert "(150 s) to cover a repair of all 6 preset buttons (245 s" in problems
    assert "after one live clock speaker (95 s" in problems
    assert (
        "at least 340, with intervals.pass_deadline_s at least 536 and intervals.site_pass_s at least 607" in problems
    )


def test_both_repairs_live_load_at_the_figures_the_refusal_names() -> None:
    loaded = _load(_live_accounts(kinds=BOTH, repair_budget_s=BOTH_LIVE_S), intervals=BOTH_LIVE_INTERVALS)
    assert loaded.repair.repair_budget_s == BOTH_LIVE_S
    short_interval = {**BOTH_LIVE_INTERVALS, "site_pass_s": 600}
    problems = _problems(_live_accounts(kinds=BOTH, repair_budget_s=BOTH_LIVE_S), intervals=short_interval)
    assert "must be shorter than intervals.site_pass_s (600)" in problems


def test_a_dry_run_clock_repair_s_re_read_counts_before_a_live_account_repair() -> None:
    # The dry clock step re-reads a reset speaker (30 s) from the same budget before the account step.
    dry_clock = {"dry_run": True}
    problems = _problems(_live_accounts(kinds=BOTH, clock=dry_clock))
    assert "after one dry-run clock re-read (30 s, timeouts.speaker_budget_s)" in problems
    assert "at least 275" in problems
    room = {"pass_deadline_s": 471}
    loaded = _load(_live_accounts(kinds=BOTH, clock=dry_clock, repair_budget_s=275), intervals=room)
    assert loaded.repair.repair_budget_s == 275


def test_a_live_account_repair_alone_loads_at_six_buttons() -> None:
    assert _load(_live_accounts()).repair.writes_accounts is True


# --- a plan the whole budget can never carry: what its alert says to raise ----------------------


def test_a_plan_no_budget_carries_names_the_budget_and_the_deadline_it_needs() -> None:
    # An account read in two waves needs 305 s for one button more than the six-button figure the
    # load sized: the budget, and the deadline that budget needs, by the load refusal's own rule.
    advice = budget_advice(_load(_live_accounts()))
    assert (
        advice(305.0)
        == "raise repair.repair_budget_s to cover it: at least 305, with intervals.pass_deadline_s at least 501"
    )


def test_a_plan_no_budget_carries_counts_the_clock_step_s_share_and_names_the_interval() -> None:
    # With both repairs live the account step gets what one clock speaker (95 s) leaves, so the
    # budget that carries 305 s is 400 s; its 596 s deadline plus delivery ends past the interval.
    advice = budget_advice(
        _load(_live_accounts(kinds=BOTH, repair_budget_s=BOTH_LIVE_S), intervals=BOTH_LIVE_INTERVALS)
    )
    said = advice(305.0)
    assert said.startswith("raise repair.repair_budget_s to cover it; after one live clock speaker (95 s")
    assert said.endswith(
        ": at least 400, with intervals.pass_deadline_s at least 596 and intervals.site_pass_s at least 667"
    )


# --- a dry-run account repair: warned of at start -----------------------------------------------


def test_the_home_site_s_three_keys_load_and_warn_that_a_clock_pass_leaves_too_little() -> None:
    # enabled, dry_run = false, both kinds: the clock repair is live, the account repair dry. 95 s
    # for one clock speaker and the 245 s a dry run reserves (what the live one would) exceed 150 s.
    settings = _load(_repair(kinds=BOTH), intervals=SHIPPED_BUDGET)
    assert (settings.repair.sets_clocks, settings.repair.writes_accounts) == (True, False)
    warnings = repair_warnings(settings)
    assert len(warnings) == 1
    warning = warnings[0]
    assert "repair.repair_budget_s (150 s)" in warning
    assert "a repair of all 6 preset buttons (245 s" in warning
    assert "after one live clock speaker (95 s" in warning
    assert "at least 340" in warning
    assert "intervals.pass_deadline_s at least 536 and intervals.site_pass_s at least 607" in warning
    assert serve_config(settings, notifiers=("ntfy",)).repair_warnings == (warning,)


@pytest.mark.parametrize(
    ("repair", "after", "least"),
    [
        (_repair(), "", 245),
        (_repair(kinds=BOTH, clock={"dry_run": True}), "after one dry-run clock re-read (30 s", 275),
        (_repair(dry_run=True, kinds=BOTH), "after one dry-run clock re-read (30 s", 275),
    ],
    ids=["account-only", "beside-a-dry-clock", "master-dry"],
)
def test_a_dry_run_account_repair_that_cannot_fit_six_buttons_is_warned_of(
    repair: dict[str, Any], after: str, least: int
) -> None:
    # A dry run reserves what the live one would, so a budget below that refuses it every pass it
    # is due: whether or not a live clock shares the budget, the start says so.
    warnings = repair_warnings(_load(repair, intervals=SHIPPED_BUDGET))
    assert len(warnings) == 1
    assert "a repair of all 6 preset buttons (245 s" in warnings[0]
    assert after in warnings[0]
    assert f"at least {least}" in warnings[0]


@pytest.mark.parametrize(
    ("repair", "intervals"),
    [
        (_repair(kinds=BOTH, repair_budget_s=BOTH_LIVE_S), BOTH_LIVE_INTERVALS),
        (_repair(kinds=["account-short"], repair_budget_s=SIX_BUTTONS_S), ROOMY),
        (_repair(kinds=["clock-reset"]), ROOMY),
        (_live_accounts(kinds=BOTH, repair_budget_s=BOTH_LIVE_S), BOTH_LIVE_INTERVALS),
        (_repair(kinds=BOTH, enabled=False), ROOMY),
    ],
    ids=["budget-covers-both", "account-only", "clock-only", "both-live", "repair-off"],
)
def test_no_warning_where_the_budget_covers_six_buttons_or_nothing_shares_it(
    repair: dict[str, Any], intervals: dict[str, int]
) -> None:
    assert repair_warnings(_load(repair, intervals=intervals)) == ()


# --- an account repair needs its alert to reach someone ------------------------------------------


def _cli(home_site: FakeSite, cli_runner: CliRunner, args: list[str], *, data: dict[str, Any]) -> tuple[int, str]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def no_loop(*_args: object, **_kwargs: object) -> NoReturn:
        # A refused serve never builds its loop; one that would start must not run here.
        raise AssertionError("serve would have started")

    def services() -> AppServices:
        testing = build_testing(site=home_site, host_addresses={})
        return dataclasses.replace(testing, get_config=get_config, serve_loop=no_loop)

    result = cli_runner.invoke(cli_mod.cli, args, obj=services)
    return result.exit_code, result.stderr


def _data(tmp_path: Path, *, repair: dict[str, Any], ntfy: dict[str, Any]) -> dict[str, Any]:
    messages = {"ntfy": ntfy}
    state = {"directory": str(tmp_path / "state")}
    watchdog = {**SERVICE, "intervals": ROOMY, "ntfy": {"topic": "watchdog-home"}, "messages": messages}
    return {"watchdog": {**watchdog, "state": state, "repair": repair}}


MUTED = {"muted_kinds": ["account-short"]}
NO_ALERTS = {"alerts": False}


@pytest.mark.parametrize("command", [["serve"], ["self-check"]])
@pytest.mark.parametrize("ntfy", [MUTED, NO_ALERTS], ids=["muted", "alerts-off"])
@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
def test_an_account_repair_whose_alert_reaches_nobody_is_refused(
    home_site: FakeSite,
    cli_runner: CliRunner,
    tmp_path: Path,
    *,
    command: list[str],
    ntfy: dict[str, Any],
    repair: dict[str, Any],
) -> None:
    code, stderr = _cli(home_site, cli_runner, command, data=_data(tmp_path, repair=repair, ntfy=ntfy))
    assert code == 78
    assert ACCOUNT_SHORT_UNROUTED in " ".join(stderr.split())


@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
def test_self_check_refuses_an_account_repair_when_no_notifier_is_configured(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, repair: dict[str, Any]
) -> None:
    # No notifier at all is something self-check only reports; the account-short alert then
    # reaches nobody, which the repair needs, so that is refused.
    data = _data(tmp_path, repair=repair, ntfy={})
    del data["watchdog"]["ntfy"]
    code, stderr = _cli(home_site, cli_runner, ["self-check"], data=data)
    assert code == 78
    assert ACCOUNT_SHORT_UNROUTED in " ".join(stderr.split())


@pytest.mark.parametrize(
    ("repair", "ntfy"),
    [(_repair(kinds=["clock-reset"]), MUTED), (_repair(enabled=False), MUTED), (_repair(), {})],
    ids=["clock-only", "repair-off", "alert-routed"],
)
def test_self_check_does_not_refuse_an_account_repair_it_cannot_starve(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, repair: dict[str, Any], ntfy: dict[str, Any]
) -> None:
    _code, stderr = _cli(home_site, cli_runner, ["self-check"], data=_data(tmp_path, repair=repair, ntfy=ntfy))
    assert ACCOUNT_SHORT_UNROUTED not in " ".join(stderr.split())


# --- the alert and the repair reports on one notifier -------------------------------------------
# A held alert is replaced by the repair report (a repair that held sends no alert at all), so a
# notifier that carries the alert but not the reports could see a preset changed and never hear of
# it. The notifier that carries the account-short alert must carry the reports too: the alert on
# one notifier and the reports on another leaves the first one told nothing.

EMAIL = {"smtp_hosts": ["smtp.test.com:587"], "from_address": "watchdog@test.com", "recipients": ["owner@test.com"]}
NO_REPORTS = {"repairs": False}


def _email_and_ntfy(
    tmp_path: Path, *, repair: dict[str, Any], email: dict[str, Any], ntfy: dict[str, Any]
) -> dict[str, Any]:
    data = _data(tmp_path, repair=repair, ntfy=ntfy)
    data["watchdog"]["messages"]["email"] = email
    return {**data, "email": EMAIL}


def _email_only(tmp_path: Path, *, repair: dict[str, Any], email: dict[str, Any]) -> dict[str, Any]:
    data = _email_and_ntfy(tmp_path, repair=repair, email=email, ntfy={})
    del data["watchdog"]["ntfy"]
    return data


@pytest.mark.parametrize("command", [["serve"], ["self-check"]])
@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
def test_an_account_repair_whose_reports_reach_no_notifier_is_refused(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, *, command: list[str], repair: dict[str, Any]
) -> None:
    # The only notifier carries the account-short alert with its repair reports switched off.
    code, stderr = _cli(home_site, cli_runner, command, data=_data(tmp_path, repair=repair, ntfy=NO_REPORTS))
    assert code == 78
    assert ACCOUNT_SHORT_UNROUTED in " ".join(stderr.split())


@pytest.mark.parametrize("command", [["serve"], ["self-check"]])
@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
def test_an_email_only_account_repair_with_its_reports_off_is_refused(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, *, command: list[str], repair: dict[str, Any]
) -> None:
    # Email alone, alerts on and repairs off: a repair that held would leave the owner without any
    # message about the changed preset, its alert being held and then dropped with the fault.
    code, stderr = _cli(home_site, cli_runner, command, data=_email_only(tmp_path, repair=repair, email=NO_REPORTS))
    assert code == 78
    assert ACCOUNT_SHORT_UNROUTED in " ".join(stderr.split())


@pytest.mark.parametrize("command", [["serve"], ["self-check"]])
@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
@pytest.mark.parametrize(
    ("email", "ntfy"), [(NO_REPORTS, MUTED), (MUTED, NO_REPORTS)], ids=["alert-by-email", "alert-by-ntfy"]
)
def test_an_account_repair_with_its_alert_and_its_reports_on_different_notifiers_is_refused(
    home_site: FakeSite,
    cli_runner: CliRunner,
    tmp_path: Path,
    *,
    command: list[str],
    repair: dict[str, Any],
    email: dict[str, Any],
    ntfy: dict[str, Any],
) -> None:
    data = _email_and_ntfy(tmp_path, repair=repair, email=email, ntfy=ntfy)
    code, stderr = _cli(home_site, cli_runner, command, data=data)
    assert code == 78
    assert ACCOUNT_SHORT_UNROUTED in " ".join(stderr.split())


@pytest.mark.parametrize("repair", [_repair(), _live_accounts()], ids=["dry-run", "live"])
def test_one_notifier_with_the_alert_and_the_reports_lets_the_account_repair_load(
    home_site: FakeSite, cli_runner: CliRunner, tmp_path: Path, repair: dict[str, Any]
) -> None:
    # Email carries both; ntfy carries neither the account-short alert nor the reports.
    data = _email_and_ntfy(tmp_path, repair=repair, email={}, ntfy={**MUTED, **NO_REPORTS})
    _code, stderr = _cli(home_site, cli_runner, ["self-check"], data=data)
    assert ACCOUNT_SHORT_UNROUTED not in " ".join(stderr.split())


def test_the_refusal_names_the_alert_the_reports_and_the_keys_to_change() -> None:
    for needed in ("one configured notifier", "account-short alert", "repair reports", "muted_kinds", "repairs on"):
        assert needed in ACCOUNT_SHORT_UNROUTED


# --- beside the wedge repair: a step that sent no key leaves the account step the rest -----------

#: Account repair and wedge repair listed together.
WEDGED_AND_ACCOUNT = ["account-short", "wedged"]
EVERY_KIND = ["account-short", "clock-reset", "wedged"]
#: A wedge step that sent no key shares the pass with the account step: one press (130 s) first.
PRESS_AND_SIX_S = 375
#: The deadline 375 s needs, and the interval that deadline needs with 70 s of delivery after it.
PRESS_AND_SIX_INTERVALS = {"pass_deadline_s": 571, "site_pass_s": 642}
#: One live clock speaker (95 s), one press (130 s) and six buttons (245 s).
EVERY_STEP_S = 470


@pytest.mark.parametrize("wedged", [{"dry_run": False}, {"dry_run": True}], ids=["wedged-live", "wedged-dry"])
def test_a_live_account_repair_beside_the_wedge_repair_needs_a_press_and_six_buttons(wedged: dict[str, Any]) -> None:
    # One refusal names the sum: a slow step that sent no key must not cost a due repair its pass.
    repair = _live_accounts(kinds=WEDGED_AND_ACCOUNT, wedged=wedged, repair_budget_s=PRESS_AND_SIX_S - 1)
    problems = _problems(repair, intervals=PRESS_AND_SIX_INTERVALS)
    assert "(374 s) to cover a repair of all 6 preset buttons (245 s" in problems
    assert "after one wedge step (130 s: 4 x timeouts.speaker_budget_s and 2 x repair.wedged.settle_s" in problems
    assert "at least 375" in problems
    assert "to cover one press" not in problems
    loaded = _load({**repair, "repair_budget_s": PRESS_AND_SIX_S}, intervals=PRESS_AND_SIX_INTERVALS)
    assert loaded.repair.repair_budget_s == PRESS_AND_SIX_S


def test_every_step_live_needs_the_clock_speaker_the_press_and_six_buttons() -> None:
    problems = _problems(_live_accounts(kinds=EVERY_KIND, wedged={"dry_run": False}), intervals={})
    assert "after one live clock speaker (95 s" in problems
    assert "after one wedge step (130 s" in problems
    assert (
        "at least 470, with intervals.pass_deadline_s at least 666 and intervals.site_pass_s at least 737" in problems
    )


def test_a_dry_run_account_repair_beside_the_wedge_repair_is_warned_of_with_the_press() -> None:
    settings = _load(_repair(kinds=WEDGED_AND_ACCOUNT), intervals=SHIPPED_BUDGET)
    (warning,) = repair_warnings(settings)
    assert "after one wedge step (130 s" in warning
    assert "at least 375" in warning


def test_a_plan_no_budget_carries_counts_the_wedge_step_s_share() -> None:
    advice = budget_advice(
        _load(
            _live_accounts(kinds=WEDGED_AND_ACCOUNT, repair_budget_s=PRESS_AND_SIX_S), intervals=PRESS_AND_SIX_INTERVALS
        )
    )
    said = advice(305.0)
    assert said.startswith("raise repair.repair_budget_s to cover it; after one wedge step (130 s")
    assert ": at least 435, " in said
