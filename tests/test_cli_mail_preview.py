"""The mail-preview command end to end: the real CLI, the real composers and renderer, a spy notifier.

The pages are read back with ``html.parser`` only far enough to show each is a whole page of its
kind; what a card says is ``test_html_mail.py``'s business.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from datetime import UTC
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from conftest import runs_as_root
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.cli.commands import mail_preview as mail_preview_command
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.serve import SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.notifiers.email import html_renderer
from soundtouch_watchdog.adapters.notifiers.html_mail import PAGE_BYTES
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.adapters.state.settings_file import SettingsFile
from soundtouch_watchdog.application.mail_preview import (
    PreviewContext,
    Sample,
    SampleWithoutDocumentError,
    sample_messages,
    worst_case,
)
from soundtouch_watchdog.application.wifi_preview import worst_report
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.spoken import ENGLISH, Language, Words
from soundtouch_watchdog.domain.wifi_report import HourState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner, Result

    from soundtouch_watchdog.application.ports import Notifier

NOW = 1_790_519_120
KINDS = [
    "alerts",
    "recoveries",
    "first-pass-summary",
    "start",
    "failing-passes",
    "passes-complete-again",
    "corrupt-state",
    "repairs",
    "dry-run-repair",
    "preset-repair",
    "preset-repairs",
    "power-presses",
    "site-unreachable",
    "held-back",
    "test-alert",
    "wifi-report",
    "wifi-report-worst-case",
    "wifi-report-with-alerts",
    "wifi-report-not-made",
    "worst-case",
]


def _data(tmp_path: Path) -> dict[str, Any]:
    return {"watchdog": {"alerts": {"site": "home"}, "state": {"directory": str(tmp_path / "state")}}}


def _factory(
    data: dict[str, Any],
    *,
    notifiers: tuple[Notifier, ...] = (),
    make: Callable[[AppServices], AppServices] = lambda services: services,
) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def chosen(**_kwargs: Any) -> tuple[Notifier, ...]:
        return notifiers

    def build() -> AppServices:
        services = dataclasses.replace(build_testing(now=NOW), get_config=get_config)
        return make(dataclasses.replace(services, configured_notifiers=chosen))

    return build


def _envelope(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def test_out_writes_one_page_per_kind_and_the_worst_case(cli_runner: CliRunner, tmp_path: Path) -> None:
    out = tmp_path / "pages" / "new"
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--out", str(out), "--json"], obj=_factory(_data(tmp_path))
    )
    assert result.exit_code == 0, result.output
    envelope = _envelope(result)
    assert envelope["ok"] is True
    assert envelope["data"]["sent"] is None
    assert envelope["data"]["files"] == [str(out / f"{kind}.html") for kind in KINDS]
    for kind in KINDS:
        page = (out / f"{kind}.html").read_text(encoding="utf-8")
        assert page.startswith("<!DOCTYPE html>")
        # Only the subject of the --send mail is labelled; a page is the real thing (P11).
        assert "[PREVIEW]" not in page
        assert page.endswith("</html>")
        assert "[home] soundtouch-watchdog" in page
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("asked", [(), ("--language", "de")], ids=["set", "asked"])
def test_the_pages_and_the_mail_are_in_the_language_set_or_asked_for(
    asked: tuple[str, ...], cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    german = Words(
        language=Language.DE,
        texts={"[{site}] soundtouch-watchdog: {what}": "[{site}] soundtouch-watchdog: PROBE {what}"},
        nouns={},
        decimal=",",
    )

    def words_of(language: Language) -> Words:
        return german if language is Language.DE else ENGLISH

    monkeypatch.setattr(mail_preview_command, "words_of", words_of)
    data = _data(tmp_path)
    if not asked:
        data["watchdog"].setdefault("messages", {})["language"] = "de"
    email = SpyNotifier("email")
    built = _factory(data, notifiers=(email,))
    written = cli_runner.invoke(cli_mod.cli, ["mail-preview", "--out", str(tmp_path / "out"), *asked], obj=built)
    mailed = cli_runner.invoke(cli_mod.cli, ["mail-preview", "--send", *asked], obj=built)
    assert (written.exit_code, mailed.exit_code) == (0, 0), written.output + mailed.output
    assert "[home] soundtouch-watchdog: PROBE" in (tmp_path / "out" / "alerts.html").read_text(encoding="utf-8")
    assert email.sent[0].subject.startswith("[PREVIEW] [home] soundtouch-watchdog: PROBE ")


@pytest.mark.parametrize(
    ("asked", "german"), [((), True), (("--language", "en"), False)], ids=["changed", "asked-for-another"]
)
def test_the_samples_are_in_the_changed_language_unless_another_is_asked_for(
    asked: tuple[str, ...], german: bool, cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    path = state_file(load_watchdog_settings(data).state)
    store = FileStateStore(path, clock=FixedClock(NOW), create=True)
    with store.lock():
        store.load()
    SettingsFile(path, clock=FixedClock(NOW)).change("messages.language", "de")
    email = SpyNotifier("email")
    built = _factory(data, notifiers=(email,))
    written = cli_runner.invoke(cli_mod.cli, ["mail-preview", "--out", str(tmp_path / "out"), *asked], obj=built)
    mailed = cli_runner.invoke(cli_mod.cli, ["mail-preview", "--send", *asked], obj=built)
    assert (written.exit_code, mailed.exit_code) == (0, 0), written.output + mailed.output
    page = (tmp_path / "out" / "test-alert.html").read_text(encoding="utf-8")
    assert ("TESTNACHRICHT" in page, "TEST message" in page) == (german, not german)
    assert ("Lautsprecher" in email.sent[0].body) is german


@pytest.mark.parametrize(("asked", "told"), [((), 1), (("--language", "it"), 0)], ids=["set", "asked"])
def test_changes_that_cannot_be_read_are_told_only_where_the_language_depends_on_them(
    asked: tuple[str, ...], told: int, cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    state_file(load_watchdog_settings(data).state).with_name("settings.json").mkdir(parents=True)
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--out", str(tmp_path / "out"), *asked], obj=_factory(data)
    )
    assert result.exit_code == 0, result.output
    assert result.stderr.count("Warning: the settings changed at run time could not be read") == told


def test_the_worst_case_holds_eight_speakers_every_alerting_kind_and_the_long_names() -> None:
    context = PreviewContext(site="home", host="pi", now=NOW, tz=None, account_ending_chars=4)
    message = worst_case(context)
    assert message.document is not None
    assert message.urgent
    for name in ("Living room speaker by the big window on the second floor", "Office-" + "x" * 90, "Garage"):
        assert name in message.body
    assert "Clock repairs:" in message.body
    assert "Preset repairs:" in message.body
    assert "Last-known-good taken so far:" in message.body
    assert message.body.startswith("Held back by the limit of one message every 60 min")
    assert ": dry-run\n" in message.body
    assert [sample.name for sample in sample_messages(context)] == KINDS


def test_send_mails_the_worst_case_through_the_email_notifier_alone(cli_runner: CliRunner, tmp_path: Path) -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--send", "--json"], obj=_factory(_data(tmp_path), notifiers=(email, ntfy))
    )
    assert result.exit_code == 0, result.output
    assert _envelope(result)["data"] == {"files": [], "sent": {"ok": True, "reason": None}}
    [sent] = email.sent
    expected = worst_case(PreviewContext(site="home", host="pi", now=NOW, tz=None, account_ending_chars=4))
    assert sent.document is not None
    # Labelled like test-alert's mail, so no recipient takes the preview for a real alert storm (P11).
    assert sent.subject == "[PREVIEW] " + expected.subject
    # Only the subject: the text and the page are the real worst case, unlabelled (P11).
    assert (sent.document, sent.body) == (expected.document, expected.body)
    assert ntfy.sent == []


def test_a_failed_send_exits_1_with_the_reason(cli_runner: CliRunner, tmp_path: Path) -> None:
    email = SpyNotifier("email", fails_with="relay refused")
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--send"], obj=_factory(_data(tmp_path), notifiers=(email,))
    )
    assert result.exit_code == 1
    assert result.stdout.strip() == "email failed: relay refused"


def test_send_with_no_email_notifier_is_a_configuration_refusal(cli_runner: CliRunner, tmp_path: Path) -> None:
    ntfy = SpyNotifier("ntfy")
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--send", "--json"], obj=_factory(_data(tmp_path), notifiers=(ntfy,))
    )
    assert result.exit_code == 78
    assert _envelope(result)["error"]["kind"] == "config"
    assert "--send: no email notifier is configured" in result.stderr
    assert ntfy.sent == []


def test_neither_or_both_of_out_and_send_is_refused_with_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    email = SpyNotifier("email")
    for argv in (["mail-preview"], ["mail-preview", "--send", "--out", str(tmp_path / "p")]):
        result = cli_runner.invoke(cli_mod.cli, [*argv, "--json"], obj=_factory(_data(tmp_path), notifiers=(email,)))
        assert result.exit_code == 2, argv
        assert _envelope(result)["error"]["kind"] == "usage"
    assert email.sent == []
    assert not (tmp_path / "p").exists()


class _Visible(HTMLParser):
    """The text of a page a reader sees: everything but the head and the hidden preview."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self._hidden = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("head", "div") and not self._hidden and (tag == "head" or "st-preview" in str(dict(attrs))):
            self._hidden = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._hidden:
            self._hidden = ""

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.text += data


def test_the_recoveries_page_has_ok_cards_for_a_speaker_and_the_site_and_no_alert() -> None:
    [sample] = [
        s
        for s in sample_messages(PreviewContext(site="home", host="pi", now=NOW, tz=None, account_ending_chars=4))
        if s.name == "recoveries"
    ]
    assert sample.message.subject == "[home] soundtouch-watchdog: 2 recovered"
    visible = _Visible()
    visible.feed(html_renderer(host="pi")(sample.document))
    text = visible.text
    assert text.startswith(f"{chr(0x2713)} 2 recovered - site home")
    assert "ALERT" not in text
    assert text.count(f"{chr(0x2713)} OK") == 2
    # The Site card names what came back; a speaker's own card, holding only its recovery, needs no name.
    site = text.index(f"Site{chr(0x2713)} OK{chr(0x2713)} AfterTouch service: service-down fine again")
    badge = text.index(f"{chr(0x2713)} OK", text.index("Bedroom", site))
    assert text.index(f"{chr(0x2713)} unreachable fine again", badge) > badge
    assert "Bedroom: unreachable" not in text


def test_the_kinds_main_added_have_pages_of_their_own() -> None:
    context = PreviewContext(site="home", host="pi", now=NOW, tz=None, account_ending_chars=4)
    pages: dict[str, str] = {}
    for sample in sample_messages(context):
        visible = _Visible()
        visible.feed(html_renderer(host="pi")(sample.document))
        pages[sample.name] = visible.text
    # unreachable_scope = "site": one fault for every speaker away, in the Site card.
    assert "Site! ALERTSpeakers: Bedroom, Hall, Office-" in pages["site-unreachable"]
    assert pages["site-unreachable"].count("ALERT") == 1
    # The hourly floor's note, alone: one OK Watchdog card.
    assert f"Watchdog{chr(0x2713)} OK" in pages["held-back"]
    assert "Held back by the limit of one message every 60 min: 2 messages" in pages["held-back"]
    # A dry run is neither fixed nor broken (P4).
    assert f"{chr(0x2022)} DRY RUN" in pages["dry-run-repair"]
    assert "WATCHING" not in pages["dry-run-repair"]
    assert "Repair: dry-run" in pages["dry-run-repair"]


def test_the_worst_case_shows_every_state_an_hour_can_have() -> None:
    speakers = [(f"F0F00000000{index}", f"Speaker {index}") for index in range(8)]
    report = worst_report(speakers, site="home", now=NOW, tz=UTC)
    assert {cell.state for speaker in report.speakers for day in speaker.days for cell in day.cells} == {*HourState}


def test_the_wifi_pages_hold_every_hour_state_the_event_cap_and_a_report_under_alerts() -> None:
    context = PreviewContext(site="home", host="pi", now=NOW, tz=UTC, account_ending_chars=4)
    samples = {sample.name: sample for sample in sample_messages(context)}
    worst = samples["wifi-report-worst-case"]
    grids = re.findall(r"^  2026-\d\d-\d\d  ([DNWC?F.-]{24})  lost", worst.message.body, re.MULTILINE)
    assert len(grids) == 8 * 7
    assert set("".join(grids)) == set("DNWC?F.-")
    # A dropout in each of the 24 hours of one day, of which the text tells eight.
    left_out = re.findall(r"^    \+([0-9]+) more events$", worst.message.body, re.MULTILINE)
    assert max(int(more) for more in left_out) >= 16
    page = html_renderer(host="pi")(worst.document)
    assert len(page.encode()) <= PAGE_BYTES
    usual = samples["wifi-report"].message
    assert "Wi-Fi 2026-" in usual.subject
    assert "ap-hall" in usual.body
    assert "! NO ANSWER" in html_renderer(host="pi")(samples["wifi-report"].document)
    both = samples["wifi-report-with-alerts"]
    assert both.message.urgent
    assert both.message.body.startswith(samples["alerts"].message.body)
    assert len(html_renderer(host="pi")(both.document).encode()) <= PAGE_BYTES


def test_every_sample_shows_every_account_by_the_configured_ending_latch_line_included() -> None:
    # Six characters configured: the samples show each account by six, in the group labels, the
    # repair reports and the latch line the judging pass words alike.
    samples = sample_messages(PreviewContext(site="home", host="pi", now=NOW, tz=None, account_ending_chars=6))
    bodies = {sample.name: sample.message.body for sample in samples}
    endings = {ending for body in bodies.values() for ending in re.findall(r"\.\.\.([0-9a-f]+)", body)}
    assert endings == {"8a1c3e", "7b9c0d"}
    latch = [line for line in bodies["preset-repairs"].splitlines() if "latched off until" in line]
    assert latch
    assert all("account ...7b9c0d, preset repair spread: " in line for line in latch)


def test_a_sample_without_a_document_is_an_error_not_a_page_left_out() -> None:
    # The CLI cannot be handed such a sample without patching sample_messages; the seam is Sample itself.
    plain = Sample(name="plain", message=Message(subject="s", body="b", urgent=False))
    with pytest.raises(SampleWithoutDocumentError, match="the plain sample carries no document"):
        _ = plain.document


def test_an_existing_file_as_out_is_an_io_refusal(cli_runner: CliRunner, tmp_path: Path) -> None:
    occupied = tmp_path / "pages"
    occupied.write_text("x", encoding="utf-8")
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--out", str(occupied), "--json"], obj=_factory(_data(tmp_path))
    )
    assert result.exit_code == 2, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, "mail-preview", "io")
    assert f"--out: could not write the pages to {occupied}" in envelope["error"]["message"]
    assert occupied.read_text(encoding="utf-8") == "x"


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not write: POSIX modes, and root writes into any directory",
)
def test_an_out_directory_this_user_may_not_write_is_an_io_refusal(cli_runner: CliRunner, tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        args = ["mail-preview", "--out", str(locked / "pages"), "--json"]
        result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path)))
    finally:
        locked.chmod(0o755)
    assert result.exit_code == 2, result.output
    envelope = _envelope(result)
    assert (envelope["ok"], envelope["command"], envelope["error"]["kind"]) == (False, "mail-preview", "io")
    assert not (locked / "pages").exists()


def test_a_directory_that_cannot_be_made_exits_2(cli_runner: CliRunner, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    result = cli_runner.invoke(
        cli_mod.cli, ["mail-preview", "--out", str(blocker / "pages"), "--json"], obj=_factory(_data(tmp_path))
    )
    assert result.exit_code == 2
    assert _envelope(result)["error"]["kind"] == "io"
    assert "--out: could not write the pages to" in result.stderr


# --- a crash of the command itself --------------------------------------------------------------

#: The text of the crash: what the command must never print, for an exception may quote a secret.
CRASH_TEXT = "relay smtp://owner:MAIL-SECRET-SENTINEL-4711@mail.example refused"


def _explode(*_args: object) -> NoReturn:
    raise RuntimeError(CRASH_TEXT)


def _clock_that_breaks(services: AppServices) -> AppServices:
    # Composing the samples reads the clock first: a clock that raises crashes the --out path.
    return dataclasses.replace(services, now=_explode)


@pytest.mark.parametrize("send", [False, True], ids=["out-clock-raises", "send-notifier-raises"])
def test_a_crash_of_the_command_itself_is_an_internal_envelope_naming_the_type_alone(
    cli_runner: CliRunner, tmp_path: Path, caplog: pytest.LogCaptureFixture, send: bool
) -> None:
    caplog.set_level(logging.DEBUG)
    # A notifier is to answer, not raise (ports.Notifier): one that does is a programming error, a crash.
    if send:
        factory = _factory(_data(tmp_path), notifiers=(SpyNotifier("email", on_send=_explode),))
    else:
        factory = _factory(_data(tmp_path), make=_clock_that_breaks)
    args = ["mail-preview", *(["--send"] if send else ["--out", str(tmp_path / "pages")]), "--json"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=factory)
    assert result.exit_code == 2, result.output
    assert _envelope(result) == {
        "ok": False,
        "command": "mail-preview",
        "error": {
            "kind": "internal",
            "message": "RuntimeError",
            "problems": [{"kind": "internal", "message": "RuntimeError"}],
        },
    }
    assert "Traceback" not in result.output
    (record,) = [record for record in caplog.records if record.getMessage() == "mail-preview failed"]
    assert (record.levelno, record.__dict__["error"]) == (logging.ERROR, "RuntimeError")
    logged = "\n".join(record.getMessage() + repr(record.__dict__) for record in caplog.records)
    assert "MAIL-SECRET-SENTINEL" not in result.output
    assert "MAIL-SECRET-SENTINEL" not in logged
    assert not (tmp_path / "pages").exists()


def test_traceback_shows_where_mail_preview_crashed_but_not_the_exception_text(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    args = ["--traceback", "mail-preview", "--out", str(tmp_path / "pages"), "--json"]
    result = cli_runner.invoke(cli_mod.cli, args, obj=_factory(_data(tmp_path), make=_clock_that_breaks))
    assert result.exit_code == 2, result.output
    assert "Traceback (most recent call last)" in result.stderr
    assert "_explode" in result.stderr
    assert "MAIL-SECRET-SENTINEL" not in result.output
    assert _envelope(result)["error"]["kind"] == "internal"
