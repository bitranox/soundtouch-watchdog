"""How long a stop of ``serve`` can wait: one function, pinned against the worked figures its docstring states.

``install-service`` sizes the unit's ``TimeoutStopSec`` from it, so a figure that drifts from the
module docstring (or the docstring from the code) would leave systemd killing a pass mid-delivery.
"""

from __future__ import annotations

import pytest

from soundtouch_watchdog.adapters.config.watchdog import (
    HeartbeatSettings,
    Intervals,
    NtfySettings,
    Timeouts,
    WatchdogSettings,
    serve_stop_latency_s,
)
from soundtouch_watchdog.application import serve
from soundtouch_watchdog.application.pass_guard import DeadlineBudget, SiteWaves
from soundtouch_watchdog.application.serve import stop_latency_s

DEFAULT_BUDGET = DeadlineBudget(base_s=300, speaker_wave_s=60, stream_wave_s=15)


def test_the_docstring_states_the_figures_this_function_computes() -> None:
    doc = " ".join((serve.__doc__ or "").split())
    assert "300 s + 70 s + 10 s + 1 s = 381 s for a pass that pings" in doc
    assert "300 s + 70 s + 3 s for a failing one" in doc
    assert "each extra speaker wave adding 60 s and each extra stream wave 15 s" in doc
    assert ":func:`stop_latency_s`" in doc


def test_a_pass_that_pings_is_the_longest_stop_at_the_defaults() -> None:
    assert stop_latency_s(DEFAULT_BUDGET, site=SiteWaves(), delivery_s=70, heartbeat_s=10) == 381


def test_without_a_heartbeat_the_failing_pass_is_the_longest_stop() -> None:
    # 300 + 70 + 3 slices: the failing pass waits three times, the pinging one once with no ping.
    assert stop_latency_s(DEFAULT_BUDGET, site=SiteWaves(), delivery_s=70, heartbeat_s=0) == 373


@pytest.mark.parametrize(
    ("site", "expected"),
    [
        (SiteWaves(speakers=2), 381 + 60),
        (SiteWaves(speakers=3), 381 + 120),
        (SiteWaves(streams=2), 381 + 15),
        (SiteWaves(speakers=2, streams=3), 381 + 60 + 30),
    ],
    ids=["two-speaker-waves", "three-speaker-waves", "two-stream-waves", "both"],
)
def test_every_extra_wave_adds_its_budget(site: SiteWaves, expected: float) -> None:
    assert stop_latency_s(DEFAULT_BUDGET, site=site, delivery_s=70, heartbeat_s=10) == expected


def test_the_settings_give_the_docstring_figure_at_the_defaults() -> None:
    assert serve_stop_latency_s(WatchdogSettings(), site=SiteWaves()) == 381


def test_the_settings_count_the_heartbeat_whether_or_not_a_url_is_set() -> None:
    # A unit sized for settings without a heartbeat must still be long enough once one is added.
    unset = WatchdogSettings(heartbeat=HeartbeatSettings(timeout_s=20))
    assert serve_stop_latency_s(unset, site=SiteWaves()) == 300 + 70 + 20 + 1


def test_the_settings_follow_every_budget_they_name() -> None:
    settings = WatchdogSettings(
        intervals=Intervals(site_pass_s=1200, pass_deadline_s=400),
        timeouts=Timeouts(email_budget_s=90, speaker_budget_s=40),
        ntfy=NtfySettings(timeout_s=20),
    )
    # One speaker wave is a speaker read plus its address's service calls (40 + 30).
    assert serve_stop_latency_s(settings, site=SiteWaves(speakers=2)) == 400 + 70 + 90 + 20 + 10 + 1
