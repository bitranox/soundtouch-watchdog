"""The watchdog's messages about itself: its start, a streak of failing passes, its recovery, a corrupt state.

Each is a :class:`Message` like the digest's: the subject names the site, every field that came
from elsewhere (a path, an exception's text) is stripped of control characters and bounded, and
times are shown in the configured zone.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.self_report import (
    CorruptReport,
    SelfNotes,
    Start,
    compose_failing,
    compose_start,
    compose_test_alert,
    with_self_notes,
)
from soundtouch_watchdog.domain.text import without_url_secrets

VIENNA = ZoneInfo("Europe/Vienna")
#: 2026-09-27 20:25:20 UTC, 22:25 in Vienna (CEST).
NOW = 1_790_540_720
TOKEN = "hc-TOKEN-SENTINEL-4711"


def test_a_start_after_a_completed_pass_names_the_gap_in_the_configured_zone() -> None:
    message = compose_start(
        Start(started_at=NOW, last_pass_at=NOW - 3 * 3600, state_read=True, corrupt=None), site="home", tz=VIENNA
    )
    assert message.subject == "[home] soundtouch-watchdog: started"
    assert (
        message.body == "Was not running from 2026-09-27 19:25 CEST (its last completed pass) to 2026-09-27 22:25 CEST."
    )
    assert not message.urgent


def test_a_first_ever_start_says_so_instead_of_a_gap() -> None:
    message = compose_start(
        Start(started_at=NOW, last_pass_at=None, state_read=True, corrupt=None), site="home", tz=VIENNA
    )
    assert message.body == "Started at 2026-09-27 22:25 CEST for the first time: no pass has completed before."
    assert "not running" not in message.body


def test_a_start_that_could_not_read_the_state_says_the_gap_is_not_known() -> None:
    message = compose_start(
        Start(started_at=NOW, last_pass_at=None, state_read=False, corrupt=None), site="home", tz=VIENNA
    )
    assert (
        message.body
        == "Started at 2026-09-27 22:25 CEST; how long it was not running is not known: its state could not be read."
    )


def test_a_start_over_a_corrupt_state_reports_where_it_went_and_never_calls_it_a_first_start() -> None:
    corrupt = CorruptReport(moved_to="/var/lib/w/state.json.corrupt-1790540000", found_at=NOW - 720)
    message = compose_start(
        Start(started_at=NOW, last_pass_at=None, state_read=True, corrupt=corrupt), site="home", tz=VIENNA
    )
    assert message.subject == "[home] soundtouch-watchdog: started; the state file was corrupt"
    assert message.urgent
    lines = message.body.split("\n")
    assert lines[0] == (
        "Started at 2026-09-27 22:25 CEST; how long it was not running is not known: its state file was corrupt."
    )
    assert lines[1] == (
        "The state file was corrupt and was moved aside to /var/lib/w/state.json.corrupt-1790540000 at "
        "2026-09-27 22:13 CEST; a fresh state was started, so every speaker's last-known-good is taken anew."
    )
    assert "first time" not in message.body


def test_a_path_with_control_characters_cannot_forge_a_line() -> None:
    corrupt = CorruptReport(moved_to="/x/state.json\nFAKE: all fine\x1b[2J", found_at=NOW)
    message = compose_start(
        Start(started_at=NOW, last_pass_at=NOW, state_read=True, corrupt=corrupt), site="home", tz=VIENNA
    )
    assert len(message.body.split("\n")) == 2
    assert "\x1b" not in message.body


def test_a_failing_report_names_the_streak_and_the_error_without_a_secret() -> None:
    error = f"ConnectError: could not reach https://user:pw@hc-ping.example/ping/{TOKEN}?x=1\nnext"
    message = compose_failing(site="home", consecutive=3, error=error)
    assert message.subject == "[home] soundtouch-watchdog: 3 passes failed in a row"
    assert message.urgent
    assert message.body == (
        "The last 3 passes failed; the latest with: ConnectError: could not reach https://hc-ping.example/... next\n"
        "It keeps trying; a message follows once a pass completes again."
    )
    for secret in (TOKEN, "user:pw", "x=1"):
        assert secret not in message.body


def test_a_long_error_is_bounded() -> None:
    message = compose_failing(site="home", consecutive=5, error="RuntimeError: " + "x" * 5000)
    assert len(message.body) < 500


def test_url_secrets_are_removed_but_the_host_stays() -> None:
    text = f"GET http://192.0.2.10:8000/api/devices failed; ping https://a:b@hc.example:8443/p/{TOKEN}#f; no url here"
    assert without_url_secrets(text) == (
        "GET http://192.0.2.10:8000/... failed; ping https://hc.example:8443/... no url here"
    )


def test_a_url_without_a_path_is_kept_as_it_is() -> None:
    assert without_url_secrets("see https://ntfy.sh and done") == "see https://ntfy.sh and done"


def test_notes_alone_make_a_message_of_their_own() -> None:
    message = with_self_notes(None, notes=SelfNotes(recovered=True, failed_in_a_row=4), site="home", tz=VIENNA)
    assert message is not None
    # The message also carries its document now; what it says is still exactly this.
    assert (message.subject, message.body, message.urgent) == (
        "[home] soundtouch-watchdog: passes complete again",
        "Passes complete again, after 4 failed in a row.",
        False,
    )


def test_a_recovery_whose_streak_is_not_known_says_so_without_a_count() -> None:
    message = with_self_notes(None, notes=SelfNotes(recovered=True, failed_in_a_row=0), site="home", tz=VIENNA)
    assert message is not None
    assert message.body == "Passes complete again."


def test_notes_ride_ahead_of_a_pass_message_and_join_its_subject() -> None:
    digest = Message(subject="[home] soundtouch-watchdog: 1 alert", body="Site\n  service-down", urgent=True)
    corrupt = CorruptReport(moved_to="/s/state.json.corrupt-1", found_at=NOW)
    message = with_self_notes(
        digest, notes=SelfNotes(corrupt=corrupt, recovered=True, failed_in_a_row=3), site="home", tz=VIENNA
    )
    assert message is not None
    assert message.subject == "[home] soundtouch-watchdog: 1 alert; the state file was corrupt; passes complete again"
    assert message.urgent
    lines = message.body.split("\n")
    assert lines[0].startswith("The state file was corrupt and was moved aside to /s/state.json.corrupt-1 at")
    assert lines[1] == "Passes complete again, after 3 failed in a row."
    assert lines[2:] == ["", "Site", "  service-down"]


def test_no_notes_leave_the_pass_message_as_it_is() -> None:
    digest = Message(subject="s", body="b", urgent=False)
    assert with_self_notes(digest, notes=SelfNotes(), site="home", tz=VIENNA) is digest
    assert with_self_notes(None, notes=SelfNotes(), site="home", tz=VIENNA) is None


# --- the test message ---------------------------------------------------------------------------


def test_a_test_message_names_the_site_the_host_the_time_and_the_notifier_and_says_it_is_a_test() -> None:
    message = compose_test_alert(site="home", host="watchdog-host", notifier="ntfy", at=NOW, tz=VIENNA)
    assert message.subject == "[home] soundtouch-watchdog: TEST message via ntfy"
    assert message.body == (
        "This is a test message from soundtouch-watchdog on watchdog-host at 2026-09-27 22:25 CEST, "
        "sent through the ntfy notifier.\n"
        "Nothing is wrong: it only shows that this notifier reaches you."
    )
    # Sent like an alert, so it proves the alert's way to the owner (a phone that sounds).
    assert message.urgent


def test_a_test_message_strips_control_characters_and_bounds_what_came_from_elsewhere() -> None:
    message = compose_test_alert(
        site="home", host="evil\nFAKE: all fine" + "x" * 1000, notifier="ntfy", at=NOW, tz=None
    )
    first = message.body.splitlines()[0]
    assert "evilFAKE: all fine" in first
    assert len(message.body.splitlines()) == 2
    assert len(first) < 500
