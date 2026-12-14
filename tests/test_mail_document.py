"""The message as structure, and its plain text.

The records are built by hand here, so each layout rule of the text renderer is pinned on its own:
where a block starts, what is indented how far, and what a combined document holds.
"""

from __future__ import annotations

from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.mail_document import (
    AlertGroup,
    Alerts,
    Document,
    Fault,
    FirstPassSummary,
    Note,
    Recovery,
    Repair,
    Repairs,
    Summary,
    Taken,
    TakenGroup,
    WatchdogNote,
)
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.routing import MessagePart as RoutedPart

K = FindingKind
HOME = Summary(site="home")


def _document(*blocks: Note | WatchdogNote | Alerts | FirstPassSummary | Repairs) -> Document:
    return Document(title="t", summary=HOME, blocks=blocks)


def _fault(name: str, kind: FindingKind = K.SHORT, *, streak: int = 1) -> Fault:
    return Fault(subject=name, name=name, kind=kind, detail="d", since="2026-09-21 13:40 UTC", streak=streak)


def test_blocks_join_by_one_blank_line_and_lines_inside_a_block_by_none() -> None:
    text = render_text(_document(WatchdogNote(lines=("a", "b"), trouble=False), Note(("c",))))
    assert text == "a\nb\n\nc"


def test_a_group_names_each_kind_once_its_faults_four_in_and_the_kind_s_fix_after_them() -> None:
    group = AlertGroup(label="Account ...1c3e", faults=(_fault("Kitchen", streak=3), _fault("Bath")))
    assert render_text(_document(Alerts((group,)))).splitlines() == [
        "Account ...1c3e",
        "  short",
        "    Kitchen: d (3 passes since 2026-09-21 13:40 UTC)",
        "    Bath: d (since 2026-09-21 13:40 UTC)",
        f"    Fix: {K.SHORT.fix}",
    ]


def test_recoveries_follow_the_faults_of_their_group_under_recovered() -> None:
    back = Recovery(subject="x", name="Hall", kind=K.UNREACHABLE, at=None)
    group = AlertGroup(label="Site", faults=(), recoveries=(back,))
    assert render_text(_document(Alerts((group,)))).splitlines() == [
        "Site",
        "  Recovered",
        "    Hall: unreachable, fine again",
    ]


def test_the_groups_of_one_alerts_block_follow_each_other_with_no_blank_line() -> None:
    first = AlertGroup(label="Site", faults=(_fault("svc", K.SERVICE_DOWN),))
    second = AlertGroup(label="Account ...9c0d", faults=(_fault("Hall"),))
    assert "" not in render_text(_document(Alerts((first, second)))).splitlines()


def test_the_first_pass_summary_names_each_account_then_whoever_is_missing() -> None:
    summary = FirstPassSummary(
        groups=(TakenGroup(label="Account ...1c3e", speakers=(Taken(name="Kitchen", presets=1),)),),
        missing=("Bath", "Hall"),
    )
    assert render_text(_document(summary)).splitlines() == [
        "Last-known-good taken so far:",
        "Account ...1c3e",
        "  Kitchen: 1 preset",
        "Last-known-good not yet taken (a fault or no answer held it back): Bath, Hall",
    ]


def test_a_first_pass_summary_with_nothing_taken_says_none_on_its_first_line() -> None:
    assert render_text(_document(FirstPassSummary(groups=(), missing=()))) == "Last-known-good taken so far: none"


def _repair(*, fix: str | None) -> Repair:
    return Repair(
        subject="F0F000000001",
        speaker="Kitchen",
        result="held",
        held=True,
        dry_run=False,
        clock_before="before",
        tried="ntp rc 0",
        fix=fix,
        source="ntp",
        clock_after="after",
        next_attempt="on the next pass",
    )


def test_a_repair_report_lists_every_value_and_its_fix_only_when_it_has_one() -> None:
    with_fix = render_text(_document(Repairs((_repair(fix="ssh-keygen -R x"),)))).splitlines()
    assert with_fix == [
        "Clock repairs:",
        "  Kitchen: held",
        "    Clock before: before",
        "    Tried: ntp rc 0",
        "    Fix: ssh-keygen -R x",
        "    Source used: ntp",
        "    Clock after: after",
        "    Next attempt: on the next pass",
    ]
    without = render_text(_document(Repairs((_repair(fix=None),)))).splitlines()
    assert without == [line for line in with_fix if "Fix:" not in line]


def test_a_combined_document_holds_both_blocks_in_order_and_both_summaries_added_up() -> None:
    first = Document(
        title="a",
        summary=Summary(site="home", alerts=2, watching=5),
        blocks=(Note(("x",)),),
        parts=frozenset({MessagePart.ALERTS}),
    )
    second = Document(
        title="b",
        summary=Summary(site="home", repairs=1, notes=("started",)),
        blocks=(Note(("y",)),),
        parts=frozenset({MessagePart.REPAIRS}),
    )
    both = first.followed_by(second, title="a; b")
    assert both.title == "a; b"
    assert both.blocks == (Note(("x",)), Note(("y",)))
    assert both.summary == Summary(site="home", alerts=2, watching=5, repairs=1, notes=("started",))
    assert both.parts == {MessagePart.ALERTS, MessagePart.REPAIRS}


def test_a_message_built_from_text_alone_carries_no_document() -> None:
    assert Message(subject="s", body="b", urgent=False).document is None


def test_the_routing_still_names_the_same_message_parts() -> None:
    assert RoutedPart is MessagePart
