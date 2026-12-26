"""The unit ``install-service`` writes: rendered from a template, escaped per systemd.syntax, verified by systemd.

The escaping rules were probed against ``systemd-analyze verify`` (systemd 259): ``%`` must be
doubled everywhere, ``$`` only in an argument (systemd expands variables in arguments, never in
the executable's path, where ``$$`` stays two characters and names a file that is not there),
and a word with a blank is double-quoted with C escapes for ``\\`` and ``"``.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
import tomlkit

from soundtouch_watchdog.adapters.config.watchdog import ServiceManagerSettings
from soundtouch_watchdog.adapters.systemd import run_command
from soundtouch_watchdog.application.pass_guard import SiteWaves, StopSizing
from soundtouch_watchdog.application.systemd_unit import (
    DROPIN_NAME,
    RunIdentity,
    UnitSpec,
    UnitTimings,
    argument_word,
    dropin_matches,
    executable_word,
    render_dropin,
    render_unit,
    service_sandbox,
    timeout_stop_s,
    unit_settings_match,
)
from soundtouch_watchdog.application.unit_status import MINIMUM_SYSTEMD, UnitStatus, systemd_version, unit_failure

if TYPE_CHECKING:
    from soundtouch_watchdog.application.install_ports import CommandResult

SECRET_SENTINEL = "SENTINEL-SECRET-4711"
DEFAULTS = ServiceManagerSettings()
TIMINGS = UnitTimings(restart_sec_s=DEFAULTS.restart_sec_s, stop_margin_s=DEFAULTS.stop_margin_s)


def _spec(
    executable: str = "/opt/soundtouch-watchdog/bin/soundtouch-watchdog", *, global_arguments: tuple[str, ...] = ()
) -> UnitSpec:
    return UnitSpec(
        identity=RunIdentity(user="soundtouch-watchdog", group="soundtouch-watchdog"),
        state_directory_name="soundtouch-watchdog",
        executable=PurePosixPath(executable),
        global_arguments=global_arguments,
        timeout_stop_s=441,
        stop=StopSizing(latency_s=381.0, site=SiteWaves()),
        timings=TIMINGS,
    )


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line and not line.startswith("#")]


# --- escaping ----------------------------------------------------------------------------------


def test_an_executable_word_doubles_percent_and_keeps_dollar() -> None:
    assert executable_word(PurePosixPath("/opt/a %n $HOME/bin")) == '"/opt/a %%n $HOME/bin"'


def test_an_argument_word_doubles_percent_and_dollar() -> None:
    assert argument_word("a%n$HOME") == '"a%%n$$HOME"'


def test_a_backslash_and_a_double_quote_in_an_argument_are_c_escaped() -> None:
    assert argument_word('a"b\\c') == '"a\\"b\\\\c"'


@pytest.mark.parametrize("character", ['"', "'", "\\"], ids=["double-quote", "single-quote", "backslash"])
def test_an_executable_path_with_a_quote_or_a_backslash_is_refused(character: str) -> None:
    # systemd refuses it ("Executable path contains special characters") however it is escaped.
    with pytest.raises(ValueError, match="which systemd refuses in an executable's path"):
        executable_word(PurePosixPath(f"/opt/a{character}b/soundtouch-watchdog"))


def test_a_non_ascii_path_is_written_as_utf8_text() -> None:
    assert executable_word(PurePosixPath("/opt/ü/bin")) == '"/opt/ü/bin"'


@pytest.mark.parametrize("bad", ["/opt/a\nb", "/opt/a\tb", "/opt/a\x1bb", "/opt/a\x7fb"])
def test_a_control_character_cannot_be_written_into_a_unit(bad: str) -> None:
    with pytest.raises(ValueError, match="control character"):
        executable_word(PurePosixPath(bad))
    with pytest.raises(ValueError, match="control character"):
        argument_word(bad)


# --- the unit ------------------------------------------------------------------------------------


def test_the_unit_sets_every_directive_the_install_relies_on() -> None:
    text = render_unit(_spec())
    assert _lines(text) == [
        "[Unit]",
        "Description=soundtouch-watchdog: watches Bose SoundTouch speakers and alerts when they break",
        "Documentation=https://github.com/bitranox/soundtouch-watchdog",
        "Wants=network-online.target",
        "After=network-online.target",
        "After=postfix.service exim4.service",
        "[Service]",
        "Type=simple",
        "User=soundtouch-watchdog",
        "Group=soundtouch-watchdog",
        "StateDirectory=soundtouch-watchdog",
        "StateDirectoryMode=0700",
        "UMask=0077",
        'ExecStart="/opt/soundtouch-watchdog/bin/soundtouch-watchdog" serve',
        "Restart=on-failure",
        f"RestartSec={DEFAULTS.restart_sec_s}",
        "RestartPreventExitStatus=78",
        "TimeoutStopSec=441",
        "KillSignal=SIGTERM",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=tmpfs",
        "PrivateTmp=yes",
        "PrivateDevices=yes",
        "ProtectKernelTunables=yes",
        "ProtectControlGroups=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RuntimeDirectory=soundtouch-watchdog",
        "RuntimeDirectoryMode=0755",
        "[Install]",
        "WantedBy=multi-user.target",
    ]


def test_the_unit_says_why_it_hides_the_homes_with_an_empty_tmpfs() -> None:
    lines = render_unit(_spec()).splitlines()
    above = lines[lines.index("ProtectHome=tmpfs") - 1]
    assert above.startswith("#")
    assert "lib_layered_config" in above


def test_the_unit_states_where_its_stop_timeout_comes_from_and_the_site_it_assumed() -> None:
    comments = "\n".join(line for line in render_unit(_spec()).splitlines() if line.startswith("#"))
    assert "(381 s, sized for 1 wave of speaker reads and 1 wave of stream probes)" in comments
    assert f"plus {DEFAULTS.stop_margin_s} s" in comments
    assert "--speakers / --streams" in comments


def test_the_unit_names_the_speakers_the_state_knows() -> None:
    spec = dataclasses.replace(
        _spec(), stop=StopSizing(latency_s=501.0, site=SiteWaves(speakers=3), speakers_in_state=17)
    )
    assert "3 waves of speaker reads (the state knows 17 speakers)" in render_unit(spec)


def test_every_sandbox_line_of_the_unit_comes_from_the_one_definition_the_check_gets() -> None:
    # The [Service] lines that are not the service's lifecycle are exactly service_sandbox's: a
    # hardening line added to the unit alone would let the check run outside it.
    lifecycle = {
        "Type",
        "ExecStart",
        "Restart",
        "RestartSec",
        "RestartPreventExitStatus",
        "TimeoutStopSec",
        "KillSignal",
        # Kept from the check: its end would remove the directory of the service that runs.
        "RuntimeDirectory",
        "RuntimeDirectoryMode",
    }
    lines = _lines(render_unit(_spec()))
    service = lines[lines.index("[Service]") + 1 : lines.index("[Install]")]
    sandboxed = [line for line in service if line.partition("=")[0] not in lifecycle]
    identity = RunIdentity(user="soundtouch-watchdog", group="soundtouch-watchdog")
    assert sandboxed == [prop.line() for prop in service_sandbox(identity, state_directory_name="soundtouch-watchdog")]


def test_a_second_unit_has_a_runtime_directory_of_its_own() -> None:
    # Two units on one host would otherwise share one socket path.
    lines = _lines(render_unit(dataclasses.replace(_spec(), state_directory_name="watchdog-upstairs")))
    assert "RuntimeDirectory=watchdog-upstairs" in lines


def test_a_profile_reaches_the_command_line_before_serve() -> None:
    text = render_unit(_spec(global_arguments=("--profile", "production")))
    assert 'ExecStart="/opt/soundtouch-watchdog/bin/soundtouch-watchdog" "--profile" "production" serve' in text


def test_the_unit_carries_no_environment_and_no_secret() -> None:
    text = render_unit(_spec())
    assert "Environment" not in text
    assert SECRET_SENTINEL not in text


# --- the stop timeout ----------------------------------------------------------------------------


def test_the_stop_timeout_is_the_latency_plus_the_stated_margin_rounded_up() -> None:
    assert timeout_stop_s(381.0, margin_s=DEFAULTS.stop_margin_s) == 381 + DEFAULTS.stop_margin_s
    assert timeout_stop_s(381.2, margin_s=DEFAULTS.stop_margin_s) == 382 + DEFAULTS.stop_margin_s


def test_the_stop_timeout_is_longer_than_systemds_default() -> None:
    # systemd's DefaultTimeoutStopSec is 90 s: it would SIGKILL a pass mid-delivery.
    assert timeout_stop_s(381.0, margin_s=DEFAULTS.stop_margin_s) > 90


def test_the_unit_restarts_after_the_configured_delay_and_stops_with_the_configured_margin() -> None:
    timings = UnitTimings(restart_sec_s=90, stop_margin_s=120)
    spec = dataclasses.replace(_spec(), timings=timings, timeout_stop_s=timeout_stop_s(381.0, margin_s=120))
    text = render_unit(spec)
    assert "RestartSec=90" in text.splitlines()
    assert "TimeoutStopSec=501" in text.splitlines()
    assert "# plus 120 s for a name lookup no budget interrupts: a stop lets the running pass finish" in text


# --- the configuration drop-in -------------------------------------------------------------------


def test_the_dropin_sets_only_the_state_directory() -> None:
    text = render_dropin(PurePosixPath("/var/lib/soundtouch-watchdog"))
    parsed = tomlkit.parse(text).unwrap()
    assert parsed == {"watchdog": {"state": {"directory": "/var/lib/soundtouch-watchdog"}}}


def test_the_dropin_is_byte_identical_every_time() -> None:
    directory = PurePosixPath("/var/lib/soundtouch-watchdog")
    assert render_dropin(directory) == render_dropin(directory)


def test_the_dropin_sorts_after_every_shipped_default() -> None:
    shipped = Path(__file__).parents[1] / "src" / "soundtouch_watchdog" / "adapters" / "config" / "defaultconfig.d"
    names = sorted([*(p.name for p in shipped.iterdir() if p.suffix == ".toml"), DROPIN_NAME])
    assert names[-1] == DROPIN_NAME


@pytest.mark.parametrize(
    ("data", "matches"),
    [
        (b'[watchdog.state]\ndirectory = "/var/lib/soundtouch-watchdog"\n', True),
        (b'# an older header\n[watchdog]\nstate = { directory = "/var/lib/soundtouch-watchdog" }\n', True),
        (b'[watchdog.state]\ndirectory = "/srv/elsewhere"\n', False),
        (b'[watchdog.state]\ndirectory = "/var/lib/soundtouch-watchdog"\n[email]\nsmtp_hosts = []\n', False),
        (b"[watchdog.state\n", False),
        (b"\xff\xfe", False),
    ],
    ids=["same-data", "other-wording-and-layout", "other-directory", "more-keys", "not-toml", "not-utf8"],
)
def test_a_dropin_is_ours_when_it_sets_the_same_data_whatever_its_comments(data: bytes, matches: bool) -> None:
    assert dropin_matches(data, PurePosixPath("/var/lib/soundtouch-watchdog")) is matches


@pytest.mark.parametrize(
    ("prefix", "old", "new", "same"),
    [
        ("", "", "", True),
        ("", "# ", "#  other words: ", True),
        ("; a comment systemd also skips\n\n", "\n", "\n\n", True),
        ("", "TimeoutStopSec=441", "TimeoutStopSec=561", False),
        ("", "ProtectHome=tmpfs\n", "", False),
    ],
    ids=["same", "other-comments", "blank-lines-and-semicolon-comment", "other-timeout", "a-line-less"],
)
def test_a_unit_sets_the_same_when_only_comments_and_blank_lines_differ(
    prefix: str, old: str, new: str, same: bool
) -> None:
    text = render_unit(_spec())
    edited = prefix + (text.replace(old, new) if old else text)
    assert unit_settings_match(edited.encode(), text) is same


def test_a_unit_file_that_is_not_utf8_sets_something_else() -> None:
    assert not unit_settings_match(b"\xff\xfe[Service]\n", render_unit(_spec()))


_UP = UnitStatus(active_state="active", sub_state="running", result="success", restarts=2, exit_status=0)


@pytest.mark.parametrize(
    ("now", "says"),
    [
        (_UP, None),
        (dataclasses.replace(_UP, restarts=3, exit_status=75), "w.service restarted 1 time(s) since the install"),
        (dataclasses.replace(_UP, sub_state="auto-restart", restarts=3), "w.service is not running"),
    ],
    ids=["same-restarts", "restarted-since", "restarting"],
)
def test_a_unit_that_restarted_since_the_start_failed_in_between(now: UnitStatus, says: str | None) -> None:
    failure = unit_failure("w.service", now, baseline=_UP)
    assert (failure is None) if says is None else (failure is not None and failure.startswith(says))


def test_restarts_before_the_start_are_no_failure_without_a_baseline() -> None:
    assert unit_failure("w.service", dataclasses.replace(_UP, restarts=9)) is None


@pytest.mark.parametrize(
    ("text", "version"),
    [
        ("systemd 259 (259.5-1)\n+PAM +AUDIT\n", 259),
        ("systemd 242\n", 242),
        ("systemd 237 (237-3ubuntu10.57)\n", 237),
        ("", None),
        ("Failed to connect to bus\n", None),
        ("systemd x\n", None),
    ],
    ids=["current", "minimum", "older", "empty", "error", "no-number"],
)
def test_the_systemd_version_is_the_first_lines_number(text: str, version: int | None) -> None:
    assert systemd_version(text) == version


def test_the_minimum_systemd_knows_every_property_the_sandbox_sets() -> None:
    # systemd-run --service-type=exec came in 240; RestrictSUIDSGID=, which the transient
    # self-check unit sets with the rest of the sandbox, in 242. A 240 or 241 refuses it as an
    # unknown assignment, after both files were written.
    assert MINIMUM_SYSTEMD == 242
    identity = RunIdentity(user="soundtouch-watchdog", group="soundtouch-watchdog")
    sandbox = service_sandbox(identity, state_directory_name="soundtouch-watchdog")
    assert any(prop.name == "RestrictSUIDSGID" for prop in sandbox)


def test_a_state_directory_with_quotes_and_non_ascii_round_trips() -> None:
    directory = PurePosixPath('/var/lib/a "b" \\ ü')
    parsed = tomlkit.parse(render_dropin(directory)).unwrap()
    assert parsed["watchdog"]["state"]["directory"] == str(directory)


# --- systemd's own verdict -----------------------------------------------------------------------

SYSTEMD_ANALYZE = shutil.which("systemd-analyze")
#: Arguments that need every escape an argument gets: quotes, a backslash, a specifier, a variable.
ARGUMENTS = ("--profile", 'p$1 %n "q" \\')


def _verify(unit: Path) -> CommandResult:
    # Through the command runner install-service itself uses: argv-only, bounded, C locale.
    assert SYSTEMD_ANALYZE is not None
    return run_command([SYSTEMD_ANALYZE, "verify", str(unit)], env_overrides={"LC_ALL": "C"}, timeout_s=120)


@pytest.mark.skipif(SYSTEMD_ANALYZE is None, reason="systemd-analyze is not installed on this host")
@pytest.mark.parametrize(
    "directory",
    ["plain", "with blank", "percent %n %%", "dollar $HOME ${USER}", "non-ascii üß", "semi ; star * amp &"],
    ids=["plain", "blank", "percent", "dollar", "non-ascii", "shell-specials"],
)
def test_systemd_analyze_verify_accepts_the_unit_and_finds_its_executable(tmp_path: Path, directory: str) -> None:
    # verify fails "is not executable: No such file or directory" when the unescaped path names
    # anything else, so a passing verify proves the escaping round-trips to the real file.
    executable = tmp_path / directory / "soundtouch-watchdog"
    executable.parent.mkdir()
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    unit = tmp_path / "soundtouch-watchdog.service"
    unit.write_text(render_unit(_spec(str(executable), global_arguments=ARGUMENTS)), encoding="utf-8")
    unit.chmod(0o644)
    result = _verify(unit)
    ours = [line for line in (result.stdout + result.stderr).splitlines() if unit.name in line]
    assert (result.returncode, ours) == (0, []), result.stdout + result.stderr


@pytest.mark.skipif(SYSTEMD_ANALYZE is None, reason="systemd-analyze is not installed on this host")
def test_systemd_analyze_verify_refuses_a_unit_whose_executable_is_not_there(tmp_path: Path) -> None:
    # The control: verify does look for the executable, so the test above can fail.
    unit = tmp_path / "soundtouch-watchdog.service"
    unit.write_text(render_unit(_spec(str(tmp_path / "absent" / "soundtouch-watchdog"))), encoding="utf-8")
    unit.chmod(0o644)
    result = _verify(unit)
    assert result.returncode != 0
    assert "is not executable" in result.stdout + result.stderr
