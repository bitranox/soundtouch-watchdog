"""Account repair latched off for the site is said in every digest and in the start message.

While a repair that did not hold, spread or was interrupted keeps account repair off for the site,
each digest the watchdog sends carries one line saying so, since when and why, naming the account
by its ending and speakers by name, and the command that turns it back on. The start message says
the same, so a restart does not hide it. The line alone sends nothing: a quiet pass stays quiet.
"""

from __future__ import annotations

from datetime import UTC

import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import NOW, PEER, TARGET
from soundtouch_watchdog.adapters.notifiers.html_mail import MailFooter, render_html
from soundtouch_watchdog.domain.account_repair import LatchReason, RepairLatch, latch_words
from soundtouch_watchdog.domain.account_report import latch_line
from soundtouch_watchdog.domain.digest import DigestContext, compose_digest
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, Folded, UnreachableScope, fold
from soundtouch_watchdog.domain.self_report import Start, compose_start

DETAIL = f"account ...0001, preset repair spread: {PEER.name} lost a button it held before the write"
LATCH = RepairLatch(since=NOW - 60, reason=LatchReason.SPREAD, detail=DETAIL)
LINE = (
    f"Automatic preset and POWER-press repair is latched off since 2026-09-27 14:24 UTC: {DETAIL}. "
    "The clock repair is not latched and keeps running. Reset it with `soundtouch-watchdog repair-reset`."
)
#: A site that lists every repair kind.
EVERY = latch_words({FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET})
POLICY = AlertPolicy(
    thresholds=dict.fromkeys(FindingKind, 1),
    cooldown_s=3600,
    confirm_hold_s=0,
    unreachable_scope=UnreachableScope.SPEAKER,
)
SEEN = Observed(
    speakers={TARGET.device_id: frozenset(FindingKind)},
    device_list=True,
    registry=True,
    registry_read=True,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=True,
)
SHORT = Finding(FindingKind.ACCOUNT_SHORT, TARGET.device_id, TARGET.name, "button(s) 3")


def _context(latch: str) -> DigestContext:
    return DigestContext(
        site="home", accounts={TARGET.device_id: "1000001"}, account_ending_chars=4, tz=UTC, repair_latch=latch
    )


def _alerting() -> Folded:
    return fold({}, (SHORT,), SEEN, now=NOW, policy=POLICY)


def _recovering() -> Folded:
    # The key the alerting pass told of, now told as recovered.
    alerted = _alerting()
    return Folded(keys=alerted.keys, alerts=(), recoveries=alerted.alerts, pending=(), recheck_at=None)


def test_the_latch_line_says_since_when_why_and_how_to_reset_it_naming_no_device_id() -> None:
    assert latch_line(LATCH, tz=UTC, words=EVERY) == LINE
    assert TARGET.device_id not in LINE
    assert PEER.device_id not in LINE


def test_the_latch_line_says_what_it_stops_and_that_the_clock_repair_keeps_running() -> None:
    # The latch stops the preset writers and the POWER press; the clock repair never reads it.
    line = latch_line(LATCH, tz=UTC, words=EVERY)
    assert line.startswith("Automatic preset and POWER-press repair is latched off since ")
    assert f"{DETAIL}. The clock repair is not latched and keeps running. Reset it with " in line
    message = compose_digest(_alerting(), _context(line))
    assert message is not None
    assert message.document is not None
    page = render_html(message.document, footer=MailFooter(host="pi", version="9.9.9", notifier="email"))
    assert "The clock repair is not latched and keeps running." in page


#: kinds: how the latch line opens, and whether it says the clock repair keeps running
WORDED: dict[tuple[FindingKind, ...], tuple[str, bool]] = {
    (FindingKind.ACCOUNT_SHORT,): ("Automatic preset repair is latched off since ", False),
    (FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET): ("Automatic preset repair is latched off since ", True),
    (FindingKind.WEDGED,): ("Automatic POWER-press repair is latched off since ", False),
    (FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED): (
        "Automatic preset and POWER-press repair is latched off since ",
        False,
    ),
    (FindingKind.ACCOUNT_SHORT, FindingKind.WEDGED, FindingKind.CLOCK_RESET): (
        "Automatic preset and POWER-press repair is latched off since ",
        True,
    ),
}


@pytest.mark.parametrize("kinds", list(WORDED), ids=["+".join(k.value for k in kinds) for kinds in WORDED])
def test_the_latch_line_names_only_the_configured_repairs(kinds: tuple[FindingKind, ...]) -> None:
    # A site without wedged keeps 0.2.0's words; only a site with clock-reset is told it keeps running.
    opens, clock = WORDED[kinds]
    line = latch_line(LATCH, tz=UTC, words=latch_words(kinds))
    assert line.startswith(opens)
    assert ("The clock repair is not latched and keeps running." in line) is clock
    assert line.endswith(
        f"{DETAIL}. {'The clock repair is not latched and keeps running. ' if clock else ''}"
        "Reset it with `soundtouch-watchdog repair-reset`."
    )


def test_an_alert_digest_carries_the_latch_in_text_and_html() -> None:
    folded = _alerting()
    assert folded.alerts
    message = compose_digest(folded, _context(LINE))
    assert message is not None
    assert LINE in message.body
    assert message.document is not None
    page = render_html(message.document, footer=MailFooter(host="pi", version="9.9.9", notifier="email"))
    assert "Automatic preset and POWER-press repair is latched off since 2026-09-27 14:24 UTC" in page


def test_a_recovery_only_digest_carries_the_latch_too() -> None:
    folded = _recovering()
    assert folded.recoveries
    assert not folded.alerts
    message = compose_digest(folded, _context(LINE))
    assert message is not None
    assert LINE in message.body


def test_no_latch_no_line() -> None:
    message = compose_digest(_alerting(), _context(""))
    assert message is not None
    assert "latched off" not in message.body


def test_the_latch_alone_sends_nothing() -> None:
    quiet = Folded(keys={}, alerts=(), recoveries=(), pending=(), recheck_at=None)
    assert compose_digest(quiet, _context(LINE)) is None


def test_the_start_message_carries_the_latch() -> None:
    start = Start(started_at=NOW, last_pass_at=NOW - 600, state_read=True, corrupt=None, repair_latch=LINE)
    message = compose_start(start, site="home", tz=UTC)
    assert LINE in message.body.splitlines()
    unlatched = compose_start(
        Start(started_at=NOW, last_pass_at=NOW - 600, state_read=True, corrupt=None), site="home", tz=UTC
    )
    assert "latched off" not in unlatched.body
