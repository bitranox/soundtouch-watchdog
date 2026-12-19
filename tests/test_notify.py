"""A notifier's health: consecutive failed deliveries per notifier, and the finding a failing one makes.

Plan decision 9: a notifier that keeps failing is itself a finding, `notifier-failing` on subject
`notifier:<name>`, threshold 3, sent through the notifiers that work. Its threshold counts failed
DELIVERIES, not passes: a pass with nothing due sends nothing and so learns nothing about a
notifier, and one failure must not ripen into an alert over quiet passes.
"""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.findings import FindingKind, notifier_subject
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak, SendOutcome, notifier_findings
from soundtouch_watchdog.domain.observe import Observed
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope, fold, mark_delivered
from soundtouch_watchdog.domain.watch import AlertKey

K = FindingKind
OK = SendOutcome.sent()
REFUSED = SendOutcome.failed("the ntfy server answered HTTP 503")
NOTHING_SEEN = Observed(
    speakers={},
    device_list=False,
    registry=False,
    registry_read=False,
    stations=frozenset(),
    pinned=None,
    all_speakers_read=False,
)


def _policy(*, notifier_failing: int = 3, hold_s: int = 0) -> AlertPolicy:
    return AlertPolicy(
        thresholds={**dict.fromkeys(FindingKind, 2), K.NOTIFIER_FAILING: notifier_failing},
        cooldown_s=3600,
        confirm_hold_s=hold_s,
        unreachable_scope=UnreachableScope.SPEAKER,
    )


BOTH = ("email", "ntfy")


def _after(*deliveries: dict[str, SendOutcome]) -> NotifierHealth:
    health = NotifierHealth.empty()
    for outcomes in deliveries:
        health = health.after(outcomes, configured=BOTH)
    return health


# --- one send's outcome --------------------------------------------------------------------------


def test_a_send_that_went_through_is_ok_and_carries_no_reason() -> None:
    assert OK.ok
    assert OK.reason is None


def test_a_failed_send_is_not_ok_and_says_why_in_one_bounded_line() -> None:
    outcome = SendOutcome.failed("refused\r\nX-Injected: yes \x1b[31m" + "x" * 500)
    assert not outcome.ok
    assert outcome.reason is not None
    assert "\n" not in outcome.reason
    assert "\x1b" not in outcome.reason
    assert len(outcome.reason) <= 200
    assert outcome.reason.startswith("refused")


def test_a_failure_without_words_still_says_it_failed() -> None:
    # An empty reason must not read as "no reason", which is what a sent outcome carries.
    outcome = SendOutcome.failed(" \n ")
    assert not outcome.ok
    assert outcome.reason == "failed"


# --- the health ------------------------------------------------------------------------------------


def test_the_health_counts_consecutive_failures_per_notifier() -> None:
    health = _after({"email": OK, "ntfy": REFUSED}, {"email": REFUSED, "ntfy": REFUSED})
    assert health.streaks == {
        "email": NotifierStreak(failures=1, last_reason="the ntfy server answered HTTP 503"),
        "ntfy": NotifierStreak(failures=2, last_reason="the ntfy server answered HTTP 503"),
    }


def test_a_success_clears_the_notifiers_streak_and_only_its_own() -> None:
    health = _after(
        {"email": REFUSED, "ntfy": REFUSED}, {"email": REFUSED, "ntfy": REFUSED}, {"email": OK, "ntfy": REFUSED}
    )
    assert set(health.streaks) == {"ntfy"}
    assert health.streaks["ntfy"].failures == 3


def test_the_health_keeps_the_latest_reason() -> None:
    health = _after({"ntfy": REFUSED}, {"ntfy": SendOutcome.failed("timed out")})
    assert health.streaks["ntfy"] == NotifierStreak(failures=2, last_reason="timed out")


def test_a_configured_notifier_a_delivery_did_not_go_through_keeps_its_streak() -> None:
    # A delivery through some of the notifiers (a test alert through one) learns nothing about the
    # others, so their streaks stand.
    health = _after({"email": REFUSED, "ntfy": REFUSED}, {"email": OK})
    assert health.streaks == {"ntfy": NotifierStreak(failures=1, last_reason=REFUSED.reason or "")}


def test_a_notifier_taken_out_of_the_configuration_is_forgotten() -> None:
    # Its streak must not fire forever with no delivery left to clear it.
    failing = _after({"email": OK, "ntfy": REFUSED})
    assert failing.after({"email": OK}, configured=("email",)).streaks == {}
    assert failing.after({}, configured=()).streaks == {}


def test_a_delivery_through_a_notifier_that_is_not_configured_is_refused() -> None:
    with pytest.raises(ValueError, match="pager"):
        NotifierHealth.empty().after({"pager": REFUSED}, configured=BOTH)


def test_a_streak_below_one_failure_cannot_be_built() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        NotifierStreak(failures=0, last_reason="x")


# --- the finding -----------------------------------------------------------------------------------


def test_three_consecutive_failures_make_one_notifier_failing_finding() -> None:
    health = _after({"ntfy": REFUSED}, {"ntfy": REFUSED}, {"ntfy": REFUSED})
    (finding,) = notifier_findings(health, policy=_policy())
    assert finding.kind is K.NOTIFIER_FAILING
    assert finding.subject == notifier_subject("ntfy") == "notifier:ntfy"
    assert "ntfy" in finding.subject_name
    assert "3 deliveries in a row failed" in finding.detail
    assert "HTTP 503" in finding.detail
    assert not finding.accept_may_fix


def test_two_consecutive_failures_make_none() -> None:
    assert notifier_findings(_after({"ntfy": REFUSED}, {"ntfy": REFUSED}), policy=_policy()) == ()


def test_the_failure_threshold_is_the_policys() -> None:
    four = _after(*[{"ntfy": REFUSED}] * 4)
    assert notifier_findings(four, policy=_policy(notifier_failing=5)) == ()
    assert (
        len(notifier_findings(four.after({"ntfy": REFUSED}, configured=BOTH), policy=_policy(notifier_failing=5))) == 1
    )


def test_each_failing_notifier_is_its_own_finding_in_name_order() -> None:
    health = _after(*[{"ntfy": REFUSED, "email": REFUSED}] * 3)
    assert [f.subject for f in notifier_findings(health, policy=_policy())] == ["notifier:email", "notifier:ntfy"]


# --- folded like any other key ---------------------------------------------------------------------


def test_the_fold_alerts_on_the_first_pass_that_finds_a_failing_notifier() -> None:
    # The threshold was met in failed deliveries already; counting it again in passes would hold a
    # notifier that is known to fail for two more passes.
    findings = notifier_findings(_after(*[{"ntfy": REFUSED}] * 3), policy=_policy())
    folded = fold({}, findings, NOTHING_SEEN, now=100, policy=_policy())
    assert folded.alerts == (AlertKey(K.NOTIFIER_FAILING, "notifier:ntfy"),)


def test_a_failing_notifier_is_held_for_confirmation_like_any_other_alert() -> None:
    findings = notifier_findings(_after(*[{"ntfy": REFUSED}] * 3), policy=_policy(hold_s=300))
    folded = fold({}, findings, NOTHING_SEEN, now=100, policy=_policy(hold_s=300))
    assert folded.alerts == ()
    assert folded.pending == (AlertKey(K.NOTIFIER_FAILING, "notifier:ntfy"),)


def test_a_notifier_that_works_again_owes_its_recovery_on_any_pass() -> None:
    # The health is known on every pass, so the finding's absence always clears the key, even on a
    # pass that read nothing of the site.
    failing = _after(*[{"ntfy": REFUSED}] * 3)
    first = fold({}, notifier_findings(failing, policy=_policy()), NOTHING_SEEN, now=100, policy=_policy())
    keys = mark_delivered(first, alerts=first.alerts, recoveries=(), now=100)
    working = failing.after({"ntfy": OK}, configured=BOTH)
    second = fold(keys, notifier_findings(working, policy=_policy()), NOTHING_SEEN, now=700, policy=_policy())
    assert second.recoveries == (AlertKey(K.NOTIFIER_FAILING, "notifier:ntfy"),)


def test_a_notifier_failing_key_is_about_the_site_not_a_speaker() -> None:
    assert not K.NOTIFIER_FAILING.names_a_speaker
    assert K.NOTIFIER_FAILING.alerts
    assert not K.NOTIFIER_FAILING.repairable
