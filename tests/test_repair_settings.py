"""The ``[watchdog.repair]`` settings: off and dry run unless both switches say live, parsed once.

M3 plan Task 2. Repair is the one place the watchdog may write, so what these settings refuse is a
guard of its own: a speaker-reachable URL the speakers cannot follow (G3b), repair without a
confirm hold (G3d), a pass deadline that cannot cover a slow read plus the repair phase (C2 row 9),
a quiet period no longer than the last verify read, any kind other than ``account-short`` and
``clock-reset``, and a ``[watchdog.repair.clock]`` value that could inject into the speaker's shell.
A clock-only repair (no ``account-short``) needs neither the URL nor the confirm hold.
"""

from __future__ import annotations

import dataclasses
import re
import socket
import threading
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from conftest import runs_as_root
from lib_layered_config import Config
from pydantic import ValidationError

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import (
    AccountRepairSettings,
    ClockRepairSettings,
    NameLookupUnavailableError,
    RepairSettings,
    SettingsTryAgainError,
    WatchdogSettings,
    load_watchdog_settings,
    pass_config,
    repair_plan_settings,
    resolve_host,
    serve_config,
)
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore, serve_instance_lock
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import RepairMode, RepairPlanSettings, ServiceOrigin

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.memory.site import FakeSite

SERVICE = {"service_url": "http://192.0.2.10:8000"}
#: Long enough for one slow pass (195 s at the default budgets) plus the default repair budget (150 s).
ROOMY_DEADLINE = {"pass_deadline_s": 360}
REACHABLE = "http://192.0.2.10:8000"
REPAIR_FILE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "66-watchdog-repair.toml"
)
_NOW = 1_790_519_120
BUDGET_S = WatchdogSettings().repair.resolve_budget_s


def _no_lookup(host: str) -> Sequence[str]:
    raise AssertionError(f"resolved {host!r}, which this test does not expect")


def _settings(
    repair: dict[str, Any], *, resolve: Callable[[str], Sequence[str]] = _no_lookup, **sections: Any
) -> WatchdogSettings:
    watchdog = {**SERVICE, "intervals": ROOMY_DEADLINE, **sections, "repair": repair}
    return load_watchdog_settings({"watchdog": watchdog}, resolve=resolve)


def _problems(repair: dict[str, Any], *, resolve: Callable[[str], Sequence[str]] | None = None, **sections: Any) -> str:
    # The default resolver answers a reachable address: a resolver that fails when called would
    # read as a refusal (see _Lookups).
    with pytest.raises(ValidationError) as refused:
        _settings(repair, resolve=resolve or _Lookups(), **sections)
    return str(refused.value)


def _live(**repair: Any) -> dict[str, Any]:
    return {"enabled": True, "dry_run": False, "speaker_service_url": REACHABLE, **repair}


# --- defaults ----------------------------------------------------------------------------------


def test_repair_is_off_and_a_dry_run_by_default() -> None:
    # Switching repair on gives a dry run first: a live write needs dry_run = false said as well.
    repair = WatchdogSettings().repair
    assert (repair.enabled, repair.dry_run) == (False, True)
    assert repair.kinds == (FindingKind.ACCOUNT_SHORT,)
    assert (repair.window_s, repair.quiet_s, repair.settle_s) == (21_600, 180, 5)
    assert repair.verify_after_s == (10, 70)
    assert repair.repair_budget_s == 150
    assert repair.speaker_service_url == ""


def test_each_kind_has_its_own_dry_run_and_account_repair_stays_dry_by_default() -> None:
    # The master switch alone makes the clock repair live; the account repair, which writes
    # account-wide, needs its own dry_run = false as well.
    both = (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET)
    master = RepairSettings(enabled=True, dry_run=False, kinds=both, speaker_service_url=REACHABLE)
    assert (master.account.dry_run, master.clock.dry_run) == (True, False)
    assert (master.writes_accounts, master.sets_clocks) == (False, True)


@pytest.mark.parametrize(
    ("master_dry", "account_dry", "writes"),
    [(False, False, True), (True, False, False), (False, True, False), (True, True, False)],
)
def test_account_repair_writes_only_when_neither_dry_run_holds_it(
    master_dry: bool, account_dry: bool, writes: bool
) -> None:
    repair = RepairSettings(
        enabled=True,
        dry_run=master_dry,
        kinds=(FindingKind.ACCOUNT_SHORT,),
        account=AccountRepairSettings(dry_run=account_dry),
        speaker_service_url=REACHABLE,
    )
    assert repair.writes_accounts is writes


@pytest.mark.parametrize(
    ("enabled", "kinds"),
    [(False, (FindingKind.ACCOUNT_SHORT,)), (True, (FindingKind.CLOCK_RESET,))],
    ids=["repair-off", "account-short-not-listed"],
)
def test_a_live_account_switch_writes_nothing_while_the_kind_is_not_repaired(
    enabled: bool, kinds: tuple[FindingKind, ...]
) -> None:
    live = AccountRepairSettings(dry_run=False)
    repair = RepairSettings(enabled=enabled, dry_run=False, kinds=kinds, account=live, speaker_service_url=REACHABLE)
    assert repair.writes_accounts is False


def test_the_clock_s_own_dry_run_holds_the_clock_repair_dry_under_a_live_master() -> None:
    repair = {**CLOCK_ONLY, "clock": {"dry_run": True}}
    settings = _settings(repair)
    assert settings.repair.sets_clocks is False
    assert pass_config(settings, notifiers=("email",)).clock_repair.dry_run is True
    live = _settings(CLOCK_ONLY)
    assert pass_config(live, notifiers=("email",)).clock_repair.dry_run is False


_BOTH = (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET)
_ACCOUNT, _CLOCK = _BOTH
_LIVE, _DRY = RepairMode.LIVE, RepairMode.DRY_RUN


@pytest.mark.parametrize(
    ("repair", "modes"),
    [
        ({}, ()),
        ({"enabled": True}, ((_ACCOUNT, _DRY),)),
        ({"enabled": True, "dry_run": False, "kinds": _BOTH}, ((_ACCOUNT, _DRY), (_CLOCK, _LIVE))),
        (
            {
                "enabled": True,
                "dry_run": False,
                "kinds": (FindingKind.CLOCK_RESET, FindingKind.ACCOUNT_SHORT),
                "account": AccountRepairSettings(dry_run=False),
                "clock": ClockRepairSettings(dry_run=True),
            },
            ((_ACCOUNT, _LIVE), (_CLOCK, _DRY)),
        ),
    ],
    ids=["off", "master-dry", "master-live-account-dry", "account-live-clock-dry"],
)
def test_serve_runs_with_each_listed_kind_s_effective_mode(
    repair: dict[str, Any], modes: tuple[tuple[FindingKind, RepairMode], ...]
) -> None:
    # Built without validation: an enabled account repair would otherwise need a resolvable URL.
    settings = WatchdogSettings().model_copy(update={"repair": RepairSettings().model_copy(update=repair)})
    got = serve_config(settings, notifiers=("email",)).repair_modes
    assert got == modes
    # The members themselves, not their spellings: a member of a str enum compares equal to its
    # value, so only the types tell a kind and a mode from two strings.
    assert [(type(kind), type(mode)) for kind, mode in got] == [(FindingKind, RepairMode)] * len(modes)


def test_the_shipped_repair_file_and_the_home_site_s_three_keys_load_unchanged() -> None:
    # A config written before each kind had its own dry_run loads as it did: the master switch
    # still makes the clock repair live, and the account repair stays a dry run.
    shipped = tomllib.loads(REPAIR_FILE.read_text(encoding="utf-8"))["watchdog"]["repair"]
    assert RepairSettings(**shipped) == RepairSettings()
    home = _settings(_live(kinds=["account-short", "clock-reset"]))
    assert home.repair.sets_clocks is True
    assert home.repair.writes_accounts is False


def test_a_live_repair_with_a_reachable_url_loads() -> None:
    repair = _settings(_live()).repair
    assert (repair.enabled, repair.dry_run, repair.speaker_service_url) == (True, False, REACHABLE)


# --- kinds -------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["unreachable", "no-such-kind"])
def test_a_kind_no_repair_can_fix_is_refused(kind: str) -> None:
    # No write can fix these.
    assert "repair.kinds" in _problems(_live(kinds=["account-short", kind]))


def test_disagrees_is_still_refused_naming_the_kinds_that_can_be_repaired() -> None:
    # disagrees is a person's choice (correction 9) that a wrong write would spread account-wide.
    problems = _problems(_live(kinds=["account-short", "disagrees"]))
    assert "repair.kinds" in problems
    assert "only account-short, clock-reset, short and wedged can be repaired, not disagrees" in problems


def test_short_is_accepted_beside_account_short() -> None:
    kinds = _settings(_live(kinds=["account-short", "short"])).repair.kinds
    assert kinds == (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)


def test_account_short_alone_is_accepted() -> None:
    assert _settings(_live(kinds=["account-short"])).repair.kinds == (FindingKind.ACCOUNT_SHORT,)


def test_clock_reset_may_be_enabled_for_repair() -> None:
    kinds = _settings(_live(kinds=["account-short", "clock-reset"])).repair.kinds
    assert kinds == (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET)


# --- a clock-only repair (Q2, owner 2026-10-16) ------------------------------------------------

#: Repair on for clock-reset alone: no account-short, so nothing is written to the service.
CLOCK_ONLY = {"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}


def test_a_clock_only_repair_needs_no_speaker_service_url() -> None:
    # The URL is where account-short's adopt is judged against; the clock is set over ssh.
    assert _settings(CLOCK_ONLY).repair.speaker_service_url == ""


def test_a_clock_only_repair_never_resolves_a_leftover_speaker_service_url() -> None:
    # Only the account-short repair reads the URL: a clock-only start must not wait on DNS for it,
    # nor exit 75 while the resolver is down.
    lookups = _Lookups()
    url = "http://aftertouch.lan:8000"
    for dry_run in (True, False):
        settings = _settings({**CLOCK_ONLY, "dry_run": dry_run, "speaker_service_url": url}, resolve=lookups)
        assert settings.repair.speaker_service_url == url
    assert lookups.asked == []


def test_listing_account_short_beside_the_clock_resolves_the_speaker_service_url_again() -> None:
    lookups = _Lookups()
    repair = {
        **CLOCK_ONLY,
        "kinds": ["clock-reset", "account-short"],
        "speaker_service_url": "http://aftertouch.lan:8000",
    }
    _settings(repair, resolve=lookups)
    assert lookups.asked == ["aftertouch.lan"]


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "live"])
def test_an_enabled_repair_that_lists_no_kind_is_refused_by_its_key(dry_run: bool) -> None:
    # Such a repair is switched on and repairs nothing, while serve and self-check call it on.
    problems = _problems({"enabled": True, "dry_run": dry_run, "kinds": []})
    assert "repair.kinds" in problems
    assert "is empty while repair.enabled is true: a repair with no kind repairs nothing" in problems


def test_an_enabled_repair_that_lists_no_kind_is_not_told_that_it_lists_account_short() -> None:
    problems = _problems({"enabled": True, "kinds": []})
    assert "1 validation error" in problems
    assert "speaker_service_url" not in problems


def test_a_refused_kind_does_not_hide_what_is_wrong_with_the_speaker_service_url() -> None:
    problems = _problems({"enabled": True, "kinds": [], "speaker_service_url": "http://127.0.0.1:8000"})
    assert "repair.kinds" in problems
    assert "repair.speaker_service_url" in problems


def test_a_disabled_repair_may_list_no_kind() -> None:
    assert _settings({"enabled": False, "kinds": []}).repair.kinds == ()


#: A read bound long enough that the shipped repair budget (150 s) is one read and no more.
LONG_READS = {"speaker_budget_s": 150.0}
#: Room for one slow pass at LONG_READS plus a budget of up to a few hundred seconds.
LONG_READ_INTERVALS = {"pass_deadline_s": 1200, "site_pass_s": 3600}


@pytest.mark.parametrize(
    "repair",
    [CLOCK_ONLY, {**CLOCK_ONLY, "kinds": ["clock-reset", "account-short"], "speaker_service_url": REACHABLE}],
    ids=["clock-only", "beside-a-dry-account-repair"],
)
def test_a_dry_run_clock_repair_s_budget_must_outlast_one_clock_read(repair: dict[str, Any]) -> None:
    # The step's budget starts before its first re-read and a read starts only while what is left
    # covers it: a budget no longer than one read never re-reads, so the dry run records nothing.
    dry = {**repair, "dry_run": True, "repair_budget_s": 150}
    problems = _problems(dry, intervals=LONG_READ_INTERVALS, timeouts=LONG_READS)
    assert (
        "repair.enabled with clock-reset in repair.kinds needs repair.repair_budget_s (150 s) longer than one "
        "clock re-read (timeouts.speaker_budget_s, 150 s)"
    ) in problems
    assert "at least 151" in problems
    one_more = {**dry, "repair_budget_s": 151}
    loaded = _settings(one_more, intervals=LONG_READ_INTERVALS, timeouts=LONG_READS)
    assert loaded.repair.repair_budget_s == 151


def test_a_clock_only_repair_needs_no_confirm_hold() -> None:
    # The hold keeps a repair from reverting a deliberate preset change; a clock has none.
    assert _settings(CLOCK_ONLY, alerts={"confirm_hold_s": 0}).alerts.confirm_hold_s == 0


def test_adding_account_short_to_a_clock_repair_brings_back_the_speaker_service_url_refusal() -> None:
    problems = _problems({**CLOCK_ONLY, "kinds": ["clock-reset", "account-short"]})
    assert "repair.speaker_service_url" in problems
    assert "is required while repair.enabled is true and repair.kinds lists account-short" in problems


def test_adding_account_short_to_a_clock_repair_brings_back_the_confirm_hold_refusal() -> None:
    repair = {**CLOCK_ONLY, "kinds": ["clock-reset", "account-short"], "speaker_service_url": REACHABLE}
    problems = _problems(repair, alerts={"confirm_hold_s": 0})
    assert "repair.enabled needs alerts.confirm_hold_s above 0" in problems


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry-run"])
def test_a_state_directory_ssh_would_misread_is_refused_only_while_clocks_are_set(
    tmp_path: Path, dry_run: bool
) -> None:
    # ssh reads '%' in its UserKnownHostsFile option as a token; a dry run never runs ssh.
    repair = {**CLOCK_ONLY, "dry_run": dry_run}
    state = {"directory": str(tmp_path / "100%")}
    if dry_run:
        assert _settings(repair, state=state).repair.dry_run
        return
    problems = _problems(repair, state=state)
    assert (
        "the live clock repair (repair.dry_run and repair.clock.dry_run false) sets clocks over ssh, and "
        "state.directory cannot hold its known_hosts"
    ) in problems
    assert "a percent sign" in problems


#: One live speaker at the default timeouts: its re-read (30 s), the gateway lookup (5 s), one ssh
#: call (30 s) and its verify read (30 s).
ONE_LIVE_SPEAKER_S = 95


@pytest.mark.parametrize(
    ("clock", "timeouts", "bound"),
    [({}, {}, ONE_LIVE_SPEAKER_S), ({"ssh_timeout_s": 120}, {"speaker_budget_s": 20.0}, 165)],
    ids=["defaults", "a-long-ssh-call-and-short-reads"],
)
@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry-run"])
def test_a_live_clock_repair_s_budget_must_cover_one_speaker(
    clock: dict[str, Any], timeouts: dict[str, Any], bound: int, *, dry_run: bool
) -> None:
    # Below it the step could never start a speaker: the live repair would set no clock at all.
    intervals = {"pass_deadline_s": 400}
    at_bound = {**CLOCK_ONLY, "dry_run": dry_run, "clock": clock, "repair_budget_s": bound}
    assert _settings(at_bound, intervals=intervals, timeouts=timeouts).repair.repair_budget_s == bound
    below = {**at_bound, "repair_budget_s": bound - 1}
    if dry_run:
        # A dry run runs no ssh and needs no room for a call.
        assert _settings(below, intervals=intervals, timeouts=timeouts).repair.repair_budget_s == bound - 1
        return
    problems = _problems(below, intervals=intervals, timeouts=timeouts)
    assert (
        "the live clock repair (repair.dry_run and repair.clock.dry_run false) needs repair.repair_budget_s "
        f"({bound - 1} s) to cover one live speaker"
    ) in problems
    for key in ("timeouts.speaker_budget_s", "repair.clock.ssh_timeout_s"):
        assert key in problems
    assert f"at least {bound}" in problems


def test_a_budget_raised_to_cover_one_speaker_names_the_pass_deadline_it_then_needs() -> None:
    # Following the message loads: 165 s of budget needs a deadline over 195 + 165 s.
    repair = {**CLOCK_ONLY, "clock": {"ssh_timeout_s": 120}, "repair_budget_s": 150}
    problems = _problems(repair, intervals={"pass_deadline_s": 346}, timeouts={"speaker_budget_s": 20.0})
    assert "at least 165, with intervals.pass_deadline_s at least" in problems
    [suggested] = re.findall(r"at least 165, with intervals.pass_deadline_s at least (\d+)", problems)
    raised = {**repair, "repair_budget_s": 165}
    short = {"speaker_budget_s": 20.0}
    loaded = _settings(raised, intervals={"pass_deadline_s": int(suggested)}, timeouts=short)
    assert loaded.repair.repair_budget_s == 165
    one_less = _problems(raised, intervals={"pass_deadline_s": int(suggested) - 1}, timeouts=short)
    assert "repair.enabled needs intervals.pass_deadline_s" in one_less


def test_the_pass_deadline_still_binds_a_clock_only_repair() -> None:
    # The repair phase runs inside the pass deadline whatever it repairs.
    problems = _problems(CLOCK_ONLY, intervals={"pass_deadline_s": 300})
    assert "repair.enabled needs intervals.pass_deadline_s (300)" in problems
    assert "at least 346" in problems


# --- [watchdog.repair.clock] -------------------------------------------------------------------


def test_the_clock_repair_defaults_set_no_ntp_server_and_reach_the_speaker_as_root_over_ssh() -> None:
    settings = WatchdogSettings()
    assert (settings.repair.clock.ntp_servers, settings.repair.clock.ssh_timeout_s) == ((), 30)
    assert (settings.ssh.user, settings.ssh.binary) == ("root", "ssh")


def test_ntp_servers_written_as_addresses_or_host_names_load() -> None:
    servers = ["192.0.2.123", "2001:db8::123", "ntp.example.org", "time-1.example.org"]
    clock = _settings({"clock": {"ntp_servers": servers}}).repair.clock
    assert clock.ntp_servers == tuple(servers)


#: Each entry is pasted into a remote shell command: anything but an address or a plain host name
#: could run a command of its own or be read as an option.
INJECTING = ["a;reboot", "-x", "a b", "a$(reboot)", "a`reboot`", "", "fe80::1%a;reboot", "ntp.example.org\n"]


@pytest.mark.parametrize("entry", INJECTING, ids=repr)
def test_an_ntp_server_that_could_inject_into_the_remote_command_is_refused(entry: str) -> None:
    problems = _problems({"clock": {"ntp_servers": ["192.0.2.123", entry]}})
    assert "repair.clock.ntp_servers" in problems
    assert "entry 2 must be an IP address (no IPv6 zone) or a host name" in problems


@pytest.mark.parametrize("user", ["-oProxyCommand=reboot", "root;reboot", "root user", ""], ids=repr)
def test_an_ssh_user_that_could_inject_into_the_ssh_command_is_refused(user: str) -> None:
    problems = _problems({}, ssh={"user": user})
    assert "ssh.user" in problems
    assert "must be a user name of letters, digits, '.' and '-'" in problems


# The rule every name refusal states, word for word as the validator applies it.
NAME_RULE = "letters, digits, '.' and '-', starting with a letter or digit, at most 253 characters"


def test_a_user_name_starting_with_a_dot_is_refused_with_the_rule_it_breaks() -> None:
    problems = _problems({}, ssh={"user": ".admin"})
    assert f"must be a user name of {NAME_RULE}: it is passed to ssh" in problems


def test_an_ntp_server_starting_with_a_dot_is_refused_with_the_rule_it_breaks() -> None:
    problems = _problems({"clock": {"ntp_servers": [".ntp.example.org"]}})
    assert (
        f"entry 1 must be an IP address (no IPv6 zone) or a host name of {NAME_RULE}: it is passed to a shell on "
        "the speaker"
    ) in problems


def test_a_fallback_server_starting_with_a_dot_is_refused_with_the_rule_it_breaks() -> None:
    problems = _problems({"clock": {"fallback_server": ".ntp.example.org"}})
    assert (
        f"must be empty, an IP address (no IPv6 zone) or a host name of {NAME_RULE}: it is passed to a shell on "
        "the speaker"
    ) in problems


@pytest.mark.parametrize(
    ("old", "new"), [("ssh_user", "user"), ("ssh_binary", "binary")], ids=["ssh_user", "ssh_binary"]
)
def test_an_ssh_key_left_in_the_clock_repair_table_is_refused_naming_where_it_went(old: str, new: str) -> None:
    problems = _problems({"clock": {old: "root"}})
    assert "repair.clock" in problems
    assert f"{old} has moved: set {new} in [watchdog.ssh] instead" in problems


def test_both_ssh_keys_left_in_the_clock_repair_table_are_named_in_one_refusal() -> None:
    problems = _problems({"clock": {"ssh_user": "root", "ssh_binary": "ssh"}})
    assert "ssh_user has moved: set user in [watchdog.ssh] instead" in problems
    assert "ssh_binary has moved: set binary in [watchdog.ssh] instead" in problems


def test_the_ssh_login_is_read_from_its_own_table() -> None:
    ssh = _settings({}, ssh={"user": "admin", "binary": "/usr/bin/ssh"}).ssh
    assert (ssh.user, ssh.binary) == ("admin", "/usr/bin/ssh")


#: The rule the ssh program's refusal states, word for word.
BINARY_RULE = "must name a program: not empty, and without control characters (NUL included)"


@pytest.mark.parametrize(
    "binary",
    [
        "",
        "ssh" + chr(0) + "x",
        "ssh" + chr(0x1B) + "x",
        "/usr/bin/ssh" + chr(0x0A),
        "ssh" + chr(0x7F),
        "ssh" + chr(0x9B),
    ],
    ids=["empty", "nul", "escape", "newline", "delete", "c1-csi"],
)
def test_an_ssh_program_that_is_empty_or_holds_a_control_character_is_refused_with_the_rule(binary: str) -> None:
    # execve takes no NUL in a path: such a binary made the speaker shell raise instead of failing.
    problems = _problems({}, ssh={"binary": binary})
    assert "ssh.binary" in problems
    assert BINARY_RULE in problems


@pytest.mark.parametrize("binary", ["ssh", "/usr/bin/ssh", "/opt/my ssh/ssh", "/opt/ssh-" + chr(0xE9)])
def test_an_ssh_program_name_or_path_is_taken(binary: str) -> None:
    assert _settings({}, ssh={"binary": binary}).ssh.binary == binary


#: The rule a relative ssh program path's refusal states, word for word.
RELATIVE_BINARY_RULE = (
    "must be a program name found on PATH or an absolute path, not a relative path: self-check and serve "
    "may start in different directories, so the two would run different programs"
)


@pytest.mark.parametrize("binary", ["bin/ssh", "./ssh", "../openssh/bin/ssh"], ids=["bare-dir", "dot", "dot-dot"])
def test_an_ssh_program_written_as_a_relative_path_is_refused_with_the_rule(binary: str) -> None:
    # self-check looks a relative path up from the directory it runs in, serve from systemd's /.
    problems = _problems({}, ssh={"binary": binary})
    assert "ssh.binary" in problems
    assert RELATIVE_BINARY_RULE in problems


@pytest.mark.parametrize("timeout", [4, 121], ids=["below-5", "above-120"])
def test_an_ssh_timeout_outside_5_to_120_is_refused_by_its_key(timeout: int) -> None:
    assert "repair.clock.ssh_timeout_s" in _problems({"clock": {"ssh_timeout_s": timeout}})


def test_an_unknown_clock_repair_key_is_refused_by_its_key() -> None:
    assert "repair.clock.ntp_server" in _problems({"clock": {"ntp_server": ["192.0.2.123"]}})


# --- the speaker-reachable service URL (G3b) ---------------------------------------------------


class _Lookups:
    """A resolver that answers reachable addresses and records every name it was asked.

    A refusal test must not use a resolver that fails when called: pydantic turns the failure
    into the same ValidationError a real refusal gives, so a check that never ran would pass.
    """

    def __init__(self, *addresses: str) -> None:
        self.addresses: tuple[str, ...] = addresses or ("192.0.2.10",)
        self.asked: list[str] = []

    def __call__(self, host: str) -> Sequence[str]:
        self.asked.append(host)
        return self.addresses


_LOOPBACK = "a loopback address"
_LOCAL_NAME = "names the host it is resolved on"
_BOSE = "is a Bose cloud host"
_ORIGIN = "must be only http(s)://host[:port]"

#: Refused from the URL alone, before any name is resolved, whether repair is on or off.
REFUSED_AS_WRITTEN = [
    ("http://127.0.0.1:8000", _LOOPBACK),
    ("http://127.0.1.1:8000", _LOOPBACK),
    ("http://[::1]:8000", _LOOPBACK),
    ("http://[::ffff:127.0.0.1]:8000", _LOOPBACK),
    ("http://0177.0.0.1:8000", _LOOPBACK),
    ("http://2130706433:8000", _LOOPBACK),
    ("http://127.1:8000", _LOOPBACK),
    ("http://0x7f000001:8000", _LOOPBACK),
    ("http://localhost:8000", _LOCAL_NAME),
    ("http://LOCALHOST.:8000", _LOCAL_NAME),
    ("http://x.localhost:8000", _LOCAL_NAME),
    ("http://x.localhost.:8000", _LOCAL_NAME),
    ("http://169.254.10.1:8000", "a link-local address"),
    ("http://[fe80::1]:8000", "a link-local address"),
    ("http://0.0.0.0:8000", "the unspecified address"),
    ("http://0:8000", "the unspecified address"),
    ("http://[::]:8000", "the unspecified address"),
    ("http://224.0.0.1:8000", "a multicast address"),
    ("http://[ff02::1]:8000", "a multicast address"),
    ("http://255.255.255.255:8000", "a reserved address"),
    ("http://content.api.bose.io", _BOSE),
    ("http://streaming.bose.com:8000", _BOSE),
    ("http://streaming.bose.com.:8000", _BOSE),
    ("http://streaming.\uff42\uff4f\uff53\uff45.com:8000", _BOSE),
    # Not an ASCII spelling, so the settings judge pydantic's host (IDNA folds the letters):
    # with its trailing dot dropped, as the validator drops it, it is the Bose host.
    ("http://streaming." + "".join(map(chr, (0xFF42, 0xFF4F, 0xFF53, 0xFF45))) + ".com.:8000", _BOSE),
    ("ftp://192.0.2.10:8000", "http:// or https://"),
    ("192.0.2.10:8000", "http:// or https://"),
    ("http://user:pw@192.0.2.10:8000", _ORIGIN),
    ("http://192.0.2.10:8000/aftertouch", _ORIGIN),
    ("http://192.0.2.10:8000?x=1", _ORIGIN),
    ("http://192.0.2.10:8000#top", _ORIGIN),
    ("http://192.0.2.10\\aftertouch", _ORIGIN),
    ("http://192.0.2.10\\@evil.example", _ORIGIN),
    ("http://evil\\@192.0.2.10", _ORIGIN),
    # Not loopback, so only the spelling refuses it: planning would read 192.0.2.10, a speaker's
    # parser may not, and the value stored is the one written.
    ("http://3221225994:8000", _ORIGIN),
    ("http://192.0.2.10:0", "port 0"),
]
REFUSED_AS_WRITTEN_IDS = [
    "literal-127.0.0.1",
    "literal-127.0.1.1",
    "literal-ipv6-loopback",
    "ipv4-mapped-loopback",
    "octal-loopback",
    "decimal-loopback",
    "short-loopback",
    "hex-loopback",
    "localhost",
    "localhost-upper-case-trailing-dot",
    "under-dot-localhost",
    "under-dot-localhost-trailing-dot",
    "link-local",
    "ipv6-link-local",
    "unspecified",
    "unspecified-as-zero",
    "ipv6-unspecified",
    "multicast",
    "ipv6-multicast",
    "broadcast",
    "bose-io-host",
    "bose-com-host",
    "bose-host-trailing-dot",
    "bose-host-fullwidth-letters",
    "bose-host-fullwidth-letters-trailing-dot",
    "not-http",
    "no-scheme",
    "credentials",
    "a-path",
    "a-query",
    "a-fragment",
    "a-path-after-a-backslash",
    "backslash-at-after-the-host",
    "backslash-at-before-the-host",
    "decimal-ipv4-respelled",
    "port-zero",
]


@pytest.mark.parametrize(("url", "said"), REFUSED_AS_WRITTEN, ids=REFUSED_AS_WRITTEN_IDS)
def test_refuses_a_speaker_service_url_the_speakers_cannot_follow(url: str, said: str) -> None:
    lookups = _Lookups()
    problems = _problems(_live(speaker_service_url=url), resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert said in problems
    assert lookups.asked == []


@pytest.mark.parametrize(("url", "said"), REFUSED_AS_WRITTEN, ids=REFUSED_AS_WRITTEN_IDS)
def test_a_url_the_speakers_cannot_follow_is_refused_even_while_repair_is_off(url: str, said: str) -> None:
    # It can never be right, so it is refused where it is written, not on the day repair is switched on.
    lookups = _Lookups()
    assert said in _problems({"enabled": False, "speaker_service_url": url}, resolve=lookups)
    assert lookups.asked == []


_BACKSLASH = chr(92)
_TAB = chr(9)

#: Each parses, by pydantic's reading, to the origin http://192.0.2.10:8000, but is not spelt as
#: it: a second parser (the speaker's) could read another origin, so the stored value would not
#: be the one that was judged.
RESPELLED = [
    ("http://@192.0.2.10:8000", "empty-userinfo"),
    ("http://:@192.0.2.10:8000", "empty-user-and-password"),
    ("http://user@192.0.2.10:8000", "a-user"),
    ("http://:pw@192.0.2.10:8000", "a-password"),
    ("http://192.0.2.10:8000/.", "a-dot-path"),
    ("http://192.0.2.10:8000/./", "a-dot-slash-path"),
    ("http://192.0.2.10:8000/..", "a-dot-dot-path"),
    ("http://192.0.2.10:8000/%2e", "an-encoded-dot-path"),
    ("http:192.0.2.10:8000", "no-slashes"),
    ("http:/192.0.2.10:8000", "one-slash"),
    (f"http:{_BACKSLASH}{_BACKSLASH}192.0.2.10:8000", "two-backslashes"),
    (f"http://192.0.2.10:8000{_BACKSLASH}", "a-trailing-backslash"),
    (f"http://192.0.2.10:80{_TAB}00", "a-tab-in-the-port"),
    ("http://192.0.2.10:08000", "a-port-with-a-leading-zero"),
    ("http://3221225994:8000", "the-address-as-one-number"),
]


@pytest.mark.parametrize("enabled", [True, False], ids=["repair-on", "repair-off"])
@pytest.mark.parametrize(
    ("url", "ascii_form"),
    [
        (f"http://b{chr(0xFC)}cher.example:8000", "http://xn--bcher-kva.example:8000"),
        (f"http://spea{chr(0x212A)}ers.example:8000", "http://speakers.example:8000"),
        ("http://" + "".join(chr(ord(char) + 0xFEE0) for char in "192.0.2.10") + ":8000", "http://192.0.2.10:8000"),
    ],
    ids=["idna-letter", "kelvin-sign", "fullwidth-address"],
)
def test_a_host_written_outside_ascii_is_refused_naming_its_ascii_form(
    url: str, ascii_form: str, enabled: bool
) -> None:
    # The host normalisation planning uses names no origin for a host written outside ASCII, so a
    # loaded value must never hold one: it is refused here, with the ASCII (punycode) spelling to
    # write instead, before any name is resolved.
    lookups = _Lookups()
    problems = _problems({**_live(speaker_service_url=url), "enabled": enabled}, resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert _ORIGIN in problems
    assert f"written as {ascii_form}" in problems
    assert lookups.asked == []


@pytest.mark.parametrize("enabled", [True, False], ids=["repair-on", "repair-off"])
@pytest.mark.parametrize("url", [url for url, _ in RESPELLED], ids=[name for _, name in RESPELLED])
def test_refuses_a_url_not_spelt_as_the_origin_it_was_judged_as(url: str, enabled: bool) -> None:
    lookups = _Lookups()
    problems = _problems({**_live(speaker_service_url=url), "enabled": enabled}, resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert _ORIGIN in problems
    # The refusal names the spelling to write instead, and quotes nothing of the userinfo.
    assert "written as http://192.0.2.10:8000" in problems
    assert "pw" not in problems.split("written as", 1)[1]
    assert lookups.asked == []


@pytest.mark.parametrize(
    ("url", "stored"),
    [
        ("http://192.0.2.10", "http://192.0.2.10"),
        ("http://192.0.2.10/", "http://192.0.2.10"),
        ("http://192.0.2.10:8000", "http://192.0.2.10:8000"),
        ("http://192.0.2.10:8000/", "http://192.0.2.10:8000"),
        ("http://192.0.2.10:80", "http://192.0.2.10:80"),
        ("https://192.0.2.10", "https://192.0.2.10"),
        ("https://192.0.2.10:443", "https://192.0.2.10:443"),
        ("HTTP://192.0.2.10:8000", "HTTP://192.0.2.10:8000"),
        ("http://[2001:db8::10]:8000", "http://[2001:db8::10]:8000"),
        ("  http://192.0.2.10:8000/  ", "http://192.0.2.10:8000"),
    ],
    ids=[
        "no-port",
        "no-port-trailing-slash",
        "a-port",
        "a-port-trailing-slash",
        "the-default-port-stated",
        "https",
        "https-default-port-stated",
        "upper-case-scheme",
        "ipv6-literal",
        "surrounding-blanks",
    ],
)
def test_a_url_spelt_as_its_origin_loads_and_is_stored_as_judged(url: str, stored: str) -> None:
    assert _settings(_live(speaker_service_url=url)).repair.speaker_service_url == stored


@pytest.mark.parametrize(
    ("addresses", "said"),
    [
        (("127.0.1.1",), "aftertouch.lan resolves to 127.0.1.1, a loopback address"),
        (("192.0.2.10", "127.0.0.1"), "aftertouch.lan resolves to 127.0.0.1, a loopback address"),
        (("fe80::1%eth0",), "a link-local address"),
        (("224.0.0.1",), "a multicast address"),
        (("not-an-address",), "aftertouch.lan resolves to 'not-an-address', which is not an address"),
        ((), "aftertouch.lan does not resolve on this host"),
    ],
    ids=[
        "to-127.0.1.1",
        "to-one-loopback-among-others",
        "to-ipv6-link-local",
        "to-multicast",
        "to-something-not-an-address",
        "to-nothing",
    ],
)
def test_refuses_a_name_that_resolves_where_the_speakers_cannot_follow(addresses: tuple[str, ...], said: str) -> None:
    def resolve(_host: str) -> Sequence[str]:
        return addresses

    problems = _problems(_live(speaker_service_url="http://aftertouch.lan:8000"), resolve=resolve)
    assert "repair.speaker_service_url" in problems
    assert said in problems


def test_a_name_resolving_to_reachable_addresses_is_accepted_and_resolved_once() -> None:
    # The name resolved is the name stored, but for ASCII case, which no resolver reads differently.
    lookups = _Lookups("192.0.2.10", "2001:db8::10")
    repair = _settings(_live(speaker_service_url="http://AfterTouch.lan:8000/"), resolve=lookups).repair
    assert repair.speaker_service_url == "http://AfterTouch.lan:8000"
    assert lookups.asked == ["aftertouch.lan"]


# --- the name is looked up as written (owner decision 2026-10-12 13:45) ------------------------


class _Answers:
    """A resolver that answers exactly the name it is asked, from a table, and records each name.

    A name not in the table does not resolve; one mapped to None is a lookup that could not answer
    now. Keyed by the exact name, so asking for another spelling of it gets another answer, as a
    resolver with a search list gives one.
    """

    def __init__(self, table: dict[str, tuple[str, ...] | None]) -> None:
        self.table = table
        self.asked: list[str] = []

    def __call__(self, host: str) -> Sequence[str]:
        self.asked.append(host)
        answer = self.table.get(host, ())
        if answer is None:
            raise NameLookupUnavailableError(host)
        return answer


@pytest.mark.parametrize("host", ["aftertouch", "aftertouch.lan"], ids=["one-word", "dotted"])
def test_the_resolver_is_asked_for_the_name_as_written_and_a_name_that_resolves_loads_as_written(host: str) -> None:
    # Resolved the way this host resolves it, search list and /etc/hosts included: the name with
    # no final dot, so a one-word name the search list completes loads, stored as it was written.
    lookups = _Answers({host: ("192.0.2.10",)})
    repair = _settings(_live(speaker_service_url=f"http://{host}:8000"), resolve=lookups).repair
    assert repair.speaker_service_url == f"http://{host}:8000"
    assert lookups.asked == [host]


@pytest.mark.parametrize("host", ["aftertuch", "aftertouch.lan"], ids=["one-word", "dotted"])
def test_a_name_that_does_not_resolve_as_written_is_refused(host: str) -> None:
    # Only the spelling with a final dot answers: the name as written does not resolve, so it is
    # refused, however some other spelling of it would have answered.
    lookups = _Answers({f"{host}.": ("192.0.2.10",)})
    problems = _problems(_live(speaker_service_url=f"http://{host}:8000"), resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert f"{host} does not resolve on this host" in problems
    assert "full name" not in problems
    assert lookups.asked == [host]


@pytest.mark.parametrize(
    "host",
    ["aftertuch", "aftertouch", "aftertouch.lan"],
    ids=["a-one-word-typo-whose-search-step-fails-for-now", "one-word", "dotted"],
)
def test_a_lookup_of_the_name_as_written_that_could_not_answer_is_the_try_again_error(host: str) -> None:
    # The 00:10 decision stands, and the owner accepted (13:45) that a one-word typo whose search
    # step fails for now reads the same: the lookup did not answer, so try again later.
    lookups = _Answers({host: None})
    with pytest.raises(SettingsTryAgainError):
        _settings(_live(speaker_service_url=f"http://{host}:8000"), resolve=lookups)
    assert lookups.asked == [host]


#: The Kelvin sign, which lower-cases to an ASCII k and which IDNA folds to one.
_KELVIN_SIGN = chr(0x212A)


@pytest.mark.parametrize("enabled", [True, False], ids=["repair-on", "repair-off"])
@pytest.mark.parametrize(
    ("url", "written"),
    [
        ("http://aftertouch.lan.:8000", "http://aftertouch.lan:8000"),
        ("http://aftertouch.lan..:8000", "http://aftertouch.lan:8000"),
        ("http://AfterTouch.lan.:8000/", "http://aftertouch.lan:8000"),
        (f"http://{_KELVIN_SIGN}itchen.lan:8000", "http://kitchen.lan:8000"),
    ],
    ids=["a-trailing-dot", "two-trailing-dots", "a-trailing-dot-and-a-slash", "a-kelvin-sign-for-the-k"],
)
def test_refuses_a_host_not_spelt_as_the_name_that_would_be_resolved(url: str, written: str, enabled: bool) -> None:
    # The dot is not resolved (a resolver meets "aftertouch.lan." and "aftertouch.lan" differently:
    # only the second gets this host's search domain), and a letter IDNA folds is another spelling
    # of the host: either way what would be stored is not what was judged, so it is refused,
    # naming what to write.
    lookups = _Lookups()
    problems = _problems({**_live(speaker_service_url=url), "enabled": enabled}, resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert _ORIGIN in problems
    assert f"written as {written}:" in problems
    assert lookups.asked == []


@pytest.mark.parametrize("enabled", [True, False], ids=["repair-on", "repair-off"])
@pytest.mark.parametrize(
    "url",
    [
        "http://aftertouch.:8000",
        "http://aftertouch..:8000",
        "http://user@aftertouch:8000",
        "http://aftertouch:8000/x",
    ],
    ids=["a-trailing-dot", "two-trailing-dots", "a-user", "a-path"],
)
def test_a_one_word_host_respelt_is_refused_naming_its_one_word_origin(url: str, enabled: bool) -> None:
    # http://aftertouch:8000 loads wherever this host resolves "aftertouch" (search list or
    # /etc/hosts), so the advice may name it.
    lookups = _Lookups()
    problems = _problems({**_live(speaker_service_url=url), "enabled": enabled}, resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert _ORIGIN in problems
    assert "written as http://aftertouch:8000:" in problems
    assert "full name" not in problems
    assert lookups.asked == []


@pytest.mark.parametrize("enabled", [True, False], ids=["repair-on", "repair-off"])
@pytest.mark.parametrize("url", ["http://.:8000", "http://..:8000"], ids=["a-dot", "two-dots"])
def test_a_host_of_dots_alone_is_refused_naming_no_hostless_origin(url: str, enabled: bool) -> None:
    lookups = _Lookups()
    problems = _problems({**_live(speaker_service_url=url), "enabled": enabled}, resolve=lookups)
    assert "repair.speaker_service_url" in problems
    assert "URL with a host" in problems
    assert "http://:" not in problems
    assert "written as" not in problems
    assert lookups.asked == []


def test_an_enabled_repair_needs_a_speaker_service_url() -> None:
    assert "repair.speaker_service_url" in _problems(_live(speaker_service_url=""), resolve=_Lookups())


def test_a_dry_run_needs_the_url_too() -> None:
    # A dry run plans exactly what a live run would, the host checks included.
    assert "repair.speaker_service_url" in _problems({"enabled": True, "dry_run": True}, resolve=_Lookups())


def test_a_disabled_repair_never_resolves_the_name() -> None:
    # A check, config or accept run must not wait on DNS for a feature that is off.
    lookups = _Lookups()
    settings = _settings({"enabled": False, "speaker_service_url": "http://aftertouch.lan:8000"}, resolve=lookups)
    assert settings.repair.speaker_service_url == "http://aftertouch.lan:8000"
    assert lookups.asked == []


# --- what planning takes from these settings ---------------------------------------------------


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("http://192.0.2.10:8000", ServiceOrigin(scheme="http", host="192.0.2.10", port=8000)),
        ("http://192.0.2.10", ServiceOrigin(scheme="http", host="192.0.2.10", port=80)),
        ("https://192.0.2.10/", ServiceOrigin(scheme="https", host="192.0.2.10", port=443)),
        ("http://[2001:DB8::10]:8000", ServiceOrigin(scheme="http", host="2001:db8::10", port=8000)),
        ("http://AfterTouch.lan:8000/", ServiceOrigin(scheme="http", host="aftertouch.lan", port=8000)),
    ],
    ids=["stated-port", "default-http-port", "default-https-port", "ipv6", "name-case"],
)
def test_planning_compares_the_host_and_port_the_settings_judged(url: str, origin: ServiceOrigin) -> None:
    # The load-time checks and the planning-time host comparisons read one normalisation, so two
    # spellings of one host are never judged differently by the two.
    lookups = _Lookups()
    planning = repair_plan_settings(_settings(_live(speaker_service_url=url), resolve=lookups).repair)
    assert planning == RepairPlanSettings(speaker_service=origin, kinds=frozenset({FindingKind.ACCOUNT_SHORT}))
    assert lookups.asked in ([], [origin.host])


def test_planning_has_nothing_to_compare_against_while_no_url_is_set() -> None:
    assert repair_plan_settings(WatchdogSettings().repair) is None


# --- the resolver the settings use by default --------------------------------------------------


def test_the_default_resolver_finds_localhost_on_loopback() -> None:
    assert resolve_host("localhost", budget_s=BUDGET_S)


def _raising(error: BaseException) -> Callable[..., Any]:
    def lookup(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    return lookup


@pytest.mark.parametrize(
    "error",
    [socket.gaierror(socket.EAI_NONAME, "Name or service not known"), UnicodeError("label too long")],
    ids=["no-such-name", "not-a-valid-name"],
)
def test_the_default_resolver_gives_nothing_for_a_name_that_does_not_exist(error: BaseException) -> None:
    assert resolve_host("aftertouch.lan", lookup=_raising(error), budget_s=BUDGET_S) == ()


@pytest.mark.parametrize(
    "error",
    [
        socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution"),
        socket.gaierror(socket.EAI_FAIL, "Non-recoverable failure in name resolution"),
        OSError("Network is unreachable"),
    ],
    ids=["try-again", "server-failure", "network-down"],
)
def test_the_default_resolver_says_a_lookup_that_could_not_answer_is_unavailable(error: BaseException) -> None:
    # A resolver that is down at boot has not said the name does not exist.
    with pytest.raises(NameLookupUnavailableError):
        resolve_host("aftertouch.lan", lookup=_raising(error), budget_s=BUDGET_S)


def test_the_default_resolver_gives_up_on_a_lookup_that_hangs_as_unavailable() -> None:
    release = threading.Event()

    def hanging(*_args: Any, **_kwargs: Any) -> Any:
        release.wait(10)
        return []

    started = time.monotonic()
    try:
        with pytest.raises(NameLookupUnavailableError):
            resolve_host("aftertouch.lan", lookup=hanging, budget_s=0.2)
        assert time.monotonic() - started < 5
    finally:
        release.set()


def test_a_name_lookup_gives_up_after_the_configured_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    # The name lookup is the network edge: replaced at socket.getaddrinfo, the one global the load
    # reaches when no resolver is handed in.
    released = threading.Event()

    def hanging(host: str, port: None) -> list[tuple[Any, ...]]:
        released.wait(10)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", hanging)
    watchdog = {
        **SERVICE,
        "intervals": ROOMY_DEADLINE,
        "repair": _live(resolve_budget_s=0.5, speaker_service_url="http://aftertouch.lan:8000"),
    }
    started = time.monotonic()
    try:
        with pytest.raises(SettingsTryAgainError) as unanswered:
            load_watchdog_settings({"watchdog": watchdog})
    finally:
        released.set()
    assert time.monotonic() - started < 5
    assert "no answer within 0.5 s" in str(unanswered.value.refusal)


@pytest.mark.parametrize("value", [0, 60.5])
def test_a_resolve_budget_out_of_range_is_refused_by_its_key(value: float) -> None:
    assert "repair.resolve_budget_s" in _problems({"resolve_budget_s": value})


@pytest.mark.parametrize("value", [0.1, 60])
def test_a_resolve_budget_within_its_range_loads(value: float) -> None:
    assert _settings({"resolve_budget_s": value}).repair.resolve_budget_s == value


def _unavailable(host: str) -> Sequence[str]:
    raise NameLookupUnavailableError(host)


#: glibc's resolver waits this long for one try before it asks again (resolv.conf(5), "timeout:5").
_GLIBC_TRY_S = 5


def test_the_default_resolve_budget_outlasts_a_lost_first_try() -> None:
    # One lost UDP query, or a dead first name server while the second works, answers only after
    # the first try's timeout: a budget no longer than that makes such a start exit 75.
    assert BUDGET_S > 2 * _GLIBC_TRY_S


def test_a_lookup_that_could_not_answer_is_the_try_again_error_when_it_is_the_only_problem() -> None:
    with pytest.raises(SettingsTryAgainError) as unanswered:
        _settings(_live(speaker_service_url="http://aftertouch.lan:8000"), resolve=_unavailable)
    errors = unanswered.value.refusal.errors(include_url=False)
    assert [(error["type"], error["loc"]) for error in errors] == [
        ("lookup_unavailable", ("repair", "speaker_service_url"))
    ]
    assert "aftertouch.lan could not be resolved now" in errors[0]["msg"]
    # Every other check ran on the settings the error carries.
    assert unanswered.value.settings.repair.speaker_service_url == "http://aftertouch.lan:8000"


@pytest.mark.parametrize(
    ("sections", "said"),
    [
        ({"alerts": {"confirm_hold_s": 0}}, "alerts.confirm_hold_s"),
        ({"intervals": {"pass_deadline_s": 300}}, "at least 346"),
        ({"intervals": {"pass_deadline_s": 540}}, "intervals.site_pass_s"),
        ({"thresholds": {"unreachable": 0}}, "thresholds"),
    ],
    ids=["zero-confirm-hold", "deadline-short-of-the-repair-phase", "deadline-leaving-no-room-to-deliver", "a-field"],
)
def test_a_value_problem_beside_an_unanswered_lookup_is_a_refusal_naming_both(
    sections: dict[str, Any], said: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        _settings(_live(speaker_service_url="http://aftertouch.lan:8000"), resolve=_unavailable, **sections)
    types = [error["type"] for error in refused.value.errors(include_url=False)]
    assert "lookup_unavailable" in types
    assert len(types) > 1
    assert said in str(refused.value)


def test_without_a_place_to_note_it_an_unanswered_lookup_refuses() -> None:
    # Validated outside load_watchdog_settings, nothing would turn a noted lookup into a refusal:
    # the field refuses itself, so such settings can never come out as checked.
    section = {
        **SERVICE,
        "intervals": ROOMY_DEADLINE,
        "repair": _live(speaker_service_url="http://aftertouch.lan:8000"),
    }
    with pytest.raises(ValidationError) as refused:
        WatchdogSettings.model_validate(section, context={"resolve": _unavailable})
    assert [error["type"] for error in refused.value.errors(include_url=False)] == ["lookup_unavailable"]


# --- the confirm hold (G3d) --------------------------------------------------------------------


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry-run"])
def test_refuses_repair_while_the_confirm_hold_is_zero(dry_run: bool) -> None:
    problems = _problems(_live(dry_run=dry_run), alerts={"confirm_hold_s": 0})
    assert "repair.enabled" in problems
    assert "alerts.confirm_hold_s" in problems


def test_the_default_confirm_hold_lets_repair_load() -> None:
    assert _settings(_live()).alerts.confirm_hold_s == 300


def test_both_repair_problems_are_named_at_once() -> None:
    # A zero hold and the default deadline are two problems; the owner fixes both in one edit.
    problems = _problems(_live(), alerts={"confirm_hold_s": 0}, intervals={"pass_deadline_s": 300})
    assert "alerts.confirm_hold_s" in problems
    assert "at least 346" in problems


def test_a_zero_confirm_hold_is_fine_while_repair_is_off() -> None:
    assert _settings({"enabled": False}, alerts={"confirm_hold_s": 0}).alerts.confirm_hold_s == 0


def test_check_exits_78_when_repair_is_enabled_with_a_zero_confirm_hold(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    watchdog = {**SERVICE, "intervals": ROOMY_DEADLINE, "alerts": {"confirm_hold_s": 0}, "repair": _live()}
    config = Config({"watchdog": watchdog}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def services() -> AppServices:
        return dataclasses.replace(build_testing(site=home_site), get_config=get_config)

    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=services)
    assert result.exit_code == 78
    message = pydantic_core.from_json(result.stdout)["error"]["message"]
    assert "repair.enabled" in message
    assert "alerts.confirm_hold_s" in message


# --- the pass deadline must cover a slow read and the repair phase (C2 row 9) -------------------


@pytest.mark.parametrize(
    ("intervals", "repair", "refused"),
    [
        ({"pass_deadline_s": 300}, {}, True),
        ({"pass_deadline_s": 345}, {}, True),
        ({"pass_deadline_s": 346}, {}, False),
        ({"pass_deadline_s": 346}, {"repair_budget_s": 151}, True),
        ({"pass_deadline_s": 300}, {"repair_budget_s": 104}, False),
    ],
    ids=[
        "the-default-deadline",
        "one-second-short",
        "the-minimum",
        "a-longer-repair-budget",
        "a-short-repair-budget-fits-the-default-deadline",
    ],
)
def test_refuses_repair_when_the_pass_deadline_cannot_cover_a_slow_read_and_the_repair_phase(
    intervals: dict[str, int], repair: dict[str, Any], refused: bool
) -> None:
    budget = repair.get("repair_budget_s", 150)
    live = _live(repair_budget_s=budget, settle_s=5, verify_after_s=[10, 70] if budget > 75 else [10, 20], quiet_s=180)
    if not refused:
        _settings(live, intervals=intervals)
        return
    problems = _problems(live, intervals=intervals)
    assert "intervals.pass_deadline_s" in problems
    assert "repair.repair_budget_s" in problems
    assert f"at least {195 + budget + 1}" in problems


def _advice(problems: str, key: str) -> int:
    """The value the refusal tells the owner to set ``key`` to: '<key> (now) longer than ...: at
    least N' for the deadline, 'raise <key> to at least N' for any other key."""
    escaped = re.escape(key)
    found = re.search(
        rf"{escaped} \(\d+\) longer than [^;]*?: at least (\d+)|raise {escaped} to at least (\d+)", problems
    )
    assert found is not None, problems
    return int(found.group(1) or found.group(2))


@pytest.mark.parametrize(
    ("budget", "site_pass_s"),
    [(150, None), (400, 667)],
    ids=["the-minimum-fits-the-pass-interval", "the-minimum-needs-a-longer-pass-interval"],
)
def test_following_the_suggested_minimum_deadline_gives_settings_that_load(
    budget: int, site_pass_s: int | None
) -> None:
    # The minimum the message names must pass every check at once: 596 for a 400 s repair budget
    # leaves no room for the notifiers' 70 s inside the default 600 s interval, so the message
    # names the interval too, and following both loads.
    live = _live(repair_budget_s=budget)
    problems = _problems(live, intervals={"pass_deadline_s": 300})
    deadline = _advice(problems, "intervals.pass_deadline_s")
    assert deadline == 195 + budget + 1
    intervals: dict[str, int] = {"pass_deadline_s": deadline}
    if site_pass_s is None:
        assert "intervals.site_pass_s" not in problems
    else:
        intervals["site_pass_s"] = _advice(problems, "intervals.site_pass_s")
        assert intervals["site_pass_s"] == site_pass_s
    assert _settings(live, intervals=intervals).intervals.pass_deadline_s == deadline


def test_a_repair_phase_no_deadline_can_hold_names_the_repair_budget() -> None:
    # 5 service calls at 400 s, a speaker and a stream: one slow pass is 2045 s, plus 1800 s of
    # repair is past the 3600 s a deadline may be.
    timeouts = {"service_call_budget_s": 400}
    problems = _problems(
        _live(repair_budget_s=1800),
        timeouts=timeouts,
        intervals={"site_pass_s": 86_400, "pass_deadline_s": 3000},
    )
    assert "repair.repair_budget_s" in problems
    assert "3600" in problems


def test_the_deadline_is_not_judged_against_repair_while_repair_is_off() -> None:
    assert _settings({"enabled": False}, intervals={"pass_deadline_s": 300}).intervals.pass_deadline_s == 300


def test_a_deadline_raised_for_repair_must_still_leave_room_for_delivery() -> None:
    # Delivery stays on top of the deadline: 540 covers the read and the repair phase, but 540
    # plus the notifiers' 70 s does not end inside a 600 s pass interval.
    problems = _problems(_live(), intervals={"pass_deadline_s": 540})
    assert "intervals.site_pass_s" in problems


# --- quiet period, settle and verify schedule --------------------------------------------------


@pytest.mark.parametrize(("quiet_s", "refused"), [(70, True), (71, False)], ids=["equal-to-the-last-verify", "longer"])
def test_the_quiet_period_must_be_longer_than_the_last_verify(quiet_s: int, refused: bool) -> None:
    repair = {"quiet_s": quiet_s, "verify_after_s": [10, 70]}
    if not refused:
        _settings(repair)
        return
    problems = _problems(repair)
    assert "repair.quiet_s" in problems
    assert "verify_after_s" in problems


@pytest.mark.parametrize(
    "schedule",
    [[], [70, 10], [10, 10], [0, 70], [10, 601], [1, 2, 3, 4, 5, 6]],
    ids=["empty", "falling", "repeated", "zero", "past-600-s", "six-rounds"],
)
def test_the_verify_schedule_must_rise_from_above_zero(schedule: list[int]) -> None:
    assert "repair.verify_after_s" in _problems({"verify_after_s": schedule})


@pytest.mark.parametrize(
    ("budget", "refused"), [(75, True), (76, False)], ids=["equal-to-settle-plus-last-verify", "longer"]
)
def test_the_repair_budget_must_outlast_the_settle_and_the_last_verify(budget: int, refused: bool) -> None:
    repair = {"repair_budget_s": budget, "settle_s": 5, "verify_after_s": [10, 70]}
    if not refused:
        _settings(repair)
        return
    problems = _problems(repair)
    assert "repair.repair_budget_s" in problems
    assert "settle_s" in problems


@pytest.mark.parametrize(
    ("repair", "key"),
    [
        ({"window_s": 0}, "repair.window_s"),
        ({"quiet_s": -1}, "repair.quiet_s"),
        ({"settle_s": -1}, "repair.settle_s"),
        ({"repair_budget_s": 0}, "repair.repair_budget_s"),
        ({"enabeld": True}, "repair.enabeld"),
    ],
    ids=["window-zero", "quiet-negative", "settle-negative", "budget-zero", "misspelt-key"],
)
def test_a_repair_value_outside_its_range_is_refused_by_its_key(repair: dict[str, Any], key: str) -> None:
    assert key in _problems(repair)


def test_the_testing_composition_resolves_names_from_its_own_table_not_the_network(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    # A CLI test with repair on must neither wait on DNS nor depend on the machine it runs on.
    repair = _live(speaker_service_url="http://aftertouch.lan:8000")
    watchdog = {**SERVICE, "intervals": ROOMY_DEADLINE, "repair": repair}
    config = Config({"watchdog": watchdog}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def run(host_addresses: dict[str, tuple[str, ...]]) -> tuple[int, str]:
        def services() -> AppServices:
            testing = build_testing(site=home_site, host_addresses=host_addresses)
            return dataclasses.replace(testing, get_config=get_config)

        result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=services)
        return result.exit_code, result.stdout

    known_code, _ = run({"aftertouch.lan": ("192.0.2.10",)})
    unknown_code, unknown_out = run({})
    assert known_code != 78
    assert unknown_code == 78
    assert "aftertouch.lan does not resolve" in pydantic_core.from_json(unknown_out)["error"]["message"]


def _ready(tmp_path: Path, **watchdog: Any) -> dict[str, Any]:
    """A configuration every command can run with but for its one name lookup: a notifier, a state directory."""
    repair = _live(speaker_service_url="http://aftertouch.lan:8000")
    state = {"directory": str(tmp_path / "state")}
    sections = {"intervals": ROOMY_DEADLINE, "ntfy": {"topic": "watchdog-home"}, "state": state, **watchdog}
    return {"watchdog": {**SERVICE, **sections, "repair": repair}}


def _state_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "state.json"


def _with_a_state_file(tmp_path: Path) -> None:
    """A state file as serve leaves it, where :func:`_ready` points every command."""
    store = FileStateStore(_state_path(tmp_path), clock=FixedClock(_NOW), create=True)
    with store.lock():
        store.load()
    store.lock_path.unlink(missing_ok=True)


def _cli(
    home_site: FakeSite,
    cli_runner: CliRunner,
    args: list[str],
    *,
    data: dict[str, Any],
    host_addresses: dict[str, tuple[str, ...] | None],
    ports: dict[str, Any] | None = None,
) -> tuple[int, str, str]:
    """Run ``args`` on ``data``; ``ports`` replaces services of the testing composition by name."""
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def services() -> AppServices:
        testing = build_testing(site=home_site, host_addresses=host_addresses)
        return dataclasses.replace(testing, get_config=get_config, **(ports or {}))

    result = cli_runner.invoke(cli_mod.cli, args, obj=services)
    return result.exit_code, result.stdout, result.stderr


_UNANSWERED: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": None}
_ANSWERED: dict[str, tuple[str, ...] | None] = {"aftertouch.lan": ("192.0.2.10",)}
_NOT_NOW = "aftertouch.lan could not be resolved now"

#: Every command that loads the settings, as it is run (serve has no --json).
_SETTINGS_COMMANDS = [
    ["check", "--json"],
    ["serve"],
    ["self-check", "--json"],
    ["accept", "--json"],
    ["test-alert", "--json"],
    ["repair", "--speaker", "192.0.2.11", "--dry-run", "--json"],
    ["repair-reset", "--json"],
    ["release-speaker", "AABBCCDDEEFF", "--json"],
]


@pytest.mark.parametrize(
    "command", [*(command[0] for command in _SETTINGS_COMMANDS), "mail-preview", "install-service"]
)
def test_the_help_of_every_command_that_can_exit_75_lists_it(
    cli_runner: CliRunner, home_site: FakeSite, command: str
) -> None:
    # The exit itself is proven per command: below, by mail-preview's own test, and for
    # install-service in test_cli_install_service.
    code, stdout, stderr = _cli(home_site, cli_runner, [command, "--help"], data={}, host_addresses={})
    assert code == 0, stdout + stderr
    listed = " ".join(stdout.split()).split("Exit codes:", 1)[1]
    assert re.search(r"[,;] 75 the resolver could not answer|[,;] 75 a later start may", listed), listed


@pytest.mark.parametrize("command", _SETTINGS_COMMANDS, ids=[command[0] for command in _SETTINGS_COMMANDS])
def test_a_lookup_that_could_not_answer_exits_75_when_it_is_the_only_problem(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, command: list[str]
) -> None:
    # systemd never restarts 78 (RestartPreventExitStatus=78) and restarts 75: a resolver that
    # is down at boot must not silence the watchdog until a person acts. install-service has its
    # own test, on a host it can install on (test_cli_install_service).
    _with_a_state_file(tmp_path)
    code, stdout, stderr = _cli(home_site, cli_runner, command, data=_ready(tmp_path), host_addresses=_UNANSWERED)
    assert code == 75, stdout + stderr
    said = pydantic_core.from_json(stdout)["error"] if "--json" in command else {"message": stderr}
    assert _NOT_NOW in said["message"]
    if "--json" in command:
        assert said["kind"] == "temporary"


#: A problem each command finds only once it runs, so an unanswered lookup defers it.
_DEFERRED = {
    "check": "service-down",
    "accept": "corrupt-state",
    "self-check": "corrupt-state",
}


@pytest.mark.parametrize("command", sorted(_DEFERRED))
def test_an_unanswered_lookup_exits_75_before_the_command_runs_whatever_it_would_find(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, command: str
) -> None:
    # The help says 75 means nothing the command checks before it runs is wrong, and that it did
    # not run: a problem only the run finds (exit 2 once the name resolves) waits for the retry.
    _with_a_state_file(tmp_path)
    if _DEFERRED[command] == "corrupt-state":
        _state_path(tmp_path).write_bytes(b"not json")
    else:
        home_site.service_up = False
    args = [command, "--json"]
    code, stdout, stderr = _cli(home_site, cli_runner, args, data=_ready(tmp_path), host_addresses=_UNANSWERED)
    assert code == 75, stdout + stderr
    assert home_site.requests == []
    code, stdout, stderr = _cli(home_site, cli_runner, args, data=_ready(tmp_path), host_addresses=_ANSWERED)
    assert code == 2, stdout + stderr


def test_mail_preview_exits_75_on_an_unanswered_lookup_and_writes_nothing(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # Not in _SETTINGS_COMMANDS: its --out needs this test's own directory, and its --send needs an
    # email notifier that _ready does not configure (that would be a 78 of its own).
    pages = tmp_path / "pages"
    command = ["mail-preview", "--json", "--out", str(pages)]
    code, stdout, stderr = _cli(home_site, cli_runner, command, data=_ready(tmp_path), host_addresses=_UNANSWERED)
    assert code == 75, stdout + stderr
    said = pydantic_core.from_json(stdout)["error"]
    assert (said["kind"], _NOT_NOW in said["message"]) == ("temporary", True)
    assert not pages.exists()


@pytest.mark.parametrize(
    ("host", "host_addresses", "exit_code", "said"),
    [
        ("aftertuch", {"aftertuch": None}, 75, "aftertuch could not be resolved now"),
        ("aftertouch", {"aftertouch": ("192.0.2.10",)}, 0, ""),
        ("aftertouch", {"aftertouch.": ("192.0.2.10",)}, 78, "aftertouch does not resolve on this host"),
        ("aftertouch.lan", {"aftertouch.lan": None}, 75, _NOT_NOW),
        ("aftertouch.lan", {"aftertouch.lan": ("192.0.2.10",)}, 0, ""),
        ("aftertouch.lan", {}, 78, "aftertouch.lan does not resolve on this host"),
    ],
    ids=[
        "a-typo-whose-search-step-fails-for-now",
        "a-one-word-name-that-resolves",
        "a-one-word-name-only-its-full-spelling-resolves",
        "a-dotted-name-unanswered",
        "a-dotted-name-that-resolves",
        "a-dotted-name-that-does-not-resolve",
    ],
)
def test_check_looks_the_speaker_service_name_up_as_written(
    *,
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    host: str,
    host_addresses: dict[str, tuple[str, ...] | None],
    exit_code: int,
    said: str,
) -> None:
    # Through the composition's own resolver seam: the name is looked up as written (owner
    # decision 2026-10-12 13:45), a name that does not resolve is 78, and a lookup that did not
    # answer is 75, a one-word typo whose search step fails for now included.
    data = _ready(tmp_path)
    data["watchdog"]["repair"]["speaker_service_url"] = f"http://{host}:8000"
    code, stdout, stderr = _cli(home_site, cli_runner, ["check", "--json"], data=data, host_addresses=host_addresses)
    assert code == exit_code, stdout + stderr
    if said:
        assert said in pydantic_core.from_json(stdout)["error"]["message"]


@pytest.mark.parametrize(
    ("answered", "exit_code"), [(False, 75), (True, 2)], ids=["lookup-unanswered", "lookup-answered"]
)
def test_self_check_reports_a_corrupt_state_file_only_once_the_name_resolves(
    *, cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, answered: bool, exit_code: int
) -> None:
    # self-check's --help: a 75 means nothing it checks before its report is wrong, and a corrupt
    # file is not among those (serve replaces it), so beside an unanswered lookup it is a 75.
    _state_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _state_path(tmp_path).write_text("{not json", encoding="utf-8")
    lookups = _ANSWERED if answered else _UNANSWERED
    code, stdout, stderr = _cli(
        home_site, cli_runner, ["self-check", "--json"], data=_ready(tmp_path), host_addresses=lookups
    )
    assert code == exit_code, stdout + stderr


@pytest.mark.parametrize(
    ("sections", "said"),
    [
        ({"alerts": {"confirm_hold_s": 0}}, "alerts.confirm_hold_s"),
        ({"intervals": {"pass_deadline_s": 300}}, "at least 346"),
        ({"intervals": {"pass_deadline_s": 540}}, "intervals.site_pass_s"),
        ({"service_url": ""}, "watchdog.service_url is not set"),
    ],
    ids=[
        "zero-confirm-hold",
        "deadline-short-of-the-repair-phase",
        "deadline-leaving-no-room-to-deliver",
        "no-service-url",
    ],
)
def test_a_cross_section_or_loader_problem_beside_an_unanswered_lookup_exits_78(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, sections: dict[str, Any], said: str
) -> None:
    # Exit 75 only when the unanswered lookup is the configuration's ONLY problem at every level
    # the loader checks; a problem that runs after the fields validated must not hide behind it.
    data = _ready(tmp_path, **sections)
    code, stdout, _ = _cli(home_site, cli_runner, ["check", "--json"], data=data, host_addresses=_UNANSWERED)
    assert code == 78, stdout
    error = pydantic_core.from_json(stdout)["error"]
    assert error["kind"] == "config"
    assert said in error["message"]
    assert _NOT_NOW in error["message"]
    # Each kept problem reads as its validator wrote it, as it would without the lookup beside it.
    assert "Value error" not in error["message"]


#: Not a [watchdog] section: the [email] section's value, set beside [watchdog].
_EMAIL_KEY = "[email]"
_NOTIFIER_EMAIL = ["--notifier", "email"]
_INVALID_EMAIL = {_EMAIL_KEY: "invalid"}


def _a_directory_at_the_state_path(tmp_path: Path) -> None:
    _state_path(tmp_path).mkdir(parents=True)


def _no_state_file(_tmp_path: Path) -> None:
    pass


#: (what is wrong, the commands that refuse it before they run, what the refusal says, the
#: configuration's sections, extra arguments, how the state directory is left). Each is a problem
#: a later start does not cure, so it must exit 78 beside an unanswered lookup as without one.
_COMMAND_REFUSALS: list[tuple[str, list[str], str, dict[str, Any], list[str], Callable[[Path], None]]] = [
    ("no-notifier", ["serve", "test-alert"], "no notifier is configured", {"ntfy": {}}, [], _with_a_state_file),
    ("invalid-email", ["serve", "test-alert", "self-check"], "email", _INVALID_EMAIL, [], _with_a_state_file),
    (
        "state-path-a-directory",
        ["serve", "accept"],
        "is a directory, not a file",
        {},
        [],
        _a_directory_at_the_state_path,
    ),
    ("no-state-file", ["accept"], "only `serve` creates it", {}, [], _no_state_file),
    ("unknown-notifier", ["test-alert"], "no 'email' notifier", {}, _NOTIFIER_EMAIL, _no_state_file),
    (
        "no-heartbeat-url",
        ["test-alert"],
        "--heartbeat: no heartbeat is configured",
        {},
        ["--heartbeat"],
        _no_state_file,
    ),
]
_REFUSAL_CASES = [
    pytest.param(command, said, sections, extra, prepare, id=f"{name}-{command}")
    for name, commands, said, sections, extra, prepare in _COMMAND_REFUSALS
    for command in commands
]


@pytest.mark.parametrize("answered", [False, True], ids=["lookup-unanswered", "lookup-answered"])
@pytest.mark.parametrize(("command", "said", "sections", "extra", "prepare"), _REFUSAL_CASES)
def test_a_command_s_own_refusal_beside_an_unanswered_lookup_exits_78(
    *,
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    command: str,
    said: str,
    sections: dict[str, Any],
    extra: list[str],
    prepare: Callable[[Path], None],
    answered: bool,
) -> None:
    # The owner's rule: a real problem beside the unanswered lookup still exits 78, and the
    # message names every problem, the lookup included. Answered, the same input is refused too:
    # the problem is real, not one the unanswered lookup made.
    prepare(tmp_path)
    email = sections.get(_EMAIL_KEY)
    data = _ready(tmp_path, **{key: value for key, value in sections.items() if key != _EMAIL_KEY})
    if email is not None:
        data["email"] = email
    args = [command, *extra] if command == "serve" else [command, "--json", *extra]
    lookups = _ANSWERED if answered else _UNANSWERED
    code, stdout, stderr = _cli(home_site, cli_runner, args, data=data, host_addresses=lookups)
    assert code == 78, stdout + stderr
    message = stderr if command == "serve" else pydantic_core.from_json(stdout)["error"]["message"]
    assert said in message
    assert (_NOT_NOW in message) is not answered
    if command != "serve":
        assert pydantic_core.from_json(stdout)["error"]["kind"] == "config"
    assert home_site.requests == []


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not write to: POSIX modes, and root writes any directory",
)
def test_a_state_directory_serve_may_not_write_to_beside_an_unanswered_lookup_exits_78(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # serve meets it taking its instance lock, at its start: before the 75 is chosen, not after.
    directory = _state_path(tmp_path).parent
    directory.mkdir()
    directory.chmod(0o500)
    try:
        code, _, stderr = _cli(home_site, cli_runner, ["serve"], data=_ready(tmp_path), host_addresses=_UNANSWERED)
    finally:
        directory.chmod(0o700)
    assert code == 78, stderr
    assert f"may not write to {directory}" in " ".join(stderr.split())
    assert _NOT_NOW in stderr
    assert home_site.requests == []


def _a_state_directory_no_one_may_enter(tmp_path: Path) -> Path:
    directory = _state_path(tmp_path).parent
    directory.mkdir()
    directory.chmod(0o000)
    return directory


def _no_state_directory(tmp_path: Path) -> Path:
    return _state_path(tmp_path).parent


def _a_state_file_of_mode_000(tmp_path: Path) -> Path:
    # Owned by this user and reachable, so a look at it alone (stat) finds nothing wrong: only a
    # read is refused.
    _with_a_state_file(tmp_path)
    _state_path(tmp_path).chmod(0o000)
    return _state_path(tmp_path)


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not enter: POSIX modes, and root enters any directory",
)
@pytest.mark.parametrize("answered", [False, True], ids=["lookup-unanswered", "lookup-answered"])
@pytest.mark.parametrize(
    ("prepare", "kind", "said"),
    [
        (_no_state_directory, "state-missing", "no state file at"),
        (_a_state_directory_no_one_may_enter, "state-refused", "may not read the state file"),
        (_a_state_file_of_mode_000, "state-refused", "may not read the state file"),
    ],
    ids=["no-state-file", "a-state-directory-of-mode-000", "a-state-file-of-mode-000"],
)
def test_a_state_self_check_calls_configuration_beside_an_unanswered_lookup_exits_78(
    *,
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    prepare: Callable[[Path], Path],
    kind: str,
    said: str,
    answered: bool,
) -> None:
    # self-check's --help calls both configuration (78): a later start does not make the state
    # file, nor let this user into its directory, so neither may hide behind a 75.
    made = prepare(tmp_path)
    try:
        lookups = _ANSWERED if answered else _UNANSWERED
        code, stdout, _ = _cli(
            home_site, cli_runner, ["self-check", "--json"], data=_ready(tmp_path), host_addresses=lookups
        )
    finally:
        if made.exists():
            made.chmod(0o700)
    assert code == 78, stdout
    envelope = pydantic_core.from_json(stdout)
    if answered:
        # Answered, it is self-check's own report, each problem with its kind (install-service reads it).
        assert [problem["kind"] for problem in envelope["data"]["problems"]] == [kind]
        assert said in envelope["data"]["problems"][0]["message"]
        return
    assert envelope["error"]["kind"] == "config"
    assert said in envelope["error"]["message"]
    assert _NOT_NOW in envelope["error"]["message"]


#: (what else is wrong, the lookups, the exit code): each refuses serve before it starts.
_SERVE_REFUSALS: list[tuple[dict[str, Any], dict[str, tuple[str, ...] | None], int]] = [
    ({"service_url": ""}, _ANSWERED, 78),
    ({"ntfy": {}}, _ANSWERED, 78),
    ({"service_url": ""}, _UNANSWERED, 78),
    ({}, _UNANSWERED, 75),
]


@pytest.mark.parametrize("directory_there", [False, True], ids=["no-state-directory", "an-empty-state-directory"])
@pytest.mark.parametrize(
    ("sections", "lookups", "exit_code"),
    _SERVE_REFUSALS,
    ids=["no-service-url", "no-notifier", "no-service-url-beside-the-lookup", "the-lookup-alone"],
)
def test_a_serve_refused_before_it_starts_leaves_the_disk_as_it_found_it(
    *,
    cli_runner: CliRunner,
    home_site: FakeSite,
    tmp_path: Path,
    sections: dict[str, Any],
    lookups: dict[str, tuple[str, ...] | None],
    exit_code: int,
    directory_there: bool,
) -> None:
    # Only serve makes the state directory and its instance lock file, and only once it starts:
    # a serve refused for any reason, a later start included, makes neither.
    if directory_there:
        _state_path(tmp_path).parent.mkdir()
    before = sorted(tmp_path.rglob("*"))
    code, _, stderr = _cli(home_site, cli_runner, ["serve"], data=_ready(tmp_path, **sections), host_addresses=lookups)
    assert code == exit_code, stderr
    assert sorted(tmp_path.rglob("*")) == before


def test_another_serve_on_the_state_beside_an_unanswered_lookup_exits_78(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # Met without making anything: the lock file the running serve holds is there to be tried.
    _with_a_state_file(tmp_path)
    with serve_instance_lock(_state_path(tmp_path)):
        code, _, stderr = _cli(home_site, cli_runner, ["serve"], data=_ready(tmp_path), host_addresses=_UNANSWERED)
    assert code == 78, stderr
    assert "serve already runs for" in stderr
    assert _NOT_NOW in stderr


def _a_store_that_fails(_settings: WatchdogSettings, *, create: bool) -> FileStateStore:
    raise RuntimeError(f"the state store failed (create={create})")


@pytest.mark.parametrize("command", [["serve"], ["accept", "--json"]], ids=["serve", "accept"])
@pytest.mark.parametrize("answered", [False, True], ids=["lookup-unanswered", "lookup-answered"])
def test_a_crash_in_a_command_s_state_check_prints_its_traceback_under_traceback(
    *, cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path, command: list[str], answered: bool
) -> None:
    # A failure of the check itself is no refusal: "could not tell" (2), with the traceback the
    # owner asked for, wherever the check runs.
    _with_a_state_file(tmp_path)
    lookups = _ANSWERED if answered else _UNANSWERED
    ports = {"open_state_store": _a_store_that_fails}
    args = ["--traceback", *command]
    code, _, stderr = _cli(home_site, cli_runner, args, data=_ready(tmp_path), host_addresses=lookups, ports=ports)
    assert code == 2, stderr
    assert "Traceback (most recent call last)" in stderr
    assert "Error: RuntimeError: the state store failed" in stderr


@pytest.mark.parametrize(
    "command",
    ["check", "serve", "self-check", "accept", "test-alert", "install-service", "mail-preview"],
)
def test_the_help_of_every_command_that_loads_the_settings_names_exit_75(cli_runner: CliRunner, command: str) -> None:
    result = cli_runner.invoke(cli_mod.cli, [command, "--help"], obj=build_testing)
    assert result.exit_code == 0, result.output
    listed = " ".join(result.stdout.split()).split("Exit codes:", 1)[1]
    assert re.search(r"\b75 [^;,]*?(resolver|lookup)", listed), listed


def test_a_real_problem_beside_an_unanswered_lookup_still_exits_78(
    cli_runner: CliRunner, home_site: FakeSite, tmp_path: Path
) -> None:
    # A value to fix is not cured by a later start. Every check the loader and the command make
    # runs whether or not the lookup answered, so a field's problem and the lookup are named together.
    data = _ready(tmp_path, thresholds={"unreachable": 0})
    code, stdout, _ = _cli(home_site, cli_runner, ["check", "--json"], data=data, host_addresses=_UNANSWERED)
    assert code == 78
    message = pydantic_core.from_json(stdout)["error"]["message"]
    assert "watchdog.thresholds.unreachable" in message
    assert _NOT_NOW in message
