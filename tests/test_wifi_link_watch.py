"""Reading each Wi-Fi speaker's last hour: advisory, warned about once an hour, never in the way of a pass."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from wifi_samples import StoredSamples, at, lost, reading

from soundtouch_watchdog.application.wifi_link import LinkWatch
from soundtouch_watchdog.domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from soundtouch_watchdog.domain.wifi_link import NO_LINKS, LinkPolicy

NOON = at("12:00")
RULE = LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=60)
ONE, TWO = "F0F000000001", "F0F000000002"
DB = Path("/opt/example/watchdog.sqlite")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [each.getMessage() for each in caplog.records if each.levelno == logging.WARNING]


def test_each_speaker_of_the_set_gets_its_own_hour() -> None:
    minutes = range(NOON - 3540, NOON + 60, 60)
    samples = StoredSamples({ONE: [lost(ts) for ts in minutes], TWO: [reading(ts) for ts in minutes]})
    view = LinkWatch(samples).read({}, policy=RULE, now=NOON)
    assert view.windows is not None
    assert {device: window.lost for device, window in view.windows.items()} == {ONE: 60, TWO: 0}
    assert not samples.is_open


def test_the_hour_is_whole_while_the_running_minute_is_not_stored_yet() -> None:
    samples = StoredSamples({ONE: [reading(ts) for ts in range(NOON - 3600, NOON, 60)]})
    view = LinkWatch(samples).read({}, policy=RULE, now=NOON + 59)
    assert view.windows is not None
    assert (view.windows[ONE].informative, view.windows[ONE].missing) == (60, 0)


def test_a_speaker_that_left_the_set_is_not_read() -> None:
    samples = StoredSamples({ONE: [reading(NOON)], TWO: [reading(NOON)]}, in_set=(TWO,))
    view = LinkWatch(samples).read({}, policy=RULE, now=NOON)
    assert set(view.windows or {}) == {TWO}


@pytest.mark.parametrize("named", ["Kitchen", ONE])
def test_an_excluded_speaker_is_not_read(named: str) -> None:
    samples = StoredSamples({ONE: [reading(NOON)], TWO: [reading(NOON)]})
    rule = LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=60, exclude=frozenset({named}))
    view = LinkWatch(samples).read({ONE: "Kitchen"}, policy=rule, now=NOON)
    assert set(view.windows or {}) == {TWO}
    assert len(samples.read) == 1


def test_a_database_nobody_wrote_yet_is_no_fault(caplog: pytest.LogCaptureFixture) -> None:
    assert LinkWatch(StoredSamples(refuses=DatabaseMissingError(DB))).read({}, policy=RULE, now=NOON) is NO_LINKS
    assert caplog.records == []


@pytest.mark.parametrize(
    "fault",
    [
        WifiStoreError("database is locked", fault=StoreFault.BUSY),
        DatabaseNewerError(DB, stored=9, known=2),
        DatabaseOlderError(DB, stored=1, known=2),
        SqliteTooOldError((3, 1, 0), floor=(3, 37, 0)),
    ],
    ids=lambda fault: type(fault).__name__,
)
def test_samples_that_cannot_be_read_are_one_warning_an_hour(
    fault: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    watch = LinkWatch(StoredSamples(refuses=fault))
    for now in (NOON, NOON + 3599):
        assert watch.read({}, policy=RULE, now=now) is NO_LINKS
    assert len(_warnings(caplog)) == 1
    assert "judges no Wi-Fi link" in _warnings(caplog)[0]
    watch.read({}, policy=RULE, now=NOON + 3600)
    assert len(_warnings(caplog)) == 2


def test_a_notifier_that_hears_of_no_link_is_named_once_per_change(caplog: pytest.LogCaptureFixture) -> None:
    watch = LinkWatch(StoredSamples())
    for deaf in ((), ("email",), ("email",), (), ("email", "ntfy")):
        watch.tell_deaf(deaf)
    said = _warnings(caplog)
    assert [("email" in line, "ntfy" in line) for line in said] == [(True, False), (True, True)]
