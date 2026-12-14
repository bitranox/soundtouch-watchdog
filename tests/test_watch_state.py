"""The watchdog's memory between passes: alert keys, their streaks, and each speaker's last-known-good."""

from __future__ import annotations

from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.readings import DeviceRef, Preset
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState

FINDING = Finding(FindingKind.SHORT, "F0F000000001", "Speaker 1", "button(s) 3 missing on the speaker")


def test_a_finding_is_keyed_by_its_kind_and_subject_only() -> None:
    reworded = Finding(FindingKind.SHORT, "F0F000000001", "Kitchen", "button(s) 3, 4 missing on the speaker")
    assert AlertKey.of(FINDING) == AlertKey.of(reworded) == AlertKey(FindingKind.SHORT, "F0F000000001")


def test_keys_sort_by_kind_then_subject() -> None:
    keys = [
        AlertKey(FindingKind.UNREACHABLE, "b"),
        AlertKey(FindingKind.SHORT, "b"),
        AlertKey(FindingKind.SHORT, "a"),
    ]
    assert sorted(keys) == [keys[2], keys[1], keys[0]]


def test_a_first_sighting_starts_a_streak_of_one_that_was_never_alerted() -> None:
    # A clock that starts at 0 (a test's fake clock) must not read as "alerted at 0": never alerted
    # is None, never inferred from a zero.
    state = KeyState.first(FINDING, now=0)
    assert (state.streak, state.first_seen_at, state.last_seen_at) == (1, 0, 0)
    assert state.last_alert_at is None
    assert not state.alerted
    assert (state.subject_name, state.detail) == (FINDING.subject_name, FINDING.detail)


def test_a_fresh_state_knows_nothing() -> None:
    state = WatchState.empty()
    assert state.keys == {}
    assert state.baselines == {}
    assert state.last_pass_at is None


def test_a_baseline_keeps_the_speaker_s_last_known_ip_for_a_fallback_read() -> None:
    preset = Preset(1, "Station", "LOCAL_INTERNET_RADIO", "http://192.0.2.10:8000/x", "http://radio.example/a")
    baseline = Baseline(
        DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1"), account="1234567", presets=(preset,), taken_at=5
    )
    assert baseline.device.ip == "192.0.2.11"
    assert baseline.presets[0].stream == "http://radio.example/a"


def test_a_fresh_state_has_seen_no_speaker_s_presets() -> None:
    assert WatchState.empty().last_seen == {}
