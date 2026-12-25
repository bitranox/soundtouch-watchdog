"""One watched pass, end to end: the real adapters, the in-process site and the real state file.

Every pass here runs through ``run_pass`` with the M1 ``FakeSite``, a fixed clock per pass and the
file state store in ``tmp_path``. Nothing is delivered (the notifiers are Task 13); a test that
needs a delivery recorded does what the serve loop will do after a pass: take the lock again, load,
``record_delivery`` over the keys as loaded, settle the first-pass summary the message carried,
and save.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest
from lxml import etree
from message_levels import every_message

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    StateSettings,
    WatchdogSettings,
    pass_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeStream, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.state import CorruptNotice, FailingPasses, FirstPassSummary, StoredState
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, log_pass, run_pass
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.digest import VersionChange
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, SITE_SUBJECT, FindingKind, station_subject
from soundtouch_watchdog.domain.locations import orion_location
from soundtouch_watchdog.domain.notify import NotifierHealth, SendOutcome
from soundtouch_watchdog.domain.policy import UnreachableScope, record_delivery
from soundtouch_watchdog.domain.watch import AlertKey

if TYPE_CHECKING:
    from soundtouch_watchdog.application.ports import StateStore
    from soundtouch_watchdog.domain.digest import Message

K = FindingKind
NOW = 1_790_519_120
STEP = 600
ONE = "F0F000000003"
TWO = "F0F00000000D"
OTHER_STREAM = "http://radio.example/other"
PASS_LOGGER = "soundtouch_watchdog.application.watch_pass"
FIXTURES = Path(__file__).parent / "fixtures"


def _settings(tmp_path: Path, *, hold_s: int = 0) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        # The fixtures' clocks are one captured instant, and these passes span hours.
        clock_tolerance_s=30 * 86_400,
        alerts=AlertSettings(site="home", confirm_hold_s=hold_s),
        messages=every_message(),
        state=StateSettings(directory=str(tmp_path / "state")),
    )


def _store(settings: WatchdogSettings) -> StateStore:
    return state_store_opener(clock=FixedClock(NOW))(settings, create=True)


def _pass(
    site: FakeSite,
    settings: WatchdogSettings,
    *,
    at: int,
    kind: PassKind = PassKind.SITE,
    notifiers: tuple[str, ...] = ("email",),
) -> PassOutcome:
    opener = site_opener(transport=site.transport(), clock=FixedClock(at))
    with opener(settings) as access:
        return run_pass(access, _store(settings), kind=kind, config=pass_config(settings, notifiers=notifiers))


def _message(outcome: PassOutcome) -> Message | None:
    return outcome.routed["email"].message


def _carried(outcome: PassOutcome) -> Message:
    message = _message(outcome)
    assert message is not None
    return message


def _state(settings: WatchdogSettings) -> StoredState:
    store = _store(settings)
    with store.lock():
        return store.load()


def _deliver_everything(settings: WatchdogSettings, outcome: PassOutcome) -> None:
    """What the serve loop does after a pass: every due message delivered, recorded under the lock.

    The record goes over the state loaded now, not the one the pass saved: ``accept`` may have
    changed it in between.
    """
    store = _store(settings)
    with store.lock():
        state = store.load()
        folded = outcome.folded
        keys = record_delivery(
            state.watch.keys, folded, alerts=folded.alerts, recoveries=folded.recoveries, now=outcome.now
        )
        state = replace(state, watch=replace(state.watch, keys=keys))
        if outcome.first_pass_summary_since is not None:
            state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
        store.save(state)


def _one_preset(stream: str, name: str) -> bytes:
    location = orion_location(stream, name)
    return (
        b'<?xml version="1.0"?><presets><preset id="1" createdOn="1" updatedOn="1">'
        b'<ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" location="'
        + location.encode()
        + b'"><itemName>'
        + name.encode()
        + b"</itemName></ContentItem></preset></presets>"
    )


def _without_presets(body: bytes, ids: set[str]) -> bytes:
    root = etree.fromstring(body)
    for preset in root.findall("preset"):
        if preset.get("id") in ids:
            root.remove(preset)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def _without_rows(body: bytes, slots: set[int]) -> bytes:
    document = json.loads(body)
    document["data"]["rows"] = [row for row in document["data"]["rows"] if row["slot"] not in slots]
    return json.dumps(document).encode()


def _pass_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == PASS_LOGGER]


# --- the first pass ---------------------------------------------------------------------------


def test_a_healthy_first_pass_takes_every_last_known_good_and_says_so(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    outcome = _pass(home_site, settings, at=NOW)
    assert (outcome.folded.alerts, outcome.folded.recoveries) == ((), ())
    message = _message(outcome)
    assert message is not None
    assert not message.urgent
    assert message.subject == "[home] soundtouch-watchdog: watching 2 speakers"
    assert "Last-known-good taken so far:" in message.body
    assert outcome.first_pass_summary_since == NOW
    assert "  Speaker 2: 6 presets" in message.body
    assert "No account (firmware 20)" in message.body
    saved = _state(settings)
    assert saved == outcome.state
    assert set(saved.watch.baselines) == {ONE, TWO}
    assert {b.taken_at for b in saved.watch.baselines.values()} == {NOW}
    assert saved.watch.last_pass_at == NOW
    assert saved.service_version == "v0.137.1"


def test_a_later_healthy_pass_has_nothing_to_say_and_renews_the_last_known_good(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    outcome = _pass(home_site, settings, at=NOW + STEP)
    assert _message(outcome) is None
    assert {b.taken_at for b in _state(settings).watch.baselines.values()} == {NOW + STEP}


def test_a_pass_message_labels_accounts_with_the_configured_ending(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings = settings.model_copy(update={"alerts": settings.alerts.model_copy(update={"account_ending_chars": 7})})
    message = _message(_pass(home_site, settings, at=NOW))
    assert message is not None
    labels = [line for line in message.body.splitlines() if line.startswith("Account ...")]
    assert labels, "control: the first-pass message names an account"
    assert all(len(line.removeprefix("Account ...").split()[0]) == 7 for line in labels), labels


def test_a_changed_account_binding_shows_the_configured_ending(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings = settings.model_copy(update={"alerts": settings.alerts.model_copy(update={"account_ending_chars": 6})})
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    speaker = home_site.speakers["192.0.2.11"]
    speaker.info = speaker.info.replace(b"<margeAccountUUID>1000001<", b"<margeAccountUUID>1000002<")
    keys = _pass(home_site, settings, at=NOW + STEP).folded.keys
    assert keys[AlertKey(K.FELL_OFF, ONE)].detail == "account binding changed (was ...000001, now ...000002)"


def test_a_speaker_listed_by_its_address_gets_its_last_known_good_under_its_own_id(
    home_site: FakeSite, tmp_path: Path
) -> None:
    home_site.list_devices({"192.0.2.11": {"info": {"device_id": ONE, "name": "Speaker 1"}}, "192.0.2.12": {}})
    settings = _settings(tmp_path)
    outcome = _pass(home_site, settings, at=NOW)
    assert set(_state(settings).watch.baselines) == {ONE, TWO}
    assert _message(outcome) is not None
    # The account comes from the box's own reading under its own id, not from the address.
    assert "No account (firmware 20)\n  Speaker 7: 6 presets" in _carried(outcome).body


def test_a_first_pass_names_a_speaker_that_did_not_answer_as_watched_and_not_taken(
    home_site: FakeSite, tmp_path: Path
) -> None:
    home_site.speakers["192.0.2.12"].reachable = False
    outcome = _pass(home_site, _settings(tmp_path), at=NOW)
    message = _message(outcome)
    assert message is not None
    assert message.subject == "[home] soundtouch-watchdog: watching 2 speakers"
    assert set(outcome.state.watch.baselines) == {ONE}
    assert "Account ...0001\n  " in message.body
    assert message.body.splitlines()[-1].endswith("not yet taken (a fault or no answer held it back): Speaker 2")


def test_a_first_pass_summary_nobody_received_is_due_again_until_it_is_delivered(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    first = _pass(home_site, settings, at=NOW)
    assert _state(settings).first_pass_summary == FirstPassSummary(due_since=NOW)

    # Not delivered (a notifier failed, or serve stopped before the record): it is owed still.
    again = _pass(home_site, settings, at=NOW + STEP)
    assert _message(first) is not None
    assert _message(again) is not None
    assert _message(again) == _message(first)
    assert again.first_pass_summary_since == NOW

    _deliver_everything(settings, again)
    assert _state(settings).first_pass_summary == FirstPassSummary(due_since=NOW, delivered=True)
    after = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert (_message(after), after.first_pass_summary_since) == (None, None)


def test_a_service_down_first_pass_defers_the_summary_to_the_first_pass_it_answers_on(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    home_site.service_up = False
    down = _pass(home_site, settings, at=NOW)
    assert (_message(down), down.first_pass_summary_since) == (None, None)
    assert _state(settings).first_pass_summary == FirstPassSummary()

    home_site.service_up = True
    up = _pass(home_site, settings, at=NOW + STEP)
    assert _message(up) is not None
    assert _carried(up).subject == "[home] soundtouch-watchdog: watching 2 speakers"
    assert "  Speaker 2: 6 presets" in _carried(up).body
    assert "not yet taken" not in _carried(up).body
    assert up.first_pass_summary_since == NOW + STEP


def test_a_first_pass_with_an_empty_device_list_defers_the_summary_to_a_pass_with_a_speaker(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    home_site.list_devices({})
    empty = _pass(home_site, settings, at=NOW)
    assert (_message(empty), empty.first_pass_summary_since) == (None, None)
    assert _state(settings).first_pass_summary == FirstPassSummary()
    assert _state(settings).watch.baselines == {}

    home_site.devices_body = None
    listed = _pass(home_site, settings, at=NOW + STEP)
    assert _message(listed) is not None
    assert _carried(listed).subject == "[home] soundtouch-watchdog: watching 2 speakers"
    assert "Last-known-good taken so far:" in _carried(listed).body
    assert listed.first_pass_summary_since == NOW + STEP
    assert set(_state(settings).watch.baselines) == {ONE, TWO}


# --- decision 1: a speaker the watchdog knows stays expected -----------------------------------


def test_a_speaker_the_list_dropped_is_still_read_and_falls_off_at_its_threshold(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.list_only("192.0.2.12")
    home_site.requests.clear()
    key = AlertKey(K.FELL_OFF, ONE)

    second = _pass(home_site, settings, at=NOW + STEP)
    assert any(request.endswith("192.0.2.11:8090/info") for request in home_site.requests)
    assert second.site.read_at_last_known_address == (ONE,)
    assert second.folded.keys[key].streak == 1
    assert second.folded.alerts == ()

    third = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert third.folded.alerts == (key,)
    assert third.folded.keys[key].detail == "no longer in the service's device list"
    assert _message(third) is not None
    assert "no longer in the service's device list" in _carried(third).body
    assert "Account ...0001" in _carried(third).body
    # A speaker with a fault standing is not taken as last-known-good again.
    assert _state(settings).watch.baselines[ONE].taken_at == NOW


def test_a_dropped_speaker_whose_address_another_box_answers_at_did_not_answer(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    before = _state(settings).watch
    home_site.list_only("192.0.2.12")
    home_site.another_box_at(
        "192.0.2.11",
        device_id="F0F000000099",
        name="Speaker 9",
        account="1000099",
        presets=_one_preset(OTHER_STREAM, "Other"),
    )

    outcome = _pass(home_site, settings, at=NOW + STEP)
    one = next(r for r in outcome.site.speakers if r.device.device_id == ONE)
    assert (one.reachable, one.presets) == (False, ())
    assert {f.kind for f in outcome.findings if f.subject == ONE} == {K.UNREACHABLE, K.FELL_OFF}
    assert all(f.subject in {ONE, TWO} for f in outcome.findings)
    after = _state(settings).watch
    assert set(after.baselines) == {ONE, TWO}
    assert after.baselines[ONE] == before.baselines[ONE]
    assert after.last_seen[ONE] == before.last_seen[ONE]
    assert not any(p.stream == OTHER_STREAM for presets in after.last_seen.values() for p in presets)
    assert "192.0.2.11" not in after.baselines


# --- streaks, recoveries and the stored-copy findings ------------------------------------------


def test_an_unreachable_streak_alerts_once_at_its_threshold_and_recovers(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.speakers["192.0.2.12"].reachable = False
    key = AlertKey(K.UNREACHABLE, TWO)
    alerted_at: list[int] = []
    for n in range(1, 22):
        outcome = _pass(home_site, settings, at=NOW + n * STEP)
        if key in outcome.folded.alerts:
            alerted_at.append(outcome.folded.keys[key].streak)
            assert _message(outcome) is not None
            # Grouped by the account its last-known-good recorded: the speaker itself said nothing.
            assert "No account (firmware 20)\n  unreachable" in _carried(outcome).body
        _deliver_everything(settings, outcome)
    assert alerted_at == [18]

    home_site.speakers["192.0.2.12"].reachable = True
    back = _pass(home_site, settings, at=NOW + 22 * STEP)
    assert back.folded.recoveries == (key,)
    assert _message(back) is not None
    assert "unreachable, fine again" in _carried(back).body
    _deliver_everything(settings, back)
    assert _message(_pass(home_site, settings, at=NOW + 23 * STEP)) is None


def test_with_site_scope_every_unreachable_speaker_makes_one_alert_and_one_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    alerts_table = settings.alerts.model_copy(update={"unreachable_scope": UnreachableScope.SITE})
    settings = settings.model_copy(update={"alerts": alerts_table})
    _pass(home_site, settings, at=NOW)
    for speaker in home_site.speakers.values():
        speaker.reachable = False
    key = AlertKey(K.UNREACHABLE, SITE_SUBJECT)
    alerted: list[tuple[AlertKey, ...]] = []
    for n in range(1, 22):
        outcome = _pass(home_site, settings, at=NOW + n * STEP)
        if outcome.folded.alerts:
            alerted.append(outcome.folded.alerts)
            assert outcome.folded.keys[key].streak == 18
            assert "Site\n  unreachable\n    Speakers: Speaker 1, Speaker 2 (" in _carried(outcome).body
        _deliver_everything(settings, outcome)
    assert alerted == [(key,)]

    for speaker in home_site.speakers.values():
        speaker.reachable = True
    back = _pass(home_site, settings, at=NOW + 22 * STEP)
    assert back.folded.recoveries == (key,)
    assert "Speakers: unreachable, fine again" in _carried(back).body


def test_a_foreign_registry_alerts_as_a_site_fault_and_an_unread_registry_holds_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The watch pass reads the site the way check does, so main's registry check reaches the alert
    # policy: a site fault at its threshold, held through a pass that could not read the registry,
    # and recovered once the registry names the service again.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    healthy_registry = home_site.registry
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    key = AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT)
    first = _pass(home_site, settings, at=NOW + STEP)
    assert key in first.folded.keys
    assert key not in first.folded.alerts
    _deliver_everything(settings, first)
    second = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert second.folded.alerts == (key,)
    assert _message(second) is not None
    assert "Site\n  registry-foreign" in _carried(second).body
    assert "reboot every speaker" in _carried(second).body
    _deliver_everything(settings, second)

    home_site.registry = None
    unread = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert key in unread.folded.keys
    assert unread.folded.recoveries == ()
    _deliver_everything(settings, unread)

    home_site.registry = healthy_registry
    back = _pass(home_site, settings, at=NOW + 4 * STEP)
    assert back.folded.recoveries == (key,)


def test_no_speaker_answering_holds_registry_foreign_instead_of_alerting(home_site: FakeSite, tmp_path: Path) -> None:
    # A sleeping site's speakers stop answering for several passes
    # in a row; service_url may legitimately differ from what they use, so with nobody heard the
    # registry cannot be judged at all and the key must never even start a streak.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    home_site.speakers["192.0.2.11"].reachable = False
    home_site.speakers["192.0.2.12"].reachable = False
    key = AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT)
    for n in range(1, 4):
        outcome = _pass(home_site, settings, at=NOW + n * STEP)
        assert key not in outcome.folded.alerts
        _deliver_everything(settings, outcome)
    assert key not in _state(settings).watch.keys


def test_a_registry_foreign_streak_is_held_not_grown_or_recovered_when_no_speaker_answers(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A streak already standing from a genuinely foreign registry (both speakers heard, matching
    # test_a_foreign_registry_alerts_as_a_site_fault_and_an_unread_registry_holds_it) must not
    # grow, alert again or falsely recover once every speaker stops answering: the pass that
    # cannot hear anyone cannot speak for the key either way (decision 3).
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    home_site.registry = (FIXTURES / "service" / "registry_foreign.json").read_bytes()
    key = AlertKey(K.REGISTRY_FOREIGN, SERVICE_SUBJECT)
    first = _pass(home_site, settings, at=NOW + STEP)
    _deliver_everything(settings, first)
    second = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert second.folded.alerts == (key,)
    streak_at_alert = second.folded.keys[key].streak
    _deliver_everything(settings, second)

    home_site.speakers["192.0.2.11"].reachable = False
    home_site.speakers["192.0.2.12"].reachable = False
    unheard = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert unheard.folded.recoveries == ()
    assert unheard.folded.keys[key].streak == streak_at_alert


def _registry_without(site: FakeSite, *names: str) -> bytes:
    """The site's own registry body with the entries named ``names`` left out."""
    assert site.registry is not None
    document = json.loads(site.registry)
    document["bmx_services"] = [s for s in document["bmx_services"] if s["id"]["name"] not in names]
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    "missing",
    [("TUNEIN",), ("LOCAL_INTERNET_RADIO", "TUNEIN")],
    ids=["one-entry", "both-entries-an-empty-list"],
)
def test_a_registry_missing_an_entry_alerts_at_its_threshold_and_recovers(
    home_site: FakeSite, tmp_path: Path, missing: tuple[str, ...]
) -> None:
    # The old guard counted an absent entry as a registry fault; here it is its own key, raised
    # whether or not a speaker is heard, at threshold 2 like registry-foreign.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    healthy_registry = home_site.registry
    home_site.registry = _registry_without(home_site, *missing)
    key = AlertKey(K.REGISTRY_ENTRY_MISSING, SERVICE_SUBJECT)
    first = _pass(home_site, settings, at=NOW + STEP)
    assert key in first.folded.keys
    assert first.folded.alerts == ()
    _deliver_everything(settings, first)
    second = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert second.folded.alerts == (key,)
    body = _carried(second).body
    assert "Site\n  registry-entry-missing" in body
    assert all(name in body for name in missing)
    assert K.REGISTRY_ENTRY_MISSING.fix in body
    _deliver_everything(settings, second)

    home_site.registry = healthy_registry
    back = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert back.folded.recoveries == (key,)


def test_one_unreadable_registry_reading_does_not_alert_and_the_next_read_clears_it(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # The service restarts nightly: one pass that finds its registry unreadable starts a streak
    # and nothing more, and a pass that reads it again ends that streak with nothing owed.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    healthy_registry = home_site.registry
    home_site.registry = None
    key = AlertKey(K.REGISTRY_UNREADABLE, SERVICE_SUBJECT)
    unread = _pass(home_site, settings, at=NOW + STEP)
    assert unread.folded.keys[key].streak == 1
    assert unread.folded.alerts == ()
    _deliver_everything(settings, unread)

    home_site.registry = healthy_registry
    back = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert key not in back.folded.keys
    assert back.folded.alerts == ()
    assert back.folded.recoveries == ()


@pytest.mark.parametrize(
    ("body", "reason"),
    [(None, "404"), (b"<html>maintenance</html>", "unexpected body")],
    ids=["not-found", "not-the-registry"],
)
def test_a_registry_that_stays_unreadable_alerts_at_its_threshold_with_the_reason_and_recovers(
    home_site: FakeSite, tmp_path: Path, body: bytes | None, reason: str
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    healthy_registry = home_site.registry
    home_site.registry = body
    key = AlertKey(K.REGISTRY_UNREADABLE, SERVICE_SUBJECT)
    for n in (1, 2):
        quiet = _pass(home_site, settings, at=NOW + n * STEP)
        assert quiet.folded.alerts == ()
        _deliver_everything(settings, quiet)
    third = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert third.folded.alerts == (key,)
    assert third.folded.keys[key].streak == 3
    message = _carried(third).body
    assert "Site\n  registry-unreadable" in message
    assert reason in message
    assert K.REGISTRY_UNREADABLE.fix in message
    _deliver_everything(settings, third)

    home_site.registry = healthy_registry
    back = _pass(home_site, settings, at=NOW + 4 * STEP)
    assert back.folded.recoveries == (key,)


def test_a_down_service_is_service_down_alone_and_holds_the_registry_streak(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # A down service is not asked for its registry: service-down alerts on its own, the registry
    # key neither grows towards a second alert nor clears, and nothing is owed for it once the
    # service answers with a readable registry.
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    healthy_registry = home_site.registry
    home_site.registry = None
    registry_key = AlertKey(K.REGISTRY_UNREADABLE, SERVICE_SUBJECT)
    down_key = AlertKey(K.SERVICE_DOWN, SERVICE_SUBJECT)
    for n in (1, 2):
        _deliver_everything(settings, _pass(home_site, settings, at=NOW + n * STEP))
    home_site.service_up = False
    alerted: list[tuple[AlertKey, ...]] = []
    for n in (3, 4, 5, 6):
        outcome = _pass(home_site, settings, at=NOW + n * STEP)
        assert all(f.kind is not K.REGISTRY_UNREADABLE for f in outcome.findings)
        assert outcome.folded.keys[registry_key].streak == 2
        if outcome.folded.alerts:
            alerted.append(outcome.folded.alerts)
        _deliver_everything(settings, outcome)
    assert alerted == [(down_key,)]

    home_site.service_up = True
    home_site.registry = healthy_registry
    back = _pass(home_site, settings, at=NOW + 7 * STEP)
    assert back.folded.recoveries == (down_key,)
    assert registry_key not in back.folded.keys


def test_a_delivery_record_keeps_what_accept_changed_after_the_pass(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    home_site.list_only("192.0.2.12")
    _pass(home_site, settings, at=NOW + STEP)
    due = _pass(home_site, settings, at=NOW + 2 * STEP)
    fell_off, unregistered = AlertKey(K.FELL_OFF, ONE), AlertKey(K.UNREGISTERED, TWO)
    assert due.folded.alerts == (fell_off,)

    # What accept may do after the pass saved and before its alert is recorded as delivered:
    # retire the key it settled, and change another.
    store = _store(settings)
    with store.lock():
        state = store.load()
        keys = {key: key_state for key, key_state in state.watch.keys.items() if key != fell_off}
        keys[unregistered] = replace(keys[unregistered], detail="changed by accept")
        store.save(replace(state, watch=replace(state.watch, keys=keys)))

    _deliver_everything(settings, due)
    after = _state(settings).watch.keys
    assert fell_off not in after, "a key accept retired stays retired"
    assert after[unregistered].detail == "changed by accept"


def test_a_short_from_the_last_known_good_and_one_from_the_stored_copy_are_one_finding(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Button 2 is gone from the speaker AND the service's copy (only the last-known-good knows);
    # button 3 is gone from the speaker while the service still holds it (classification sees it).
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    speaker = home_site.speakers["192.0.2.11"]
    speaker.presets = _without_presets(speaker.presets, {"2", "3"})
    home_site.stored["192.0.2.11"] = _without_rows(home_site.stored["192.0.2.11"], {2})

    outcome = _pass(home_site, settings, at=NOW + STEP)
    shorts = [f for f in outcome.findings if f.kind is K.SHORT]
    assert len(shorts) == 1
    assert shorts[0].detail == (
        "button(s) 3 missing on the speaker; button(s) 2 gone from the speaker and the service since last-known-good"
    )
    assert shorts[0].accept_may_fix
    key = AlertKey(K.SHORT, ONE)
    assert outcome.folded.alerts == (key,)
    assert outcome.folded.keys[key].detail == shorts[0].detail
    assert _message(outcome) is not None
    assert "soundtouch-watchdog accept" in _carried(outcome).body


def test_a_first_pass_with_the_service_down_takes_no_last_known_good(home_site: FakeSite, tmp_path: Path) -> None:
    home_site.service_up = False
    settings = _settings(tmp_path)
    outcome = _pass(home_site, settings, at=NOW)
    assert [f.kind for f in outcome.findings] == [K.SERVICE_DOWN]
    assert outcome.folded.keys[AlertKey(K.SERVICE_DOWN, SERVICE_SUBJECT)].streak == 1
    assert _state(settings).watch.baselines == {}
    # Nothing is due: the outage is under its threshold, and the summary waits for the service.
    assert _message(outcome) is None


def test_a_pass_with_the_service_down_keeps_every_last_known_good_as_it_was(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    before = _state(settings)
    home_site.service_up = False
    outcome = _pass(home_site, settings, at=NOW + STEP)
    assert K.SERVICE_DOWN in {f.kind for f in outcome.findings}
    # Every speaker is read at its last-known address, yet none fell off: only a service that
    # answers can say a speaker is no longer listed (decision 1).
    assert K.FELL_OFF not in {f.kind for f in outcome.findings}
    assert len(outcome.site.read_at_last_known_address) == 2
    # The speakers themselves were read at their last-known addresses and answered.
    assert all(r.reachable for r in outcome.site.speakers)
    after = _state(settings)
    assert after.watch.baselines == before.watch.baselines
    assert after.service_version == before.service_version


def test_a_new_service_version_is_kept_as_a_version_change(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    home_site.version = b'{"version":"v0.138.0"}'
    _pass(home_site, settings, at=NOW + STEP)
    saved = _state(settings)
    assert saved.service_version == "v0.138.0"
    assert saved.version_change == VersionChange(old="v0.137.1", new="v0.138.0", at=NOW + STEP)


# --- station passes (decision 3) ---------------------------------------------------------------


def test_only_a_station_pass_probes_streams_and_a_site_pass_holds_their_streaks(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    first = _pass(home_site, settings, at=NOW)
    streams = {p.stream for r in first.site.speakers for p in r.presets if p.stream}
    for stream in streams:
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    dead = "https://stream.radiotechnikum.at/CITYJAZZ"
    home_site.streams[dead] = FakeStream(404, "text/html", b"gone")
    key = AlertKey(K.STATION_DEAD, station_subject(dead))

    probed = _pass(home_site, settings, at=NOW + STEP, kind=PassKind.STATION)
    assert probed.folded.keys[key].streak == 1
    home_site.requests.clear()
    site_pass = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert [r for r in home_site.requests if ":8090/" not in r and "192.0.2.10:8000/" not in r] == []
    assert site_pass.folded.keys[key].streak == 1
    again = _pass(home_site, settings, at=NOW + 3 * STEP, kind=PassKind.STATION)
    assert again.folded.alerts == (key,)


# --- confirm holds -----------------------------------------------------------------------------


def test_a_held_alert_is_confirmed_only_by_a_recheck_that_can_see_it(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path, hold_s=300)
    _pass(home_site, settings, at=NOW)
    home_site.list_only("192.0.2.12")
    _pass(home_site, settings, at=NOW + STEP)
    key = AlertKey(K.FELL_OFF, ONE)

    held = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert (held.folded.alerts, held.folded.pending) == ((), (key,))
    assert held.folded.recheck_at == NOW + 2 * STEP + 300

    # With the service down the device list cannot be read: the recheck cannot see the key.
    home_site.service_up = False
    blind = _pass(home_site, settings, at=NOW + 2 * STEP + 300, kind=PassKind.RECHECK)
    assert (blind.folded.alerts, blind.folded.pending) == ((), (key,))
    assert blind.folded.keys[key].streak == 2
    # A recheck moves only held keys: the service fault it found waits for a regular pass.
    assert AlertKey(K.SERVICE_DOWN, SERVICE_SUBJECT) not in blind.folded.keys

    home_site.service_up = True
    seen = _pass(home_site, settings, at=NOW + 2 * STEP + 360, kind=PassKind.RECHECK)
    assert seen.folded.alerts == (key,)
    assert _message(seen) is not None
    assert _carried(seen).urgent


def test_a_recheck_of_a_held_station_probes_the_streams(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path, hold_s=300)
    first = _pass(home_site, settings, at=NOW)
    dead = next(p.stream for r in first.site.speakers for p in r.presets if p.stream)
    key = AlertKey(K.STATION_DEAD, station_subject(dead))
    _pass(home_site, settings, at=NOW + STEP, kind=PassKind.STATION)
    held = _pass(home_site, settings, at=NOW + 2 * STEP, kind=PassKind.STATION)
    assert key in held.folded.pending
    home_site.requests.clear()
    recheck = _pass(home_site, settings, at=NOW + 2 * STEP + 300, kind=PassKind.RECHECK)
    assert f"GET {dead}" in home_site.requests
    assert key in recheck.folded.alerts


# --- what a pass must leave alone, and what it says --------------------------------------------


def test_a_pass_carries_the_corrupt_notice_and_the_failing_pass_streak_through_unchanged(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    notice = CorruptNotice(moved_to=tmp_path / "state" / "state.json.corrupt-1", found_at=1)
    failing = FailingPasses(consecutive=2, since=60, reported=60)
    store = _store(settings)
    with store.lock():
        store.load()
        store.save(replace(StoredState.fresh(corrupt_notice=notice), failing_passes=failing))

    _pass(home_site, settings, at=NOW)
    saved = _state(settings)
    assert (saved.corrupt_notice, saved.failing_passes) == (notice, failing)
    assert saved.watch.last_pass_at == NOW


def test_every_pass_logs_one_line_with_its_counts(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(tmp_path)
    with caplog.at_level(logging.INFO, logger=PASS_LOGGER):
        one = _pass(home_site, settings, at=NOW)
        _deliver_everything(settings, one)
        home_site.speakers["192.0.2.12"].reachable = False
        home_site.list_only("192.0.2.12")
        two = _pass(home_site, settings, at=NOW + STEP)
        # The pass itself logs nothing: its caller writes the one line once it delivered.
        assert _pass_records(caplog) == []
        log_pass(one)
        log_pass(two, extra={"pass_delivered": 0})
    first, second = _pass_records(caplog)
    assert first.levelno == logging.INFO
    assert first.__dict__["pass_kind"] == "site"
    # Both captured speakers hold their presets in the absolute Orion form: listed, never alerting.
    assert first.__dict__["pass_findings"] == {"absolute-location": 2, "unregistered": 1}
    assert first.__dict__["pass_speakers_read"] == 2
    assert first.__dict__["pass_read_at_last_known_address"] == 0
    assert (first.__dict__["pass_alerts_due"], first.__dict__["pass_recoveries_due"]) == (0, 0)
    assert first.__dict__["pass_message_due"] is True
    assert second.__dict__["pass_findings"] == {"absolute-location": 1, "fell-off": 1, "unreachable": 1}
    assert second.__dict__["pass_read_at_last_known_address"] == 1
    assert second.__dict__["pass_held"] == 0
    assert second.__dict__["pass_message_due"] is False
    assert second.__dict__["pass_duration_s"] >= 0.0
    assert second.__dict__["pass_delivered"] == 0
    assert "pass_delivered" not in first.__dict__


def test_the_pass_line_names_each_kind_with_its_count_and_the_duration_in_its_text(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The text is what a journal without structured fields keeps: kinds and duration must be in it.
    # The findings are reversed so the line's kind order cannot come from the order they were found.
    one = _pass(home_site, _settings(tmp_path), at=NOW)
    outcome = replace(one, findings=tuple(reversed(one.findings)), duration_s=1.34)
    with caplog.at_level(logging.INFO, logger=PASS_LOGGER):
        log_pass(outcome)
    (record,) = _pass_records(caplog)
    assert record.getMessage() == (
        "site pass: 3 finding(s) [absolute-location 2, unregistered 1] in 1.3 s; "
        "0 alert(s) and 0 recovery(ies) due, 0 held"
    )


def test_the_pass_line_carries_each_kind_s_count_in_a_flat_field_safe_key(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A flat key per kind becomes its own journald field (PASS_FINDINGS_ABSOLUTE_LOCATION=2) once
    # journald is on; the nested pass_findings would arrive there as one string.
    one = _pass(home_site, _settings(tmp_path), at=NOW)
    with caplog.at_level(logging.INFO, logger=PASS_LOGGER):
        log_pass(one)
    (record,) = _pass_records(caplog)
    findings_keys = {key: value for key, value in record.__dict__.items() if key.startswith("pass_findings")}
    assert findings_keys == {
        "pass_findings": {"absolute-location": 2, "unregistered": 1},
        "pass_findings_absolute_location": 2,
        "pass_findings_unregistered": 1,
    }


def test_a_pass_line_without_findings_names_no_kinds(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    one = _pass(home_site, _settings(tmp_path), at=NOW)
    quiet = replace(one, findings=(), duration_s=0.04)
    with caplog.at_level(logging.INFO, logger=PASS_LOGGER):
        log_pass(quiet, warning="its delivery was not recorded")
    (record,) = _pass_records(caplog)
    assert record.levelno == logging.WARNING
    assert record.getMessage() == (
        "site pass: 0 finding(s) in 0.0 s; 0 alert(s) and 0 recovery(ies) due, 0 held; its delivery was not recorded"
    )
    assert [key for key in record.__dict__ if key.startswith("pass_findings")] == ["pass_findings"]
    assert record.__dict__["pass_findings"] == {}


def test_a_pass_over_the_composition_root_s_site_and_store_writes_the_configured_state_file(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    services = build_testing(site=home_site, now=NOW)
    store = services.open_state_store(settings, create=True)
    with services.open_site(settings) as access:
        outcome = run_pass(access, store, kind=PassKind.SITE, config=pass_config(settings, notifiers=()))
    assert outcome.now == NOW
    assert state_file(settings.state).is_file()
    assert set(_state(settings).watch.baselines) == {ONE, TWO}


# --- a notifier that keeps failing (decision 9) -------------------------------------------------


def _record_health(settings: WatchdogSettings, *deliveries: dict[str, SendOutcome]) -> None:
    """What the serve loop records after each delivery: the health, over the state as loaded."""
    store = _store(settings)
    with store.lock():
        state = store.load()
        health = state.notifier_health
        for outcomes in deliveries:
            health = health.after(outcomes, configured=("email", "ntfy"))
        store.save(replace(state, notifier_health=health))


FAILED = {"email": SendOutcome.sent(), "ntfy": SendOutcome.failed("the ntfy server answered HTTP 503")}


def test_a_notifier_that_failed_three_deliveries_in_a_row_is_an_alert_on_the_next_pass(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _record_health(settings, FAILED, FAILED, FAILED)
    outcome = _pass(home_site, settings, at=NOW + STEP)
    assert outcome.folded.alerts == (AlertKey(K.NOTIFIER_FAILING, "notifier:ntfy"),)
    assert _message(outcome) is not None
    assert _carried(outcome).urgent
    assert "notifier-failing" in _carried(outcome).body
    assert "3 deliveries in a row failed; last: the ntfy server answered HTTP 503" in _carried(outcome).body
    # The pass carries the health through: only a delivery changes it.
    assert outcome.state.notifier_health == _state(settings).notifier_health
    assert outcome.state.notifier_health.streaks["ntfy"].failures == 3


def test_a_notifier_that_failed_twice_is_no_alert(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _record_health(settings, FAILED, FAILED)
    assert _message(_pass(home_site, settings, at=NOW + STEP)) is None


def test_a_failing_notifier_that_works_again_is_reported_recovered(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW))
    _record_health(settings, FAILED, FAILED, FAILED)
    _deliver_everything(settings, _pass(home_site, settings, at=NOW + STEP))
    _record_health(settings, {"email": SendOutcome.sent(), "ntfy": SendOutcome.sent()})
    outcome = _pass(home_site, settings, at=NOW + 2 * STEP)
    assert outcome.folded.recoveries == (AlertKey(K.NOTIFIER_FAILING, "notifier:ntfy"),)
    assert _state(settings).notifier_health == NotifierHealth.empty()


# --- a service that lists no speakers (serve's counted form of check's UNKNOWN) ------------------


def test_a_service_that_keeps_listing_no_speakers_alerts_at_its_threshold_and_recovers_once_one_appears(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    speakers = dict(home_site.speakers)
    home_site.speakers.clear()
    key = AlertKey(K.NO_SPEAKERS, SERVICE_SUBJECT)
    outcomes = [_pass(home_site, settings, at=NOW + step * STEP) for step in range(3)]
    for outcome in outcomes:
        _deliver_everything(settings, outcome)
    # One empty list (an AfterTouch restart) is no alert; the third in a row is.
    assert [key in o.folded.alerts for o in outcomes] == [False, False, True]
    assert [_message(o) is not None for o in outcomes] == [False, False, True]
    alert = _message(outcomes[2])
    assert alert is not None
    assert "no-speakers" in alert.body
    assert K.NO_SPEAKERS.fix in alert.body
    # The first-pass summary stays deferred while nothing is expected: nothing was taken.
    assert _state(settings).first_pass_summary.due_since is None
    home_site.speakers.update(speakers)
    back = _pass(home_site, settings, at=NOW + 3 * STEP)
    assert key in back.folded.recoveries


def test_a_single_empty_device_list_between_full_ones_does_not_alert(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    speakers = dict(home_site.speakers)
    home_site.speakers.clear()
    first = _pass(home_site, settings, at=NOW)
    home_site.speakers.update(speakers)
    second = _pass(home_site, settings, at=NOW + STEP)
    assert first.findings == tuple(f for f in first.findings if f.kind is K.NO_SPEAKERS)
    assert AlertKey(K.NO_SPEAKERS, SERVICE_SUBJECT) not in _state(settings).watch.keys
    assert all(f.kind is not K.NO_SPEAKERS for f in second.findings)


def test_a_site_with_last_known_goods_that_loses_its_whole_list_reports_fell_off_not_no_speakers(
    home_site: FakeSite, tmp_path: Path
) -> None:
    # Every known speaker raises fell-off ("no longer in the service's device list"); a second
    # streak for the same fault would alert twice for one cause.
    settings = _settings(tmp_path)
    _pass(home_site, settings, at=NOW)
    assert set(_state(settings).watch.baselines) == {ONE, TWO}
    home_site.devices_body = b'{"success": true, "data": {}}'
    lost = _pass(home_site, settings, at=NOW + STEP)
    kinds = {f.kind for f in lost.findings}
    assert K.FELL_OFF in kinds
    assert K.NO_SPEAKERS not in kinds


def test_a_kind_every_notifier_mutes_is_counted_in_every_pass_but_never_made_due(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(tmp_path).model_validate(
        {
            **_settings(tmp_path).model_dump(),
            "thresholds": {"service_down": 1},
            "messages": {"email": {"muted_kinds": ["service-down"]}},
        }
    )
    home_site.service_up = False
    with caplog.at_level(logging.INFO, logger=PASS_LOGGER):
        for step in range(3):
            outcome = _pass(home_site, settings, at=NOW + step * STEP, notifiers=("email",))
            assert outcome.folded.alerts == ()
            assert outcome.folded.pending == ()
            log_pass(outcome)
    records = _pass_records(caplog)
    assert len(records) == 3
    assert all(record.__dict__["pass_findings"].get("service-down") == 1 for record in records)


def _clock_jumps_when_read(site: FakeSite, clock: FakeClock, *, to: int) -> httpx2.MockTransport:
    """The site's transport, but the wall clock stands at ``to`` from the first clock request on.

    It stands in for a pass that took a while to reach the speakers: whatever the pass's own start
    time says, the clock is read later.
    """
    inner = site.transport()

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/clockTime":
            clock.advance(to - clock.now())
        return inner.handle_request(request)

    return httpx2.MockTransport(handle)


def _pass_with_clock_read_at(site: FakeSite, settings: WatchdogSettings, *, start: int, read_at: int) -> PassOutcome:
    clock = FakeClock(start)
    opener = site_opener(transport=_clock_jumps_when_read(site, clock, to=read_at), clock=clock)
    with opener(settings) as access:
        return run_pass(
            access, _store(settings), kind=PassKind.SITE, config=pass_config(settings, notifiers=("email",))
        )


def _every_speaker_clock_at(site: FakeSite, epoch: int) -> None:
    for speaker in site.speakers.values():
        speaker.clock_time = f'<?xml version="1.0"?><clockTime utcTime="{epoch}"/>'.encode()


def test_a_pass_judges_each_clock_at_its_own_read_not_the_pass_start(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path).model_copy(update={"clock_tolerance_s": 3600})
    _every_speaker_clock_at(home_site, NOW)
    # The pass started two hours before it read clocks that are exactly right for their read.
    early = _pass_with_clock_read_at(home_site, settings, start=NOW - 7200, read_at=NOW)
    assert K.CLOCK_RESET not in {f.kind for f in early.findings}


def test_a_pass_start_cannot_hide_a_clock_that_is_wrong_when_read(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path).model_copy(update={"clock_tolerance_s": 3600})
    _every_speaker_clock_at(home_site, NOW)
    late = _pass_with_clock_read_at(home_site, settings, start=NOW, read_at=NOW + 7200)
    assert [f.subject for f in late.findings if f.kind is K.CLOCK_RESET] == [ONE, TWO]
