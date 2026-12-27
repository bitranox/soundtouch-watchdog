"""What the status socket answers, a line in and a line out."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from api_world import NOW, SPEAKER_B, STATUS, Board, Clock, answers, samples
from wifi_samples import ATTIC_5, HALL_2, HALL_5, SPEAKER, StoredSamples, lost, reading

from soundtouch_watchdog.adapters.api.protocol import ANSWER_LIMIT, REQUEST_LIMIT, word
from soundtouch_watchdog.application.live_status import (
    NAME_CHARS,
    LiveMessages,
    LivePreset,
    LiveView,
    Standing,
    WhoKnows,
)
from soundtouch_watchdog.application.state import FailingPasses
from soundtouch_watchdog.application.watch_pass import PassKind
from soundtouch_watchdog.domain.account_repair import LatchReason, RepairResult
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.errors import DatabaseMissingError, StoreFault, WifiStoreError
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.readings import ServiceStatus
from soundtouch_watchdog.domain.wedge_repair import WedgeResult
from soundtouch_watchdog.domain.wifi_report import Link, SignalLevel

if TYPE_CHECKING:
    from collections.abc import Mapping
    from enum import StrEnum

    from soundtouch_watchdog.adapters.api import Answers

HISTORY: dict[str, object] = {"command": "wifi_history", "device_id": SPEAKER, "range": "24h"}


def _ask(world: Answers, line: bytes | Mapping[str, object]) -> dict[str, Any]:
    sent = line if isinstance(line, bytes) else json.dumps({"version": 1, **line}).encode() + b"\n"
    answer = world.answer(sent)
    assert answer.endswith(b"\n")
    assert answer.count(b"\n") == 1
    return json.loads(answer)


def _code(world: Answers, line: bytes | Mapping[str, object]) -> tuple[str, str | None]:
    answer = _ask(world, line)
    assert answer["ok"] is False
    assert (answer["version"], answer["answered_at"], answer["error"]["versions"]) == (1, NOW, [1])
    return answer["error"]["code"], answer["error"]["field"]


def test_the_status_carries_the_pass_the_speakers_and_what_stands() -> None:
    answer = _ask(answers(), {"command": "status"})
    assert (answer["version"], answer["ok"], answer["command"], answer["answered_at"]) == (1, True, "status", NOW)
    data = answer["data"]
    assert (data["site"], data["watchdog_version"], data["site_pass_s"]) == ("home", "1.2.3", 3600)
    assert data["last_pass"] == {"kind": "site", "started_at": NOW - 100, "completed_at": NOW - 88}
    assert data["failing"] is None
    (finding,) = data["findings"]
    assert (finding["kind"], finding["standing"], finding["since_at"]) == ("unreachable", "not_sent", NOW - 3700)
    first, second = data["speakers"]
    assert (first["known_by"], first["error"], first["clock_offset_s"]) == ("both", None, -3)
    assert first["presets"] == [{"slot": 1, "name": "Example Radio", "source": "TUNEIN"}]
    assert first["repairs"] == [
        {"kind": "account_short", "started_at": NOW - 7290, "result": "did_not_hold"},
        {"kind": "clock_reset", "started_at": NOW - 10_890, "result": "no_source_answered"},
    ]
    assert (second["presets"], second["presets_read"]) == (None, False)
    assert (second["error"], second["source"], second["last_good_at"]) == ("ConnectTimeout: timed out", None, None)
    assert data["service"]["changed"] == {"old": "v0.136.0", "new": "v0.137.1", "changed_at": NOW - 90_000}
    assert data["service"]["error"] is None
    assert data["messages"] == {
        "silent": False,
        "not_sent": ["unreachable"],
        "alerts_off": False,
        "failing_passes_off": False,
        "damaged_data_off": False,
        "failing": [{"name": "ntfy", "failures": 2}],
    }
    assert data["repairs_stopped"] == {"reason": "did_not_hold", "since_at": NOW - 3700}
    assert data["repairs_paused"] == ["account_short", "short"]
    assert (data["state_replaced_at"], data["samples_replaced_at"]) == (None, NOW - 7250)
    assert data["settings_replaced_at"] is None


def test_the_status_carries_the_other_value_of_each_field_too() -> None:
    """A field that holds one value in the example site could stand still and nobody would see it."""
    troubled = replace(
        STATUS,
        speakers=(replace(SPEAKER_B, reachable=True, wedged=True, presets=()),),
        service=replace(STATUS.service, status=ServiceStatus.DOWN, error="connection refused", unreadable_entries=2),
        messages=LiveMessages(
            silent=True, not_sent=(), alerts_off=True, failing_passes_off=True, damaged_data_off=True, failing=()
        ),
        repairs_paused=(),
        settings_replaced_at=NOW - 40,
        state_replaced_at=NOW - 50,
        samples_replaced_at=None,
    )
    data = _ask(answers(board=Board(LiveView(troubled))), {"command": "status"})["data"]
    assert [(each["wedged"], each["presets"]) for each in data["speakers"]] == [(True, [])]
    service = data["service"]
    assert (service["status"], service["error"], service["unreadable_entries"]) == ("down", "connection refused", 2)
    messages = data["messages"]
    assert (messages["silent"], messages["alerts_off"]) == (True, True)
    assert (messages["failing_passes_off"], messages["damaged_data_off"]) == (True, True)
    assert (data["repairs_paused"], data["settings_replaced_at"]) == ([], NOW - 40)
    assert (data["state_replaced_at"], data["samples_replaced_at"]) == (NOW - 50, None)


def test_before_the_first_pass_the_answer_is_not_ready_and_says_what_failed() -> None:
    board = Board(LiveView())
    assert _code(answers(board=board), {"command": "status"}) == ("not_ready", None)
    board.view = LiveView(failing=FailingPasses(consecutive=2, since=NOW - 60))
    assert _ask(answers(board=board), {"command": "status"})["error"]["failing"] == {"count": 2, "since_at": NOW - 60}


def test_passes_that_fail_stand_beside_the_last_completed_one() -> None:
    board = Board(LiveView(STATUS, FailingPasses(consecutive=3, since=NOW - 50)))
    data = _ask(answers(board=board), {"command": "status"})["data"]
    assert data["failing"] == {"count": 3, "since_at": NOW - 50}
    assert data["last_pass"]["started_at"] == NOW - 100


def test_the_link_of_now_carries_its_verdict_and_the_limits_it_is_drawn_from() -> None:
    data = _ask(answers(), {"command": "wifi_now"})["data"]
    assert (data["sampling"], data["interval_s"]) == (True, 60)
    assert data["limits_dbm"] == {"good": -65, "fair": -70, "weak": -76}
    (link,) = data["speakers"]
    assert (link["device_id"], link["state"], link["signal_dbm"], link["level"]) == (SPEAKER, "ok", -60, "good")
    assert link["access_point"] == {
        "bssid": "00:00:5e:00:53:1f",
        "name": None,
        "frequency_mhz": 5300,
        "channel": 60,
        "band": "5 GHz",
    }


def test_a_speaker_without_a_sample_has_no_reading_rather_than_a_zero() -> None:
    (link,) = _ask(answers(stored=StoredSamples({SPEAKER: ()})), {"command": "wifi_now"})["data"]["speakers"]
    assert link == {
        "device_id": SPEAKER,
        "name": None,
        "sampled_at": None,
        "state": "no_samples",
        "signal_dbm": None,
        "level": None,
        "access_point": None,
    }


def test_a_text_nobody_gave_is_null_and_never_empty() -> None:
    speaker = replace(SPEAKER_B, name="", source="", presets=(LivePreset(1, "", ""),))
    finding = replace(STATUS.findings[0], name="", detail="")
    data = _ask(
        answers(board=Board(LiveView(replace(STATUS, speakers=(speaker,), findings=(finding,))))),
        {"command": "status"},
    )["data"]
    told = data["speakers"][0]
    assert (told["name"], told["source"], told["presets"]) == (None, None, [{"slot": 1, "name": None, "source": None}])
    assert (data["findings"][0]["name"], data["findings"][0]["detail"]) == (None, None)
    assert '""' not in json.dumps(data)


def test_a_speaker_named_by_a_url_shows_no_more_than_its_host() -> None:
    stored = samples()
    named = {
        speaker: [replace(each, name='http://user:pw@radio.example/a "b?token=SECRET') for each in taken]
        for speaker, taken in stored.speakers.items()
    }
    links = _ask(answers(stored=StoredSamples(named)), {"command": "wifi_now"})["data"]["speakers"]
    assert "http://radio.example/..." in {each["name"] for each in links}
    assert "SECRET" not in repr(links)


def test_while_sampling_is_off_nothing_is_opened() -> None:
    world = answers(sampling=False)
    data = _ask(world, {"command": "wifi_now"})["data"]
    assert data == {"sampling": False, "interval_s": None, "limits_dbm": None, "speakers": []}
    assert _code(world, HISTORY) == ("sampling_off", None)


def test_a_history_tells_dropouts_changes_and_the_time_it_covers() -> None:
    data = _ask(answers(), HISTORY)["data"]
    assert (data["device_id"], data["range"], data["bucket_s"], data["end_at"]) == (SPEAKER, "24h", 300, NOW)
    assert data["start_at"] <= NOW - 86_400
    assert (data["first_sample_at"], data["last_sample_at"]) == (NOW - 7200, NOW - 60)
    assert data["oldest_kept_at"] == NOW - 7200
    assert {"state": "lost", "start_at": NOW - 3900, "end_at": NOW - 3600} in data["stretches"]
    assert data["stretch_count"] == len(data["stretches"])
    (change,) = data["changes"]
    assert (change["before"]["name"], change["after"]["bssid"]) == ("hall", "00:00:5e:00:53:1f")
    assert data["change_count"] == 1
    assert (data["first_access_point"]["name"], data["access_point"]["name"]) == ("hall", None)
    told = [bucket for bucket in data["buckets"] if bucket["samples"]]
    assert sum(bucket["samples"] for bucket in told) == 120
    assert (told[-1]["median_dbm"], told[-1]["level"]) == (-60, "good")
    empty = data["buckets"][0]
    assert (empty["samples"], empty["median_dbm"], empty["level"]) == (0, None, None)
    assert empty["seconds"] == {"no_samples": 300}


def test_stretches_and_changes_are_told_oldest_first() -> None:
    begins = NOW - 1200
    links = [HALL_5, HALL_2, ATTIC_5]
    taken = [
        lost(begins + 60 * at) if at in {3, 12} else reading(begins + 60 * at, link=links[at // 7]) for at in range(20)
    ]
    data = _ask(answers(stored=StoredSamples({SPEAKER: taken})), HISTORY)["data"]
    assert [each["start_at"] for each in data["stretches"] if each["state"] == "lost"] == [begins + 180, begins + 720]
    assert [each["changed_at"] for each in data["changes"]] == [begins + 420, begins + 840]


def test_the_id_of_a_speaker_may_be_asked_for_in_lower_case() -> None:
    answer = _ask(answers(), {**HISTORY, "device_id": SPEAKER.lower()})
    assert answer["data"]["device_id"] == SPEAKER


@pytest.mark.parametrize("in_set", [None, ()])
def test_the_id_wifi_now_hands_out_works_as_it_stands(in_set: tuple[str, ...] | None) -> None:
    """A device that spells its id in lower case is stored so; it keeps its history off the set too."""
    spelled = SPEAKER.lower()
    world = answers(stored=StoredSamples({spelled: (reading(NOW - 60),)}, in_set=in_set))
    if in_set is None:
        assert [each["device_id"] for each in _ask(world, {"command": "wifi_now"})["data"]["speakers"]] == [spelled]
    for asked in (spelled, SPEAKER):
        data = _ask(world, {**HISTORY, "device_id": asked})["data"]
        assert (data["device_id"], data["oldest_kept_at"]) == (spelled, NOW - 60)


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("x" * 5000, "x" * (NAME_CHARS - 3) + "..."),
        ("http://user:pw@radio.example/a?token=SECRET", "http://radio.example/..."),
    ],
)
def test_an_id_no_history_can_be_asked_by_is_cut_like_any_text(stored: str, shown: str) -> None:
    world = answers(stored=StoredSamples({stored: (reading(NOW - 60),)}))
    (link,) = _ask(world, {"command": "wifi_now"})["data"]["speakers"]
    assert link["device_id"] == shown
    assert _code(world, {**HISTORY, "device_id": stored[:200]}) == ("bad_value", "device_id")


@pytest.mark.parametrize(
    ("line", "code", "field"),
    [
        (b"\n", "bad_value", None),
        (b"[1]\n", "bad_value", None),
        (b"{\n", "bad_value", None),
        (b"\xff\xfe\n", "bad_value", None),
        (b"[" * 4000 + b"\n", "bad_value", None),
        (b"{}\n", "bad_value", "version"),
        (b'{"version": true, "command": "status"}\n', "bad_value", "version"),
        (b'{"version": "1", "command": "status"}\n', "bad_value", "version"),
        (b'{"version": 2, "command": "status"}\n', "unsupported_version", "version"),
        (b'{"version": 1}\n', "unknown_command", "command"),
        (b'{"version": 1, "command": ["status"]}\n', "unknown_command", "command"),
        (b'{"version": 1, "command": "reboot"}\n', "unknown_command", "command"),
        (b'{"version": 1, "command": "' + b"x" * REQUEST_LIMIT + b'"}\n', "too_large", None),
    ],
)
def test_a_line_that_is_no_request_is_refused_by_a_code(line: bytes, code: str, field: str | None) -> None:
    assert _code(answers(), line) == (code, field)


@pytest.mark.parametrize(
    ("changed", "field"),
    [
        ({"device_id": "F0F00000000"}, "device_id"),
        ({"device_id": "F0F000000001\n"}, "device_id"),
        ({"device_id": "../../etc/pa"}, "device_id"),
        ({"device_id": 123456789012}, "device_id"),
        ({"device_id": "F0F0000000FF"}, "device_id"),  # well formed, and nobody's
        ({"range": "1h"}, "range"),
        ({"range": None}, "range"),
    ],
)
def test_a_wrong_value_names_its_field(changed: dict[str, object], field: str) -> None:
    assert _code(answers(), {**HISTORY, **changed}) == ("bad_value", field)


def test_a_field_nobody_knows_is_ignored() -> None:
    assert _ask(answers(), {"command": "status", "colour": "red"})["ok"] is True


def test_a_refusal_does_not_quote_what_was_sent() -> None:
    for line in (b'{"version": 1, "command": "hunter2"}\n', b"hunter2\n"):
        assert b"hunter2" not in answers().answer(line)


def test_a_locked_database_is_busy_and_a_damaged_one_an_internal_error(caplog: pytest.LogCaptureFixture) -> None:
    busy = answers(stored=StoredSamples(refuses=WifiStoreError("database is locked", fault=StoreFault.BUSY)))
    damaged = StoredSamples(refuses=WifiStoreError("malformed disk image", fault=StoreFault.DAMAGED))
    with caplog.at_level(logging.WARNING):
        for ask in ({"command": "wifi_now"}, HISTORY):
            assert _code(busy, ask) == ("busy", None)
        assert caplog.messages == []
        world = answers(stored=damaged)
        for _ in range(3):
            assert _code(world, {"command": "wifi_now"}) == ("internal_error", None)
        assert len(caplog.messages) == 1  # a page asks every few seconds
        assert "malformed disk image" in caplog.text
        damaged.refuses = None
        damaged.speakers = {SPEAKER: ()}
        assert _ask(world, {"command": "wifi_now"})["ok"] is True
        damaged.refuses = WifiStoreError("malformed disk image", fault=StoreFault.DAMAGED)
        assert _code(world, {"command": "wifi_now"}) == ("internal_error", None)
        assert len(caplog.messages) == 1  # over in between or not, once an hour is enough


def test_a_fault_is_logged_again_in_the_next_hour_and_another_one_at_once(caplog: pytest.LogCaptureFixture) -> None:
    clock = Clock()
    damaged = StoredSamples(refuses=WifiStoreError("malformed disk image", fault=StoreFault.DAMAGED))
    world = answers(stored=damaged, clock=clock)
    _ask(world, {"command": "wifi_now"})
    damaged.refuses = OSError("the disk is gone")
    _ask(world, {"command": "wifi_now"})
    assert ["malformed" in each for each in caplog.messages] == [True, False]
    clock.at += 3600
    _ask(world, {"command": "wifi_now"})
    assert len(caplog.messages) == 3


def test_asking_for_a_damaged_and_a_sound_speaker_in_turn_logs_the_damage_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A page draws every speaker, so the answer that works must not make the log forget the one that does not."""
    stored = samples()
    world = answers(stored=stored)
    refusal = WifiStoreError("a stored sample holds no valid ts", fault=StoreFault.DAMAGED)
    for _ in range(20):
        stored.refuses = refusal
        assert _code(world, HISTORY) == ("internal_error", None)
        stored.refuses = None
        assert _ask(world, HISTORY)["ok"] is True
    assert len(caplog.messages) == 1


def test_a_url_in_the_logged_reason_is_cut_to_its_host(caplog: pytest.LogCaptureFixture) -> None:
    broken = StoredSamples(refuses=OSError("no answer from http://user:SECRET@host.example/x?token=SECRET today"))
    assert _code(answers(stored=broken), {"command": "wifi_now"}) == ("internal_error", None)
    assert "http://host.example/... today" in caplog.text
    assert "SECRET" not in caplog.text


def test_a_missing_database_shows_nobody() -> None:
    world = answers(stored=StoredSamples(refuses=DatabaseMissingError(Path("/s/w.sqlite"))))
    assert _ask(world, {"command": "wifi_now"})["data"]["speakers"] == []


def test_a_byte_of_the_settings_that_is_no_text_does_not_stop_the_answer() -> None:
    """A site name from an environment that is not UTF-8 holds what no JSON text can carry."""
    world = answers(board=Board(LiveView(replace(STATUS, site="K" + chr(0xDCFC) + "che"))))
    assert _ask(world, {"command": "status"})["data"]["site"] == "K?che"


def test_an_answer_past_the_limit_is_refused_whole() -> None:
    asked = b'{"version": 1, "command": "status"}'

    def named(length: int) -> Answers:
        long = replace(SPEAKER_B, name="x" * length)
        return answers(board=Board(LiveView(replace(STATUS, speakers=(long,)))))

    room = ANSWER_LIMIT - len(named(1).answer(asked)) + 1
    assert len(named(room).answer(asked)) == ANSWER_LIMIT
    assert _code(named(room + 1), asked) == ("too_large", None)


@pytest.mark.parametrize("asked", ["24h", "7d", "30d"])
def test_the_longest_history_fits_well_inside_the_limit(asked: str) -> None:
    states: tuple[dict[str, Any], ...] = (
        {},
        {"reachable": False},
        {"connected": False},
        {"connected": None, "link": None, "error": "x"},
    )
    stored = [
        reading(ts, **{"link": Link(f"00:00:5e:00:53:{n % 7:02x}", 5300), **states[n % 4]})
        for n, ts in enumerate(range(NOW - 31 * 86_400, NOW, 600))
    ]
    answer = answers(stored=StoredSamples({SPEAKER: stored})).answer(
        json.dumps({"version": 1, **HISTORY, "range": asked}).encode()
    )
    data = json.loads(answer)["data"]
    assert len(data["stretches"]) == 100
    assert data["stretch_count"] > 100
    assert len(data["buckets"]) <= 300
    assert len(answer) < ANSWER_LIMIT / 2


def test_every_word_of_the_program_has_one_spelling_of_its_own_in_the_protocol() -> None:
    enums: tuple[type[StrEnum], ...] = (
        FindingKind,
        Standing,
        WhoKnows,
        PassKind,
        ServiceStatus,
        LatchReason,
        ClockRepairResult,
        WedgeResult,
        RepairResult,
        SignalLevel,
    )
    for each in enums:
        words = [word(member) for member in each]
        assert len(set(words)) == len(words)
        assert all(re.fullmatch("[a-z]+(_[a-z]+)*", told) for told in words), words


def test_the_samples_of_the_world_are_read_through_one_open_each() -> None:
    stored = samples()
    _ask(answers(stored=stored), {"command": "wifi_now"})
    assert (stored.opened, stored.is_open) == (1, False)


def test_a_wifi_state_has_the_word_the_wifi_report_has_for_it() -> None:
    """One program reads both, so the socket and `wifi report --json` name a state alike."""
    silent = reading(NOW - 60, reachable=False)
    off = reading(NOW - 60, connected=False, link=None, signal_dbm=None)
    for sample, told in ((silent, "not_reachable"), (off, "not_on_wifi")):
        world = answers(stored=StoredSamples({SPEAKER: [sample]}))
        (link,) = _ask(world, {"command": "wifi_now"})["data"]["speakers"]
        history = _ask(world, HISTORY)["data"]
        assert link["state"] == told
        assert told in {each["state"] for each in history["stretches"]}
        assert told in {name for bucket in history["buckets"] for name in bucket["seconds"]}
