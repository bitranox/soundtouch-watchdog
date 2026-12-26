"""docs/protocol.md and its recorded exchanges say what the status socket does."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from api_world import CONFIGURED
from pydantic import BaseModel
from status_socket_examples import FOLDER, examples
from wifi_samples import HALL_2, check_failed, lost, off_wifi, reading, refused, silent

from soundtouch_watchdog.adapters.api import protocol
from soundtouch_watchdog.adapters.api.protocol import ANSWER_LIMIT, REQUEST_LIMIT, Command, ErrorCode, word
from soundtouch_watchdog.adapters.config.api_settings import SOCKET_NAME, ApiSettings
from soundtouch_watchdog.adapters.config.stored_settings import live_settings
from soundtouch_watchdog.adapters.config.watchdog import message_routing
from soundtouch_watchdog.adapters.wifi_words import WIFI_STATE_WORDS
from soundtouch_watchdog.application.change_settings import FixedType
from soundtouch_watchdog.application.live_status import NAME_CHARS, PRESETS_SHOWN, TEXT_CHARS, Standing, WhoKnows
from soundtouch_watchdog.application.settings_store import SettingsProblem
from soundtouch_watchdog.application.watch_pass import PassKind
from soundtouch_watchdog.domain.account_repair import LatchReason, RepairResult
from soundtouch_watchdog.domain.changeable import SettingType
from soundtouch_watchdog.domain.clock_repair import ClockRepairResult
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.message_part import MessagePart
from soundtouch_watchdog.domain.readings import ServiceStatus
from soundtouch_watchdog.domain.wedge_repair import WedgeResult
from soundtouch_watchdog.domain.wifi_history import (
    CHANGES_KEPT,
    MOST_BUCKETS,
    STRETCHES_KEPT,
    HistoryRange,
    fold_history,
    history_window,
)
from soundtouch_watchdog.domain.wifi_report import HourState, SignalLevel

if TYPE_CHECKING:
    from enum import StrEnum

PAGE = (Path(__file__).resolve().parents[1] / "docs" / "protocol.md").read_text(encoding="utf-8")


def _section(heading: str) -> str:
    (body,) = re.findall(rf"^#+ {re.escape(heading)}\n(.*?)(?=^#|\Z)", PAGE, flags=re.MULTILINE | re.DOTALL)
    return body


@pytest.mark.parametrize(
    ("heading", "lists"),
    [
        ("Error codes", (ErrorCode,)),
        ("Passes", (PassKind,)),
        ("Faults", (FindingKind,)),
        ("Alerts", (Standing,)),
        ("Speakers", (WhoKnows,)),
        ("Service", (ServiceStatus,)),
        ("Repairs", (RepairResult, ClockRepairResult, WedgeResult)),
        ("Stopped repairs", (LatchReason,)),
        ("Signal levels", (SignalLevel,)),
        ("Types of settings", (SettingType, FixedType)),
        ("Why a setting is fixed", (protocol.WhyFixed,)),
        ("Trouble with stored changes", (SettingsProblem,)),
    ],
)
def test_each_list_of_words_is_whole(heading: str, lists: tuple[type[StrEnum], ...]) -> None:
    told = re.findall(r"^\| `([a-z_]+)` ", _section(heading), flags=re.MULTILINE)
    assert len(told) == len(set(told))
    assert set(told) == {word(member) for each in lists for member in each}


def test_the_list_of_wifi_states_is_the_states_an_answer_holds() -> None:
    told = re.findall(r"^\| `([a-z_]+)` ", _section("Wi-Fi states"), flags=re.MULTILINE)
    window = history_window(HistoryRange.DAY, now=1_796_400_000)
    makers = (reading, lost, silent, off_wifi, refused, check_failed)
    moved = reading(window.start + 60 * len(makers), link=HALL_2)
    samples = [*(make(window.start + 60 * at) for at, make in enumerate(makers)), moved]
    history = fold_history(samples, window=window, usual_s=60)
    assert history.change_count == 1
    held = {state for bucket in history.buckets for state in bucket.seconds}
    assert WIFI_STATE_WORDS.keys() == set(HourState)
    assert sorted(told) == sorted(WIFI_STATE_WORDS[state] for state in held)


def test_every_field_of_every_answer_is_described() -> None:
    models = [each for _, each in inspect.getmembers(protocol, inspect.isclass) if issubclass(each, BaseModel)]
    fields = {name for each in models if each.__module__ == protocol.__name__ for name in each.model_fields}
    assert len(fields) > 60
    spans = {part for span in re.findall(r"`([^`\n]+)`", PAGE) for part in span.split(".")}
    assert fields - spans == set()


def test_the_commands_the_ranges_and_the_bounds_are_those_of_the_program() -> None:
    settings = ApiSettings()
    for said in (
        *(f"`{each}`" for each in (*Command, *HistoryRange)),
        f"at most {REQUEST_LIMIT // 1024} KiB",
        f"at most {ANSWER_LIMIT // 1024} KiB",
        f"`request_timeout_s` ({settings.request_timeout_s} s)",
        f"`max_connections` ({settings.max_connections})",
        f"at most {MOST_BUCKETS} buckets",
        f"at most {TEXT_CHARS} characters, every other text of theirs to at most {NAME_CHARS} characters",
        f"at most {PRESETS_SHOWN} of its buttons",
        f"newest {STRETCHES_KEPT} times",
        f"newest {CHANGES_KEPT} moves",
        f"/run/soundtouch-watchdog/{SOCKET_NAME}",
        f"version {protocol.VERSION}.",
    ):
        assert said in " ".join(PAGE.split()), said


def test_the_recorded_exchanges_are_what_the_socket_answers() -> None:
    # Written anew by: python tests/status_socket_examples.py
    recorded = {each.name: each.read_bytes() for each in FOLDER.iterdir()}
    assert recorded == examples()


def _recorded(name: str) -> dict[str, Any]:
    return json.loads((FOLDER / name).read_bytes().splitlines()[1])["data"]


def test_the_recorded_status_is_one_the_recorded_settings_bring_about() -> None:
    settings, status = _recorded("settings.jsonl"), _recorded("status.jsonl")
    changes = {each["id"]: each["value"] for each in settings["settings"] if each["source"] == "changed"}
    names = settings["notifiers"]
    live = live_settings(CONFIGURED, changes, notifiers=names)
    assert live.paused_repairs
    assert status["repairs_paused"] == [word(kind) for kind in live.paused_repairs]
    routing = message_routing(live.settings, notifiers=names)
    told = status["messages"]
    assert told["not_sent"] == sorted(word(kind) for kind in routing.unrouted_kinds())
    assert told["damaged_data_off"] is routing.reaches_nobody(MessagePart.CORRUPT_STATE)
    assert {each["name"] for each in told["failing"]} <= set(names)
    values = {each["id"]: each["value"] for each in settings["settings"]}
    assert (values["intervals.site_pass_s"], values["wifi.enabled"]) == (status["site_pass_s"], True)


def test_the_page_names_each_recorded_exchange() -> None:
    assert set(re.findall(r"^\| `([a-z-]+\.jsonl)` ", PAGE, flags=re.MULTILINE)) == set(examples())


@pytest.mark.parametrize("name", sorted(examples()))
def test_an_exchange_is_two_lines_and_holds_what_its_name_says(name: str) -> None:
    asked, answered, rest = examples()[name].split(b"\n")
    request, answer = json.loads(asked), json.loads(answered)
    assert rest == b""
    if answer["ok"]:
        assert answer["command"] == request["command"]
    else:
        assert name == f"{answer['error']['code'].replace('_', '-')}.jsonl"
