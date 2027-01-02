"""The account repair as the documents state it matches the code: its figures and its refusals.

The figures are read from the refusals the load itself gives at the default timeouts, and the
wordings from the constants the commands refuse with, so a document that states another figure or
another wording, or still says the pass does not run the repair, fails here.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from soundtouch_watchdog.adapters.cli import cli
from soundtouch_watchdog.adapters.cli.commands.accept import cli_accept
from soundtouch_watchdog.adapters.cli.commands.release_speaker import cli_release_speaker
from soundtouch_watchdog.adapters.cli.commands.repair import REPAIR_OFF, cli_repair, repair_not_live
from soundtouch_watchdog.adapters.cli.commands.repair_reset import cli_repair_reset
from soundtouch_watchdog.adapters.cli.commands.self_check import cli_self_check
from soundtouch_watchdog.adapters.cli.notifier_config import ACCOUNT_SHORT_UNROUTED
from soundtouch_watchdog.adapters.cli.state_file import say_waiting
from soundtouch_watchdog.adapters.config.watchdog import (
    WatchdogSettings,
    budget_advice,
    load_watchdog_settings,
    repair_warnings,
    serve_stop_latency_s,
)
from soundtouch_watchdog.application.pass_guard import SiteWaves
from soundtouch_watchdog.application.systemd_unit import timeout_stop_s
from soundtouch_watchdog.domain.findings import FindingKind

if TYPE_CHECKING:
    import click

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULTS = _ROOT / "src" / "soundtouch_watchdog" / "adapters" / "config" / "defaultconfig.d"
_URL = "http://192.0.2.10:8000"
_LEAST = re.compile(r"at least (\d+), with intervals\.pass_deadline_s at least (\d+)")


def _flat(text: str) -> str:
    # Documents wrap lines, comment them out and mark keys as code; compare words, not layout.
    return " ".join(text.replace("#", " ").replace("`", "").split())


_ACCOUNT_REPAIR_RELEASE = "0.2.0"


def _account_repair_release_notes() -> str:
    # The release that shipped the account repair, not [Unreleased]: every release empties that.
    text = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = f"## [{_ACCOUNT_REPAIR_RELEASE}]"
    assert heading in text, f"CHANGELOG.md has no {heading} section"
    return text.split(heading, 1)[1].split("\n## [", 1)[0]


def _refused_figures(clock: str | None, *, wifi: bool = False) -> tuple[str, ...]:
    # The budget and deadline the load names for a live account repair, beside the clock repair
    # live, dry, or not listed, with the Wi-Fi speakers sampled or not.
    kinds = ["account-short"] if clock is None else ["account-short", "clock-reset"]
    repair = {
        "enabled": True,
        "dry_run": False,
        "kinds": kinds,
        "speaker_service_url": _URL,
        "account": {"dry_run": False},
        "clock": {"dry_run": clock == "dry"},
    }
    with pytest.raises(ValueError, match="preset buttons") as refused:
        load_watchdog_settings({"watchdog": {"service_url": _URL, "repair": repair, "wifi": {"enabled": wifi}}})
    found = _LEAST.search(str(refused.value))
    assert found is not None
    site = re.search(r"intervals\.site_pass_s at least (\d+)", str(refused.value))
    return found.groups() if site is None else (*found.groups(), site.group(1))


def test_the_figures_are_the_loads_own() -> None:
    # The control: what the documents are held to.
    assert _refused_figures(None) == ("245", "441")
    assert _refused_figures("dry") == ("275", "471")
    assert _refused_figures("live") == ("340", "536", "607")
    assert _refused_figures("live", wifi=True) == ("340", "536", "637")


@pytest.mark.parametrize(
    ("document", "said"),
    [
        ("CONFIG.md", "pass_deadline_s {deadline} needs {sampled} instead of {site}"),
        ("CONFIG.md", "(deadline {deadline}, intervals.site_pass_s at least {site})"),
        ("61-watchdog-intervals.toml", "site_pass_s at least {site} ({sampled} with wifi.enabled)"),
        ("66-watchdog-repair.toml", "at least {site}). With wifi.enabled that site_pass_s is 30 s more ({sampled})"),
    ],
)
def test_the_documents_state_the_longer_site_pass_sampling_needs(document: str, said: str) -> None:
    _, deadline, site = _refused_figures("live")
    _, _, sampled = _refused_figures("live", wifi=True)
    folder = _ROOT if document.endswith(".md") else _DEFAULTS
    text = _flat((folder / document).read_text(encoding="utf-8"))
    assert said.format(deadline=deadline, site=site, sampled=sampled) in text


@pytest.mark.parametrize(
    ("document", "said"),
    [
        ("CONFIG.md", "({on:g} s instead of {off:g} s at the defaults)"),
        ("CONFIG.md", "then sets TimeoutStopSec={unit}"),
        ("INSTALL.md", "enabled on it is {more:g} s longer ({unit} s)"),
        ("docs/examples/compose.yaml", "switched on ({more:g} s to build the daily Wi-Fi report: {unit} s)"),
        (
            "skills/soundtouch-watchdog/references/install.md",
            "[watchdog.wifi] enabled (on, a stop may take {more:g} s longer)",
        ),
    ],
)
def test_the_documents_state_the_longer_stop_sampling_brings(document: str, said: str) -> None:
    off, on = (
        load_watchdog_settings({"watchdog": {"service_url": _URL, "wifi": {"enabled": sampled}}})
        for sampled in (False, True)
    )
    before, after = (serve_stop_latency_s(settings, site=SiteWaves()) for settings in (off, on))
    unit = timeout_stop_s(after, margin_s=on.service_manager.stop_margin_s)
    text = _flat((_ROOT / document).read_text(encoding="utf-8"))
    assert said.format(off=before, on=after, more=after - before, unit=unit) in text


def _press_figures(*, clock_dry_run: bool = False) -> tuple[str, ...]:
    # What listing wedged needs beside the clock repair, live or dry, at the default timeouts.
    repair = {
        "enabled": True,
        "dry_run": False,
        "kinds": ["clock-reset", "wedged"],
        "speaker_service_url": _URL,
        "clock": {"dry_run": clock_dry_run},
    }
    with pytest.raises(ValueError, match="to cover one press") as refused:
        load_watchdog_settings({"watchdog": {"service_url": _URL, "repair": repair}})
    found = _LEAST.search(str(refused.value).split("to cover one press", 1)[1])
    assert found is not None
    return found.groups()


def test_the_press_figures_are_the_loads_own() -> None:
    assert _press_figures() == ("225", "421")
    assert _press_figures(clock_dry_run=True) == ("160", "356")


def test_config_md_states_what_a_press_needs_beside_a_dry_run_clock_repair() -> None:
    budget, deadline = _press_figures(clock_dry_run=True)
    said = f"clock repair that is repair_budget_s at least {budget} s and intervals.pass_deadline_s at least {deadline}"
    assert said in _flat((_ROOT / "CONFIG.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("document", [_ROOT / "CONFIG.md", _ROOT / "CHANGELOG.md"], ids=["CONFIG.md", "CHANGELOG.md"])
def test_the_documents_state_what_a_press_needs_beside_the_live_clock_repair(document: Path) -> None:
    budget, deadline = _press_figures()
    said = f"repair_budget_s at least {budget} s and intervals.pass_deadline_s at least {deadline} s at the default"
    assert said in _flat(document.read_text(encoding="utf-8"))


def _figures() -> str:
    # The one sentence every document states the figures in, each figure beside what it is.
    budget, deadline = _refused_figures(None)
    dry_budget, dry_deadline = _refused_figures("dry")
    live_budget, live_deadline, site_pass = _refused_figures("live")
    return (
        f"{budget} s at the default timeouts, with intervals.pass_deadline_s at least {deadline}; beside a dry-run "
        f"clock repair {dry_budget} s (deadline {dry_deadline}); beside a live clock repair {live_budget} s "
        f"(deadline {live_deadline}, intervals.site_pass_s at least {site_pass})"
    )


@pytest.mark.parametrize(
    "document",
    [_ROOT / "CONFIG.md", _ROOT / "CHANGELOG.md", _DEFAULTS / "66-watchdog-repair.toml"],
    ids=["CONFIG.md", "CHANGELOG.md", "66-watchdog-repair.toml"],
)
def test_every_document_states_the_live_account_repair_s_figures(document: Path) -> None:
    assert _figures() in _flat(document.read_text(encoding="utf-8"))


def _rollback() -> str:
    return _account_repair_release_notes().split("### Rollback", 1)[1].split("\n### ", 1)[0]


def test_the_rollback_says_to_remove_the_table_the_previous_build_refuses() -> None:
    rollback = _flat(_rollback())
    assert "Remove the [watchdog.repair.account] table from your configuration before rolling back" in rollback
    assert "refuses the configuration (exit 78)" in rollback


def test_config_md_says_only_the_last_verify_after_s_is_used() -> None:
    text = _flat((_ROOT / "CONFIG.md").read_text(encoding="utf-8"))
    assert "Only the last entry of verify_after_s is used; the earlier ones are accepted and not read." in text


def test_the_changelog_names_the_latch_a_replaced_state_file_starts_with() -> None:
    assert "starts with automatic account repair latched off (state-replaced)" in _flat(_account_repair_release_notes())


@pytest.mark.parametrize("document", [_ROOT / "CONFIG.md", _ROOT / "CHANGELOG.md"], ids=["CONFIG.md", "CHANGELOG.md"])
def test_the_documents_say_the_reset_name_is_no_proof_and_a_repair_in_progress_needs_a_second_reset(
    document: Path,
) -> None:
    text = _flat(document.read_text(encoding="utf-8"))
    assert "not proof of identity" in text
    assert "then run repair-reset again" in text


def test_the_usage_page_commands_table_lines_up() -> None:
    # Every row of the commands table as wide as its header: a row one column narrower renders
    # the same but reads ragged in the source.
    lines = (_ROOT / "docs" / "usage.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Command "))
    end = next(i for i in range(start, len(lines)) if not lines[i].startswith("|"))
    assert {len(line) for line in lines[start:end]} == {len(lines[start])}


def test_the_usage_page_commands_table_lists_every_command_the_help_lists() -> None:
    lines = (_ROOT / "docs" / "usage.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Command "))
    rows = itertools.takewhile(lambda line: line.startswith("|"), lines[start + 2 :])
    documented = [row.split("|")[1].strip().strip("`") for row in rows]
    assert sorted(documented) == sorted(name for name, command in cli.commands.items() if not command.hidden)


@pytest.mark.parametrize("document", [_ROOT / "CONFIG.md", _ROOT / "CHANGELOG.md"], ids=["CONFIG.md", "CHANGELOG.md"])
def test_the_documents_quote_the_lock_wait_as_the_commands_say_it(
    document: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    say_waiting(Path("<path>"))
    said = capsys.readouterr().err.strip()
    assert _flat(said) in _flat(document.read_text(encoding="utf-8"))


def test_the_intervals_file_states_the_deadline_per_live_kind() -> None:
    text = _flat((_DEFAULTS / "61-watchdog-intervals.toml").read_text(encoding="utf-8"))
    _budget, deadline = _refused_figures(None)
    _clock_budget, clock_deadline, site_pass = _refused_figures("live")
    assert f"at least {deadline}" in text
    assert f"{clock_deadline} with site_pass_s at least {site_pass}" in text


@pytest.mark.parametrize(
    "wording",
    # 0.2.0 lists account-short only: its refusal of a live repair names the account writer alone.
    # The reason its unrouted refusal gave is that release's own; what it asks for is still the same.
    [ACCOUNT_SHORT_UNROUTED.split(": no account")[0], REPAIR_OFF, repair_not_live((FindingKind.ACCOUNT_SHORT,))],
    ids=["unrouted", "off", "dry"],
)
def test_the_changelog_quotes_each_refusal_as_the_code_says_it(wording: str) -> None:
    assert _flat(wording) in _flat(_account_repair_release_notes())


def test_the_changelog_quotes_the_budget_advice_as_the_code_says_it() -> None:
    advice = budget_advice(WatchdogSettings())(305.0)
    assert _flat(advice) in _flat(_account_repair_release_notes())


def test_config_md_quotes_the_notifier_refusal_as_the_code_says_it() -> None:
    assert _flat(ACCOUNT_SHORT_UNROUTED) in _flat((_ROOT / "CONFIG.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "document",
    [_ROOT / "CONFIG.md", _ROOT / "docs" / "alerts.md", _DEFAULTS / "66-watchdog-repair.toml"],
    ids=["CONFIG.md", "docs/alerts.md", "66-watchdog-repair.toml"],
)
def test_no_document_says_the_preset_repair_does_not_run(document: Path) -> None:
    text = _flat(document.read_text(encoding="utf-8")).lower()
    for stale in ("does not run it yet", "does not run the account repair yet", "planned for a later release"):
        assert stale not in text, stale


def _shared_figures(*, clock: bool, short: bool = False) -> tuple[str, ...]:
    # What listing wedged beside a live account repair needs: the press and six buttons in one pass,
    # after one live clock speaker when the clock repair is live too. With short listed the six
    # buttons are a store by the short repair (live or dry), which takes longer than six adopts.
    kinds = ["account-short", *(["short"] if short else []), *(["clock-reset"] if clock else []), "wedged"]
    repair = {
        "enabled": True,
        "dry_run": False,
        "kinds": kinds,
        "speaker_service_url": _URL,
        "account": {"dry_run": False},
    }
    with pytest.raises(ValueError, match="after one wedge step") as refused:
        load_watchdog_settings({"watchdog": {"service_url": _URL, "repair": repair}})
    found = _LEAST.search(str(refused.value))
    site = re.search(r"intervals\.site_pass_s at least (\d+)", str(refused.value))
    assert found is not None
    assert site is not None
    return (*found.groups(), site.group(1))


def test_the_shared_pass_figures_are_the_loads_own() -> None:
    assert _shared_figures(clock=False) == ("375", "571", "642")
    assert _shared_figures(clock=True) == ("470", "666", "737")
    assert _shared_figures(clock=False, short=True) == ("383", "579", "650")
    assert _shared_figures(clock=True, short=True) == ("478", "674", "745")


_COVERS = re.compile(
    r"at least (\d+) covers it, with intervals\.pass_deadline_s at least (\d+)"
    r" and intervals\.site_pass_s at least (\d+)"
)


def _warned_figures(*, clock: bool, short: bool) -> tuple[str, ...]:
    # What serve warns of for a dry-run account repair one second below each figure the load
    # refuses a live one by: the load accepts it (it writes nothing), and the warning names its own.
    budget, deadline, site_pass = _shared_figures(clock=clock, short=short)
    kinds = ["account-short", *(["short"] if short else []), *(["clock-reset"] if clock else []), "wedged"]
    repair = {
        "enabled": True,
        "dry_run": False,
        "kinds": kinds,
        "speaker_service_url": _URL,
        "repair_budget_s": int(budget) - 1,
    }
    intervals = {"pass_deadline_s": int(deadline) - 1, "site_pass_s": int(site_pass) - 1}
    settings = load_watchdog_settings({"watchdog": {"service_url": _URL, "repair": repair, "intervals": intervals}})
    warned = " ".join(repair_warnings(settings))
    assert "after one wedge step" in warned
    found = _COVERS.search(warned)
    assert found is not None, warned
    return found.groups()


@pytest.mark.parametrize("short", [False, True], ids=["without-short", "with-short"])
@pytest.mark.parametrize("clock", [False, True], ids=["clock-not-live", "clock-live"])
def test_serve_s_warning_for_a_dry_run_repair_names_the_figures_the_load_refuses_a_live_one_by(
    clock: bool, short: bool
) -> None:
    assert _warned_figures(clock=clock, short=short) == _shared_figures(clock=clock, short=short)


def test_config_md_states_what_a_press_and_the_short_repair_need_together() -> None:
    budget, deadline, site_pass = _warned_figures(clock=False, short=True)
    clock_budget, clock_deadline, clock_site_pass = _warned_figures(clock=True, short=True)
    said = (
        f"With short listed as well, the account step reserves a store of every button, so it needs "
        f"{budget} s ({deadline} s, {site_pass} s), and with the clock repair live too {clock_budget} s "
        f"({clock_deadline} s, {clock_site_pass} s)"
    )
    assert said in _flat((_ROOT / "CONFIG.md").read_text(encoding="utf-8"))


def test_the_repair_defaults_state_what_a_press_and_the_short_repair_need_together() -> None:
    budget, *_ = _warned_figures(clock=False, short=True)
    clock_budget, *_ = _warned_figures(clock=True, short=True)
    said = f"with short listed as well {budget} s ({clock_budget} s with the clock repair live too)"
    assert said in _flat((_DEFAULTS / "66-watchdog-repair.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("document", [_ROOT / "CONFIG.md", _ROOT / "CHANGELOG.md"], ids=["CONFIG.md", "CHANGELOG.md"])
def test_the_documents_state_what_a_press_and_a_live_account_repair_need_together(document: Path) -> None:
    budget, deadline, site_pass = _shared_figures(clock=False)
    clock_budget, clock_deadline, clock_site_pass = _shared_figures(clock=True)
    said = (
        f"beside a live account repair, repair_budget_s at least {budget} s (intervals.pass_deadline_s at least "
        f"{deadline} s, intervals.site_pass_s at least {site_pass} s), and with the clock repair live too "
        f"{clock_budget} s ({clock_deadline} s, {clock_site_pass} s)"
    )
    assert said in _flat(document.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "command",
    [cli_accept, cli_self_check, cli_repair, cli_repair_reset, cli_release_speaker],
    ids=["accept", "self-check", "repair", "repair-reset", "release-speaker"],
)
def test_the_help_of_every_state_command_names_a_state_file_this_user_may_not_read(command: click.Command) -> None:
    # Each refuses it with exit 78 by the same check, so each help says so in the same words.
    result = CliRunner().invoke(command, ["--help"])
    assert result.exit_code == 0, result.output
    assert "a state file another user owns or this user may not read" in _flat(result.output)
