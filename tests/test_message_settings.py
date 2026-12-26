"""The per-notifier message switches as the configuration states them."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.cli.config_load import rejection_problems
from soundtouch_watchdog.adapters.config.watchdog import MessagesSettings, WatchdogSettings, message_routing
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.routing import MessagePart, NotifierSwitches

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = ROOT / "src/soundtouch_watchdog/adapters/config/defaultconfig.d"
REFERENCE = ROOT / "CONFIG.md"


def _refused(section: dict[str, object]) -> tuple[str, ...]:
    with pytest.raises(ValidationError) as caught:
        WatchdogSettings.model_validate(section)
    return rejection_problems(caught.value, section="watchdog")


def test_the_shipped_file_and_the_reference_name_one_command_for_an_update_scripts_level() -> None:
    # `config` shows neither a level changed without a file nor always one of the three words.
    shipped = DEFAULTS.joinpath("64-watchdog-messages.toml").read_text(encoding="utf-8")
    reference = REFERENCE.read_text(encoding="utf-8")
    for text in (shipped, reference):
        assert "soundtouch-watchdog settings list --json" in text
        assert "messages.updates" in text
        assert "--section watchdog.messages" not in text


def test_every_message_is_sent_on_an_error_only_by_default_and_ntfys_wifi_report_never() -> None:
    routing = message_routing(WatchdogSettings(), notifiers=("email", "ntfy"))
    on_error = frozenset(MessagePart) - {MessagePart.BASELINE_SUMMARY}
    # The clock repair and the sampling are off by default, so their reports count for nothing yet.
    email = NotifierSwitches(parts=on_error, on_error=on_error, repair_on=False, wifi_on=False)
    without = on_error - {MessagePart.WIFI_REPORT}
    ntfy = NotifierSwitches(parts=without, on_error=without, repair_on=False, wifi_on=False)
    assert routing.by_notifier == {"email": email, "ntfy": ntfy}


@pytest.mark.parametrize(
    ("said", "level"),
    [
        (True, "always"),
        (False, "never"),
        # What an environment variable or a .env line brings.
        ("true", "always"),
        ("False", "never"),
        ("always", "always"),
        ("on_error", "on_error"),
        (" Never ", "never"),
    ],
)
def test_a_level_is_one_of_three_words_and_true_and_false_still_work(said: object, level: str) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"ntfy": {"wifi_report": said, "start": said}}})
    assert (settings.messages.ntfy.wifi_report.value, settings.messages.ntfy.start.value) == (level, level)


@pytest.mark.parametrize(
    ("said", "level"),
    [(said, "always") for said in (1, "1", "on", "ON", "yes", "Yes", "t", "T", "y", "TRUE")]
    + [(said, "never") for said in (0, "0", "off", "Off", "no", "NO", "f", "F", "n", "FALSE")],
)
def test_every_spelling_of_yes_and_no_a_switch_takes_is_always_or_never(said: object, level: str) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"updates": said, "email": {"start": said}}})
    assert (settings.messages.updates.value, settings.messages.email.start.value) == (level, level)


@pytest.mark.parametrize("said", ["sometimes", "", 2, 0.5, None])
def test_any_other_level_is_refused_by_its_key_naming_the_three(said: object) -> None:
    [line] = _refused({"messages": {"email": {"start": said}}})
    assert line.startswith("watchdog.messages.email.start:")
    assert all(word in line for word in ("always", "on_error", "never"))


@pytest.mark.parametrize(
    ("start_outage_s", "intervals", "outage_s"),
    [
        (3600, {"site_pass_s": 600}, 3600),
        (7200, {"site_pass_s": 600}, 7200),
        (3600, {"site_pass_s": 7200}, 14_400),
        (3600, {"site_pass_s": 1500, "stale_after_site_intervals": 3}, 4500),
    ],
    ids=["shipped", "longer", "passes-far-apart", "stale-later"],
)
def test_an_outage_is_never_shorter_than_what_self_check_calls_stale(
    start_outage_s: int, intervals: dict[str, int], outage_s: int
) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"start_outage_s": start_outage_s}, "intervals": intervals})
    assert message_routing(settings, notifiers=("email",)).start_outage_s == outage_s


@pytest.mark.parametrize("taken", [60, 604_800])
def test_an_outage_may_be_a_minute_to_a_week(taken: int) -> None:
    assert MessagesSettings(start_outage_s=taken).start_outage_s == taken


@pytest.mark.parametrize("refused", [59, 604_801])
def test_an_outage_shorter_than_a_minute_or_longer_than_a_week_is_refused_by_its_key(refused: int) -> None:
    with pytest.raises(ValidationError) as caught:
        MessagesSettings(start_outage_s=refused)
    assert [error["loc"] for error in caught.value.errors()] == [("start_outage_s",)]


@pytest.mark.parametrize(
    ("section", "level"), [({}, "on_error"), ({"updates": True}, "always"), ({"updates": "never"}, "never")]
)
def test_the_level_for_an_update_script_is_read_and_reaches_no_notifier(section: dict[str, object], level: str) -> None:
    settings = WatchdogSettings.model_validate({"messages": section})
    assert settings.messages.updates == level
    assert message_routing(settings, notifiers=("email",)) == message_routing(WatchdogSettings(), notifiers=("email",))


@pytest.mark.parametrize("section", [{}, {"alerts": True}], ids=["no-table", "a-table-without-the-key"])
def test_ntfy_gets_the_wifi_report_only_when_its_own_key_says_so(section: dict[str, bool]) -> None:
    # The shipped file is not the only source: a site's own ntfy table must not switch it on by leaving it out.
    unsaid = WatchdogSettings.model_validate({"messages": {"ntfy": section}})
    said = WatchdogSettings.model_validate({"messages": {"ntfy": {**section, "wifi_report": True}}})
    carried = [
        message_routing(settings, notifiers=("ntfy",)).by_notifier["ntfy"].carries(MessagePart.WIFI_REPORT)
        for settings in (unsaid, said)
    ]
    assert carried == [False, True]


def test_a_switch_turned_off_reaches_only_its_notifier() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"email": {"recoveries": False}}})
    routing = message_routing(settings, notifiers=("email", "ntfy"))
    assert not routing.by_notifier["email"].carries(MessagePart.RECOVERIES)
    assert routing.by_notifier["ntfy"].carries(MessagePart.RECOVERIES)


@pytest.mark.parametrize("part", list(MessagePart))
def test_each_key_switches_its_own_part(part: MessagePart) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"email": {part.value: False}}})
    switches = message_routing(settings, notifiers=("email",)).by_notifier["email"]
    shipped = message_routing(WatchdogSettings(), notifiers=("email",)).by_notifier["email"]
    assert switches.parts == shipped.parts - {part}


def test_muted_kinds_are_read_by_their_value() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"email": {"muted_kinds": ["clock-reset"]}}})
    switches = message_routing(settings, notifiers=("email",)).by_notifier["email"]
    assert switches.muted_kinds == frozenset({FindingKind.CLOCK_RESET})


def test_a_table_for_a_notifier_that_is_not_configured_has_no_effect() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"ntfy": {"alerts": False}}})
    assert set(message_routing(settings, notifiers=("email",)).by_notifier) == {"email"}


def test_an_unknown_kind_is_refused_by_its_key() -> None:
    [line] = _refused({"messages": {"email": {"muted_kinds": ["unreachabel"]}}})
    assert line.startswith("watchdog.messages.email.muted_kinds.0:")


def test_a_kind_that_never_alerts_is_refused_as_nothing_to_mute() -> None:
    [line] = _refused({"messages": {"email": {"muted_kinds": ["unregistered"]}}})
    assert "never alert" in line


def test_an_unknown_switch_is_refused() -> None:
    [line] = _refused({"messages": {"email": {"alert": False}}})
    assert line.startswith("watchdog.messages.email.alert:")


def test_the_old_start_message_key_is_refused_naming_the_new_one() -> None:
    [line] = _refused({"heartbeat": {"start_message": False}})
    assert line == (
        "watchdog.heartbeat: start_message has moved: set start in [watchdog.messages.email] and "
        "[watchdog.messages.ntfy] instead"
    )


#: The seven switches older than ``repairs``, all off: a notifier silenced before the upgrade.
SEVEN_OFF = dict.fromkeys(
    ("start", "corrupt_state", "alerts", "recoveries", "first_pass_summary", "failing_passes", "passes_complete_again"),
    False,
)
#: Long enough for one slow pass (195 s) plus the default repair budget (150 s).
ROOMY = {"pass_deadline_s": 346}


@pytest.mark.parametrize(
    ("repair", "silent"),
    [
        ({}, True),
        ({"enabled": True, "kinds": ["account-short"], "speaker_service_url": "http://192.0.2.10:8000"}, False),
        ({"enabled": True, "kinds": ["clock-reset"]}, False),
        ({"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}, False),
    ],
    ids=["repair-off", "account-repair-only", "clock-dry-run", "clock-live"],
)
def test_a_notifier_with_the_seven_older_switches_off_is_silent_unless_a_repair_reports(
    repair: dict[str, object], *, silent: bool
) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"ntfy": SEVEN_OFF}, "intervals": ROOMY, "repair": repair})
    routing = message_routing(settings, notifiers=("ntfy",))
    assert routing.by_notifier["ntfy"].carries(MessagePart.REPAIRS)
    assert routing.by_notifier["ntfy"].silent is silent
    assert routing.sends_nothing is silent
    assert routing.heard_from() == (() if silent else ("ntfy",))


@pytest.mark.parametrize(("enabled", "silent"), [(False, True), (True, False)], ids=["sampling-off", "sampling-on"])
def test_the_wifi_report_switch_keeps_a_notifier_from_silence_only_while_sampling_is_on(
    *, enabled: bool, silent: bool
) -> None:
    settings = WatchdogSettings.model_validate(
        {"messages": {"email": {**SEVEN_OFF, "repairs": False}}, "wifi": {"enabled": enabled}}
    )
    routing = message_routing(settings, notifiers=("email",))
    assert routing.by_notifier["email"].carries(MessagePart.WIFI_REPORT)
    assert routing.by_notifier["email"].silent is silent
    assert routing.sends_nothing is silent
