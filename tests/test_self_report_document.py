"""The watchdog's own messages and the clock repair reports as structure, and how two messages combine."""

from __future__ import annotations

from datetime import UTC

from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import owed_reports, with_clock_reports
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.mail_document import Repair, Repairs, Summary, WatchdogNote
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.self_report import (
    CorruptReport,
    SelfNotes,
    Start,
    compose_failing,
    compose_start,
    compose_test_alert,
    with_self_notes,
)

T0 = 1_789_998_000  # 2026-09-21 13:40 UTC
CORRUPT = CorruptReport(moved_to="/s.corrupt", found_at=T0)
SPEAKER = "F0F000000001"


def _held(*, result: ClockRepairResult = ClockRepairResult.HELD, fix: str | None = None) -> ClockRepairRecord:
    return ClockRepairRecord(
        at=T0,
        result=result,
        clock_before=None,
        source="ntp.example",
        clock_after=T0 + 25,
        detail="ntp.example rc 0",
        reported=False,
        fix=fix,
    )


def test_a_start_is_one_watchdog_note_in_trouble_only_when_it_reports_a_corrupt_state() -> None:
    clean = compose_start(Start(started_at=T0, last_pass_at=T0 - 60, state_read=True, corrupt=None), site="h", tz=UTC)
    corrupt = compose_start(Start(started_at=T0, last_pass_at=None, state_read=True, corrupt=CORRUPT), site="h", tz=UTC)
    assert clean.document is not None
    assert corrupt.document is not None
    assert [type(b) for b in clean.document.blocks] == [WatchdogNote]
    assert [b.trouble for b in clean.document.blocks if isinstance(b, WatchdogNote)] == [False]
    assert [b.trouble for b in corrupt.document.blocks if isinstance(b, WatchdogNote)] == [True]
    assert clean.document.parts == {MessagePart.START}
    assert corrupt.document.parts == {MessagePart.START, MessagePart.CORRUPT_STATE}
    assert corrupt.document.summary == Summary(site="h", notes=("started", "the state file was corrupt"))


def test_failing_passes_are_trouble_and_a_test_message_is_neither_trouble_nor_under_any_switch() -> None:
    failing = compose_failing(site="h", consecutive=3, error="OSError: disk full")
    test = compose_test_alert(site="h", host="pi", notifier="email", at=T0, tz=UTC)
    assert failing.document is not None
    assert test.document is not None
    assert failing.document.blocks[0] == WatchdogNote(lines=tuple(failing.body.splitlines()), trouble=True)
    assert failing.document.parts == {MessagePart.FAILING_PASSES}
    assert test.document.blocks[0] == WatchdogNote(lines=tuple(test.body.splitlines()), trouble=False)
    assert test.document.parts == frozenset()
    assert test.document.summary.notes == ("TEST message via email",)


def test_notes_go_ahead_of_the_digest_in_one_document_with_both_parts() -> None:
    digest = compose_failing(site="h", consecutive=2, error="x")
    combined = with_self_notes(digest, notes=SelfNotes(corrupt=CORRUPT, recovered=True), site="h", tz=UTC)
    assert combined is not None
    assert combined.document is not None
    assert digest.document is not None
    first, second = combined.document.blocks
    assert first == WatchdogNote(lines=tuple(combined.body.split("\n\n")[0].splitlines()), trouble=True)
    assert second == digest.document.blocks[0]
    assert combined.document.parts == {
        MessagePart.CORRUPT_STATE,
        MessagePart.PASSES_COMPLETE_AGAIN,
        MessagePart.FAILING_PASSES,
    }
    assert combined.document.title == combined.subject
    assert combined.body == render_text(combined.document)


def test_a_message_without_a_document_combines_as_text_alone() -> None:
    plain = Message(subject="[h] soundtouch-watchdog: 1 alert", body="Site\n  service-down", urgent=True)
    combined = with_self_notes(plain, notes=SelfNotes(recovered=True), site="h", tz=UTC)
    assert combined is not None
    assert combined.document is None
    assert combined.body == "Passes complete again.\n\nSite\n  service-down"


def test_passes_complete_again_alone_is_a_watchdog_note_out_of_trouble() -> None:
    message = with_self_notes(None, notes=SelfNotes(recovered=True), site="h", tz=UTC)
    assert message is not None
    assert message.document is not None
    assert message.document.blocks == (WatchdogNote(lines=("Passes complete again.",), trouble=False),)
    assert not message.urgent


def test_each_clock_repair_report_is_a_repair_record_with_the_values_the_text_shows() -> None:
    reports = owed_reports(
        {SPEAKER: _held(result=ClockRepairResult.NOT_CONNECTED, fix="ssh-keygen -R 192.0.2.1")},
        names={SPEAKER: "Kitchen"},
        window_s=60,
    )
    message = with_clock_reports(None, reports, site="h", tz=UTC)
    assert message is not None
    assert message.document is not None
    assert message.document.blocks == (
        Repairs(
            (
                Repair(
                    subject=SPEAKER,
                    speaker="Kitchen",
                    result="not-connected",
                    held=False,
                    dry_run=False,
                    clock_before="not read",
                    tried="ntp.example rc 0",
                    fix="ssh-keygen -R 192.0.2.1",
                    source="ntp.example",
                    clock_after="2026-09-21 13:40:25 UTC",
                    next_attempt="on the next pass",
                ),
            )
        ),
    )
    assert message.document.parts == {MessagePart.REPAIRS}
    assert message.document.summary == Summary(site="h", repairs=1)


def test_a_held_repair_is_marked_held() -> None:
    reports = owed_reports({SPEAKER: _held()}, names={SPEAKER: "Kitchen"}, window_s=60)
    message = with_clock_reports(None, reports, site="h", tz=UTC)
    assert message is not None
    assert message.document is not None
    [block] = message.document.blocks
    assert isinstance(block, Repairs)
    assert [report.held for report in block.reports] == [True]
