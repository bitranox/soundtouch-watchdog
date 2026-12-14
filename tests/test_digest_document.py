"""The digest as structure: what the HTML part is drawn from, and that the text is drawn from it too."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC

from soundtouch_watchdog.domain.digest import DigestContext, compose_digest
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.mail_document import Alerts, FirstPassSummary, Note, Summary, Taken, TakenGroup
from soundtouch_watchdog.domain.mail_text import render_text
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.policy import Folded
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState

K = FindingKind
T0 = 1_789_998_000  # 2026-09-21 13:40 UTC
ACCOUNT = "3a1f9c0e8b2d4f6a8c0e2b4d6f8a1c3e"
KITCHEN, BATH = "F0F000000001", "F0F000000002"
CONTEXT = DigestContext(site="home", accounts={KITCHEN: ACCOUNT, BATH: ACCOUNT}, account_ending_chars=4, tz=UTC)


def _folded(*alerting: Finding, recovered: tuple[Finding, ...] = ()) -> Folded:
    keys = {AlertKey.of(f): replace(KeyState.first(f, now=T0), streak=2) for f in alerting}
    for finding in recovered:
        keys[AlertKey.of(finding)] = replace(KeyState.first(finding, now=T0), streak=0, alerted=True, cleared_at=T0)
    return Folded(
        keys=keys,
        alerts=tuple(sorted(AlertKey.of(f) for f in alerting)),
        recoveries=tuple(sorted(AlertKey.of(f) for f in recovered)),
        pending=(),
        recheck_at=None,
    )


def test_each_due_alert_is_a_fault_record_under_its_group_with_the_cleaned_values() -> None:
    folded = _folded(
        Finding(K.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", "down"),
        Finding(K.SHORT, KITCHEN, "Kitchen\nFAKE", "button(s) 3 missing"),
        recovered=(Finding(K.UNREACHABLE, BATH, "Bath", "did not answer"),),
    )
    message = compose_digest(folded, CONTEXT)
    assert message is not None
    assert message.document is not None
    [alerts] = message.document.blocks
    assert isinstance(alerts, Alerts)
    site, account = alerts.groups
    assert site.label == "Site"
    assert [(f.subject, f.kind) for f in site.faults] == [(SERVICE_SUBJECT, K.SERVICE_DOWN)]
    assert account.label == "Account ...1c3e"
    [fault] = account.faults
    assert (fault.subject, fault.name, fault.streak, fault.since) == (KITCHEN, "KitchenFAKE", 2, "2026-09-21 13:40 UTC")
    assert fault.fix == K.SHORT.fix
    [back] = account.recoveries
    assert (back.subject, back.name, back.kind, back.at) == (BATH, "Bath", K.UNREACHABLE, "2026-09-21 13:40 UTC")


def test_the_summary_and_the_parts_count_what_the_digest_holds() -> None:
    folded = _folded(Finding(K.SHORT, KITCHEN, "Kitchen", "x"), recovered=(Finding(K.UNREACHABLE, BATH, "Bath", "y"),))
    message = compose_digest(folded, CONTEXT, first_pass={})
    assert message is not None
    assert message.document is not None
    assert message.document.title == message.subject
    assert message.document.summary == Summary(site="home", alerts=1, recoveries=1, watching=2)
    assert message.document.parts == {MessagePart.ALERTS, MessagePart.RECOVERIES, MessagePart.BASELINE_SUMMARY}


def test_the_accept_hint_is_a_note_and_the_first_pass_summary_a_block_of_its_own() -> None:
    finding = Finding(K.SHORT, KITCHEN, "Kitchen", "x", accept_may_fix=True)
    baseline = Baseline(DeviceRef("192.0.2.1", KITCHEN, "Kitchen"), ACCOUNT, (), T0)
    message = compose_digest(_folded(finding), CONTEXT, first_pass={KITCHEN: baseline})
    assert message is not None
    assert message.document is not None
    _, hint, summary = message.document.blocks
    assert isinstance(hint, Note)
    assert hint.lines[0].startswith("If a change above was deliberate")
    assert summary == FirstPassSummary(
        groups=(TakenGroup(label="Account ...1c3e", speakers=(Taken(name="Kitchen", presets=0),)),), missing=(BATH,)
    )


def test_the_body_is_the_plain_text_of_the_document() -> None:
    message = compose_digest(_folded(Finding(K.SHORT, KITCHEN, "Kitchen", "x")), CONTEXT, first_pass={})
    assert message is not None
    assert message.document is not None
    assert message.body == render_text(message.document)
