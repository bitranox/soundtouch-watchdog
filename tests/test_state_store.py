"""The state store: schema v1 on disk, atomic writes, one OS lock over a pass, corrupt files moved aside."""

from __future__ import annotations

import errno
import os
import pwd
import stat
import tempfile
import threading
import typing
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import pydantic_core
import pytest
from conftest import own_user, runs_as_root, try_lock_from_another_thread
from filelock import FileLock
from pydantic import BaseModel, SecretStr, TypeAdapter

if TYPE_CHECKING:
    from collections.abc import Callable

from soundtouch_watchdog.adapters.config.watchdog import (
    AdminCredentials,
    HeartbeatSettings,
    Intervals,
    RepairSettings,
    StateSettings,
    WatchdogSettings,
    state_file,
)
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import (
    FileStateStore,
    LatchingFileStateStore,
    StateDocument,
    StoreSeams,
    serve_instance_lock,
    state_store_opener,
)
from soundtouch_watchdog.application.state import (
    CorruptNotice,
    CorruptNotices,
    FailingPasses,
    FirstPassSummary,
    StoredState,
)
from soundtouch_watchdog.composition import build_testing
from soundtouch_watchdog.domain.account_repair import (
    AccountRepairRecord,
    AccountRepairs,
    LatchReason,
    RepairLatch,
    WrittenSlot,
)
from soundtouch_watchdog.domain.ahead_note import AheadNote, NotedTime
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.digest import VersionChange
from soundtouch_watchdog.domain.errors import (
    StateFileCorruptError,
    StateFileForeignOwnerError,
    StateFileMissingError,
    StateFileUnreadableError,
    StateLockNotHeldError,
    StateLockTimeoutError,
    StateUnreadableReason,
)
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.floor import MessageFloor
from soundtouch_watchdog.domain.notify import NotifierHealth, NotifierStreak
from soundtouch_watchdog.domain.readings import DeviceRef, Preset, RowVerdict, StoredRow
from soundtouch_watchdog.domain.repair_types import AccountView, RepairResult, SpeakerView, StationKey
from soundtouch_watchdog.domain.watch import AlertKey, Baseline, KeyState, WatchState
from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult

EPOCH = 1_790_519_120

PRESET_1 = Preset(1, "Station 1", "LOCAL_INTERNET_RADIO", "http://192.0.2.50/orion/1", "http://radio.example/one")
PRESET_2 = Preset(2, "Station 2", "LOCAL_INTERNET_RADIO", "http://192.0.2.50/orion/2", "")
SPEAKER_1 = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
HELD_REPAIR = ClockRepairRecord(
    at=1800,
    result=ClockRepairResult.HELD,
    clock_before=0,
    source="pool.ntp.example",
    clock_after=1801,
    detail="ntpd -q -p pool.ntp.example set the clock",
    reported=True,
)
ROW_1 = StoredRow(index=0, slot=1, verdict=RowVerdict.OK, location="http://192.0.2.50/orion/1", name="Station 1")
#: An account whose copy lost button 2: what every speaker of it reads, and since when.
ACCOUNT_VIEW = AccountView(
    NotedTime(1700),
    speakers={
        "F0F000000001": SpeakerView(presets=(PRESET_1, PRESET_2), stored=(ROW_1,), slot_since={2: NotedTime(1650)}),
        "F0F000000002": SpeakerView(presets=(PRESET_1, PRESET_2), stored=(ROW_1,), slot_since={2: NotedTime(1660)}),
    },
)
ACCOUNT_REPAIRS = AccountRepairs(
    records={
        "ACCOUNT-0001": AccountRepairRecord(
            at=1750,
            result=RepairResult.NOT_VERIFIED,
            target="F0F000000001",
            writes=(WrittenSlot(slot=2, station=StationKey(compares_as="/orion/2", name="Station 2")),),
            before={"F0F000000001": (PRESET_1, PRESET_2), "F0F000000002": (PRESET_1,)},
            after={"F0F000000001": (PRESET_1, PRESET_2)},
            pending_verify=("F0F000000002",),
            detail="Speaker 2 not verified",
        ),
        "ACCOUNT-0002": AccountRepairRecord(
            at=1500,
            result=RepairResult.DRY_RUN,
            target="F0F000000003",
            writes=(),
            before={},
            after={},
            pending_verify=(),
            detail="would adopt button 4",
        ),
    },
    views={"ACCOUNT-0001": ACCOUNT_VIEW},
    latch=RepairLatch(since=1760, reason=LatchReason.SPREAD, detail="Speaker 2 lost button 1"),
)
UNREAD_REPAIR = ClockRepairRecord(
    at=1860,
    result=ClockRepairResult.IN_PROGRESS,
    clock_before=None,
    source=None,
    clock_after=None,
    detail="",
    reported=False,
)


def _rich_state() -> StoredState:
    """A state with a key in every shape a restart must keep."""
    never_alerted = KeyState(
        streak=2, first_seen_at=0, last_seen_at=600, subject_name="Speaker 1", detail="button(s) 3 missing"
    )
    alerted = KeyState(
        streak=19,
        first_seen_at=100,
        last_seen_at=1900,
        subject_name="Speaker 2",
        detail="did not answer",
        alerted=True,
        last_alert_at=1800,
    )
    held = KeyState(
        streak=3,
        first_seen_at=10,
        last_seen_at=30,
        subject_name="AfterTouch service",
        detail="refused",
        accept_may_fix=True,
        confirm_at=330,
    )
    cleared = KeyState(
        streak=0,
        first_seen_at=5,
        last_seen_at=50,
        subject_name="Speaker 1",
        detail="account binding lost",
        alerted=True,
        last_alert_at=0,
        cleared_at=60,
    )
    owed = KeyState(
        streak=0,
        first_seen_at=70,
        last_seen_at=80,
        subject_name="Speaker 2",
        detail="lost a preset",
        cleared_at=90,
        due_at=80,
    )
    keys = {
        AlertKey(FindingKind.SHORT, "F0F000000001"): never_alerted,
        AlertKey(FindingKind.UNREACHABLE, "F0F000000002"): alerted,
        AlertKey(FindingKind.SERVICE_DOWN, "service"): held,
        AlertKey(FindingKind.FELL_OFF, "F0F000000001"): cleared,
        AlertKey(FindingKind.SHORT, "F0F000000002"): owed,
    }
    baseline = Baseline(device=SPEAKER_1, account="ACCOUNT-0001", presets=(PRESET_1, PRESET_2), taken_at=1200)
    watch = WatchState(
        keys=keys,
        baselines={"F0F000000001": baseline},
        last_seen={"F0F000000001": (PRESET_1, PRESET_2), "192.0.2.12": ()},
        last_pass_at=1900,
    )
    return StoredState(
        watch=watch,
        service_version="0.137.1",
        version_change=VersionChange("0.136.0", "0.137.1", 900),
        failing_passes=FailingPasses(consecutive=2, since=1500, reported=1500),
        corrupt_notice=CorruptNotice(moved_to=Path("/state/state.json.corrupt-1700"), found_at=1700),
        db_corrupt_notice=CorruptNotice(moved_to=Path("/state/watchdog.sqlite.corrupt-1750"), found_at=1750),
        settings_corrupt_notice=CorruptNotice(moved_to=Path("/state/settings.json.corrupt-1760"), found_at=1760),
        first_pass_summary=FirstPassSummary(due_since=1200),
        notifier_health=NotifierHealth(
            streaks={"ntfy": NotifierStreak(failures=2, last_reason="the ntfy server answered HTTP 503")}
        ),
        clock_repairs={"F0F000000001": HELD_REPAIR},
        message_floors={
            "email": MessageFloor(last_sent_at=1600).holding("[home] soundtouch-watchdog: started", at=1700),
            "ntfy": MessageFloor(last_sent_at=1900),
        },
        start_floors={"email": MessageFloor(last_sent_at=1650).holding("[home] soundtouch-watchdog: started", at=1710)},
        account_repairs=ACCOUNT_REPAIRS,
        wifi_reported_day=date(2026, 12, 4),
    )


def _store(tmp_path: Path, *, create: bool = True) -> FileStateStore:
    return FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=create)


def _created(tmp_path: Path) -> FileStateStore:
    store = _store(tmp_path)
    with store.lock():
        store.load()
    return store


# --- round trip ---------------------------------------------------------------------------------


def test_a_state_in_every_shape_saves_and_loads_equal(tmp_path: Path) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(_rich_state())
        loaded = store.load()
    assert loaded == _rich_state()


def test_a_fresh_store_holds_the_state_of_a_watchdog_that_never_ran(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        loaded = store.load()
    assert loaded == StoredState.fresh()
    assert loaded.watch == WatchState.empty()
    assert loaded.service_version is None
    assert loaded.failing_passes == FailingPasses(consecutive=0, since=None, reported=None)
    assert loaded.corrupt_notice is None
    assert loaded.first_pass_summary == FirstPassSummary(due_since=None, delivered=False)
    assert loaded.notifier_health == NotifierHealth.empty()


def test_the_file_is_schema_v1_with_enums_by_value_and_never_alerted_as_null(tmp_path: Path) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(_rich_state())
    document = pydantic_core.from_json(store.path.read_bytes())
    assert document["schema_version"] == 1
    kinds = [key["kind"] for key in document["keys"]]
    assert kinds == sorted(kinds)
    assert "short" in kinds
    short = next(key for key in document["keys"] if key["kind"] == "short")
    assert short["last_alert_at"] is None
    assert short["first_seen_at"] == 0
    assert document["version_change"] == {"old": "0.136.0", "new": "0.137.1", "at": 900}
    assert document["failing_passes"] == {"consecutive": 2, "since": 1500, "reported": 1500}
    assert document["corrupt_notice"] == {"moved_to": str(Path("/state/state.json.corrupt-1700")), "found_at": 1700}
    assert document["first_pass_summary"] == {"due_since": 1200, "delivered": False}
    assert document["notifier_health"] == {"ntfy": {"failures": 2, "last_reason": "the ntfy server answered HTTP 503"}}
    assert "FindingKind" not in store.path.read_text(encoding="utf-8")


def test_a_service_version_never_read_is_null_on_disk(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.load()
    assert pydantic_core.from_json(store.path.read_bytes())["service_version"] is None


def test_a_file_without_the_fields_that_carry_a_default_loads_with_those_defaults(tmp_path: Path) -> None:
    # The rule for growing schema v1: a new field carries a default, so a file written before it
    # still loads instead of being moved aside as corrupt (and last-known-good lost with it).
    store = _created(tmp_path)
    defaulted = {
        "failing_passes",
        "corrupt_notice",
        "first_pass_summary",
        "notifier_health",
        "clock_repairs",
        "account_repairs",
    }
    older = {k: v for k, v in _valid_document().items() if k not in defaulted}
    store.path.write_bytes(pydantic_core.to_json(older))
    with store.lock():
        loaded = store.load()
    assert loaded == StoredState.fresh()
    assert not list(store.path.parent.glob("state.json.corrupt-*"))


# --- clock repair records -----------------------------------------------------------------------


def _clock_repair_document(result: str) -> dict[str, typing.Any]:
    return {
        "at": 1800,
        "result": result,
        "clock_before": 0,
        "source": "pool.ntp.example",
        "clock_after": 1801,
        "detail": "ntpd -q -p pool.ntp.example set the clock",
        "reported": True,
    }


_FLOOR = MessageFloor(last_sent_at=1600)


@pytest.mark.parametrize(
    ("field", "state"),
    [
        ("clock_repairs", replace(StoredState.fresh(), clock_repairs={"ntfy": HELD_REPAIR, "email": HELD_REPAIR})),
        ("message_floors", replace(StoredState.fresh(), message_floors={"ntfy": _FLOOR, "email": _FLOOR})),
        ("start_floors", replace(StoredState.fresh(), start_floors={"ntfy": _FLOOR, "email": _FLOOR})),
    ],
    ids=["clock_repairs", "message_floors", "start_floors"],
)
def test_each_keyed_table_is_saved_in_key_order_whatever_order_it_was_built_in(
    tmp_path: Path, field: str, state: StoredState
) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(state)
    assert list(pydantic_core.from_json(store.path.read_bytes())[field]) == ["email", "ntfy"]


def test_clock_repair_records_survive_a_round_trip_with_the_result_stored_by_value(tmp_path: Path) -> None:
    store = _created(tmp_path)
    state = replace(StoredState.fresh(), clock_repairs={"F0F000000002": UNREAD_REPAIR, "F0F000000001": HELD_REPAIR})
    with store.lock():
        store.save(state)
        loaded = store.load()
    assert loaded == state
    assert dict(loaded.clock_repairs) == {"F0F000000001": HELD_REPAIR, "F0F000000002": UNREAD_REPAIR}
    document = pydantic_core.from_json(store.path.read_bytes())
    assert list(document["clock_repairs"]) == ["F0F000000001", "F0F000000002"]
    held = {**_clock_repair_document("held"), "fix": None, "not_connected_reported_at": None}
    assert document["clock_repairs"]["F0F000000001"] == held
    assert document["clock_repairs"]["F0F000000002"]["result"] == "in-progress"
    assert document["clock_repairs"]["F0F000000002"]["clock_before"] is None


def test_a_clock_repair_record_s_fix_survives_a_round_trip(tmp_path: Path) -> None:
    store = _created(tmp_path)
    fix = "the speaker's ssh host key changed; if it was reset, run: ssh-keygen -R 192.0.2.11 -f /var/known_hosts"
    state = replace(StoredState.fresh(), clock_repairs={"F0F000000001": replace(HELD_REPAIR, fix=fix)})
    with store.lock():
        store.save(state)
        loaded = store.load()
    assert loaded == state
    assert loaded.clock_repairs["F0F000000001"].fix == fix
    assert pydantic_core.from_json(store.path.read_bytes())["clock_repairs"]["F0F000000001"]["fix"] == fix


def test_a_clock_repair_record_written_without_a_fix_loads_with_none(tmp_path: Path) -> None:
    store = _created(tmp_path)
    document = _clock_repair_document("held")
    assert "fix" not in document
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "clock_repairs": {"F0F000000001": document}}))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert loaded.clock_repairs["F0F000000001"] == HELD_REPAIR
    assert loaded.clock_repairs["F0F000000001"].fix is None


def test_when_a_not_connected_report_last_went_out_survives_a_round_trip(tmp_path: Path) -> None:
    store = _created(tmp_path)
    quiet = replace(HELD_REPAIR, result=ClockRepairResult.NOT_CONNECTED, not_connected_reported_at=1200)
    state = replace(StoredState.fresh(), clock_repairs={"F0F000000001": quiet})
    with store.lock():
        store.save(state)
        loaded = store.load()
    assert loaded.clock_repairs["F0F000000001"].not_connected_reported_at == 1200
    assert (
        pydantic_core.from_json(store.path.read_bytes())["clock_repairs"]["F0F000000001"]["not_connected_reported_at"]
        == 1200
    )


def test_a_clock_repair_record_written_without_a_report_time_loads_with_none(tmp_path: Path) -> None:
    store = _created(tmp_path)
    document = _clock_repair_document("not-connected")
    assert "not_connected_reported_at" not in document
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "clock_repairs": {"F0F000000001": document}}))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert loaded.clock_repairs["F0F000000001"].not_connected_reported_at is None


def test_the_state_keeps_its_own_copy_of_the_clock_repairs() -> None:
    records = {"F0F000000001": HELD_REPAIR}
    state = replace(StoredState.fresh(), clock_repairs=records)
    records["F0F000000002"] = UNREAD_REPAIR
    assert dict(state.clock_repairs) == {"F0F000000001": HELD_REPAIR}
    writable = typing.cast("dict[str, ClockRepairRecord]", state.clock_repairs)
    with pytest.raises(TypeError):
        writable["F0F000000002"] = UNREAD_REPAIR


def test_a_clock_repair_record_with_an_unknown_result_is_corrupt(tmp_path: Path) -> None:
    # Both halves in one test on the same builder: the known result loads (so the field exists
    # and the record itself is valid), and only the unknown one makes the file corrupt.
    known = _created(tmp_path / "known")
    known.path.write_bytes(
        pydantic_core.to_json({**_valid_document(), "clock_repairs": {"F0F000000001": _clock_repair_document("held")}})
    )
    with known.lock():
        loaded = known.load()
    assert _moved_aside(known) == []
    assert loaded.clock_repairs["F0F000000001"] == HELD_REPAIR

    for result in ("no-such-result", "HELD"):
        unknown = _created(tmp_path / result)
        raw = pydantic_core.to_json(
            {**_valid_document(), "clock_repairs": {"F0F000000001": _clock_repair_document(result)}}
        )
        unknown.path.write_bytes(raw)
        with unknown.lock():
            refused = unknown.load()
        moved = unknown.path.with_name(f"state.json.corrupt-{EPOCH}")
        assert refused == StoredState.fresh(corrupt_notice=CorruptNotice(moved_to=moved, found_at=EPOCH)), result
        assert moved.read_bytes() == raw


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"reported": 1}, id="reported-as-a-number"),
        pytest.param({"at": "1800"}, id="start-as-text"),
        pytest.param({"fix": 1}, id="fix-as-a-number"),
        pytest.param({"surplus": None}, id="a-field-it-never-writes"),
    ],
)
def test_a_clock_repair_record_the_watchdog_never_writes_is_corrupt(
    tmp_path: Path, changed: dict[str, typing.Any]
) -> None:
    # Every field is strict, not only the result: a value of another type is not read as this one.
    store = _created(tmp_path)
    record = {**_clock_repair_document("held"), **changed}
    raw = pydantic_core.to_json({**_valid_document(), "clock_repairs": {"F0F000000001": record}})
    store.path.write_bytes(raw)
    with store.lock():
        refused = store.load()
    moved = store.path.with_name(f"state.json.corrupt-{EPOCH}")
    assert refused == StoredState.fresh(corrupt_notice=CorruptNotice(moved_to=moved, found_at=EPOCH))
    assert moved.read_bytes() == raw


# --- atomic write -------------------------------------------------------------------------------


def test_a_crash_between_write_and_replace_keeps_the_old_file_and_leaves_no_temp_file(tmp_path: Path) -> None:
    good = _created(tmp_path)
    with good.lock():
        good.save(_rich_state())
    before = good.path.read_bytes()

    def crash(_source: str | os.PathLike[str], _target: str | os.PathLike[str]) -> None:
        raise OSError("disk pulled")

    crashing = FileStateStore(good.path, clock=FixedClock(EPOCH), create=False, seams=StoreSeams(replace=crash))
    with crashing.lock(), pytest.raises(OSError, match="disk pulled"):
        crashing.save(StoredState.fresh())
    assert good.path.read_bytes() == before
    # The lock file is left out: filelock keeps it after a release.
    assert sorted({p.name for p in good.path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]


def _leftover_temporary(directory: Path) -> Path:
    # What a hard exit between mkstemp and the replace leaves: the store's own temp file name.
    handle, name = tempfile.mkstemp(dir=directory, prefix=".state.json.", suffix=".tmp")
    os.close(handle)
    return Path(name)


def test_a_temp_file_left_by_a_hard_exit_is_swept_on_the_next_load(tmp_path: Path) -> None:
    store = _created(tmp_path)
    leftover = _leftover_temporary(store.path.parent)
    with store.lock():
        store.load()
    assert not leftover.exists()


@pytest.mark.parametrize(
    "name", [".state.json.keep", ".state.json.tmp", ".state.json.ab.tmp.bak", "other.tmp", "state.json.corrupt-1"]
)
def test_the_sweep_leaves_every_file_that_is_not_the_store_s_own_temp_file(tmp_path: Path, name: str) -> None:
    store = _created(tmp_path)
    bystander = store.path.parent / name
    bystander.write_bytes(b"keep me")
    with store.lock():
        store.load()
    assert bystander.read_bytes() == b"keep me"


# --- account repairs ------------------------------------------------------------------------------


def test_an_account_repair_record_survives_a_reload_with_everything_it_keeps(tmp_path: Path) -> None:
    # A later pass judges a pending speaker, and an owed report is rebuilt, from the record alone.
    store = _created(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=ACCOUNT_REPAIRS))
    with store.lock():
        assert store.load().account_repairs.records == ACCOUNT_REPAIRS.records


def test_a_written_slot_is_saved_under_what_its_location_compares_as(tmp_path: Path) -> None:
    # The key names what the field holds: the location's comparison key, which is the decoded
    # stream only when the location decodes to one. Named "stream", a reader would build it from
    # a write's decoded stream, and every judged repair of an undecodable location would miss.
    store = _created(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=ACCOUNT_REPAIRS))
    records = pydantic_core.from_json(store.path.read_bytes())["account_repairs"]["records"]
    assert records["ACCOUNT-0001"]["writes"] == [{"slot": 2, "name": "Station 2", "compares_as": "/orion/2"}]


def test_an_account_view_survives_a_reload_with_its_times_unchanged(tmp_path: Path) -> None:
    # The quiet period and each slot's hold are measured from these times; a reload that moved
    # them would make a repair wait again or act early.
    store = _created(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=ACCOUNT_REPAIRS))
    with store.lock():
        view = store.load().account_repairs.views["ACCOUNT-0001"]
    assert view.quiet_since == 1700
    assert {device_id: view.slot_since(device_id) for device_id in view.speakers} == {
        "F0F000000001": {2: 1650},
        "F0F000000002": {2: 1660},
    }
    assert view == ACCOUNT_VIEW


#: Every key the build before account repair writes, and nothing else. That build reads the file
#: with ``extra="forbid"``, so one more key sets the whole file aside as corrupt on a rollback:
#: baselines, alert keys and floors lost, open alerts fired again.
_PREVIOUS_BUILD_KEYS = frozenset(
    {
        "schema_version",
        "last_pass_at",
        "service_version",
        "version_change",
        "keys",
        "baselines",
        "last_seen",
        "failing_passes",
        "corrupt_notice",
        "first_pass_summary",
        "notifier_health",
        "clock_repairs",
        "message_floors",
    }
)


@pytest.mark.parametrize(
    "state",
    # No damaged database or settings file waits and no Wi-Fi report was settled: their keys are written only then.
    [
        StoredState.fresh(),
        replace(
            _rich_state(),
            account_repairs=AccountRepairs.empty(),
            db_corrupt_notice=None,
            settings_corrupt_notice=None,
            start_floors={},
            wifi_reported_day=None,
        ),
    ],
    ids=["fresh", "every-other-shape"],
)
def test_a_state_without_account_repairs_saves_only_the_keys_the_previous_build_reads(
    tmp_path: Path, state: StoredState
) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(state)
    assert set(pydantic_core.from_json(store.path.read_bytes())) == _PREVIOUS_BUILD_KEYS


def _saved_clock_repair(store: FileStateStore, record: ClockRepairRecord) -> dict[str, object]:
    with store.lock():
        store.save(replace(StoredState.fresh(), clock_repairs={"F0F000000001": record}))
    return pydantic_core.from_json(store.path.read_bytes())["clock_repairs"]["F0F000000001"]


def test_a_clock_repair_not_dated_ahead_is_saved_with_only_the_keys_the_previous_build_reads(tmp_path: Path) -> None:
    store = _created(tmp_path)
    saved = _saved_clock_repair(store, HELD_REPAIR)
    assert set(saved) == {
        "at",
        "result",
        "clock_before",
        "source",
        "clock_after",
        "detail",
        "reported",
        "fix",
        "not_connected_reported_at",
    }
    # Such a file, which the previous build writes too, loads with nothing noted.
    with store.lock():
        assert store.load().clock_repairs["F0F000000001"] == HELD_REPAIR
    assert _moved_aside(store) == []


def test_a_clock_repair_dated_ahead_keeps_its_note(tmp_path: Path) -> None:
    store = _created(tmp_path)
    noted = replace(HELD_REPAIR, ahead=AheadNote(since=1700, seen_at=1750))
    assert _saved_clock_repair(store, noted)["ahead"] == {"since": 1700, "seen_at": 1750}
    with store.lock():
        assert store.load().clock_repairs["F0F000000001"] == noted


def _saved_repairs(store: FileStateStore, repairs: AccountRepairs) -> dict[str, dict[str, dict[str, object]]]:
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=repairs))
    return pydantic_core.from_json(store.path.read_bytes())["account_repairs"]


def _saved_slots(saved: dict[str, dict[str, dict[str, object]]]) -> list[dict[str, object]]:
    return TypeAdapter(list[dict[str, object]]).validate_python(saved["views"]["ACCOUNT-0001"]["slot_since"])


_PRESSED = WedgeRecord(
    at=1700, name="Speaker 1", account="ACCOUNT-0001", result=WedgeResult.PRESSED, after=AfterPress.STANDBY
)
_WITH_WEDGE = replace(ACCOUNT_REPAIRS, wedges={"F0F000000001": _PRESSED})
#: What a repair, a view and a press hold beside each other in the file.
_NOTED_PARTS = {"records": "ACCOUNT-0001", "views": "ACCOUNT-0001", "wedges": "F0F000000001"}


def test_repairs_not_dated_ahead_are_saved_without_the_key_the_previous_build_refuses(tmp_path: Path) -> None:
    store = _created(tmp_path)
    saved = _saved_repairs(store, _WITH_WEDGE)
    assert {part for part, name in _NOTED_PARTS.items() if "ahead" in saved[part][name]} == set()
    assert [set(entry) for entry in _saved_slots(saved)] == [{"device_id", "slot", "since"}] * 2
    # Such a file, which the previous build writes too, loads with nothing noted.
    with store.lock():
        assert store.load().account_repairs == _WITH_WEDGE
    assert _moved_aside(store) == []


def test_repairs_dated_ahead_keep_their_notes(tmp_path: Path) -> None:
    store = _created(tmp_path)
    noted = _WITH_WEDGE.with_times_ahead_noted(now=100).with_times_ahead_noted(now=150)
    saved = _saved_repairs(store, noted)
    for part, name in _NOTED_PARTS.items():
        assert saved[part][name]["ahead"] == {"since": 100, "seen_at": 150}
    assert [entry["ahead"] for entry in _saved_slots(saved)] == [{"since": 100, "seen_at": 150}] * 2
    with store.lock():
        assert store.load().account_repairs == noted


@pytest.mark.parametrize(
    ("now", "view_noted", "slots_noted"),
    # The view's own time is 1700, its two slot times 1650 and 1660.
    [(1680, True, [False, False]), (1655, True, [False, True])],
    ids=["the view's time", "the view's time and one slot's"],
)
def test_each_time_of_a_view_is_saved_with_its_own_note(
    tmp_path: Path, now: int, view_noted: bool, slots_noted: list[bool]
) -> None:
    store = _created(tmp_path)
    noted = ACCOUNT_REPAIRS.with_times_ahead_noted(now=now)
    saved = _saved_repairs(store, noted)
    assert ("ahead" in saved["views"]["ACCOUNT-0001"]) is view_noted
    assert ["ahead" in entry for entry in _saved_slots(saved)] == slots_noted
    with store.lock():
        assert store.load().account_repairs == noted


def test_a_note_beside_one_repair_leaves_the_other_s_keys_alone(tmp_path: Path) -> None:
    # ACCOUNT-0002's repair started at 1500, ACCOUNT-0001's at 1750: only the later lies ahead of 1600.
    saved = _saved_repairs(_created(tmp_path), ACCOUNT_REPAIRS.with_times_ahead_noted(now=1600))
    assert {name for name, record in saved["records"].items() if "ahead" in record} == {"ACCOUNT-0001"}


#: Account repair states that each hold one thing, and so must be written.
_ONE_PIECE = {
    "latch": AccountRepairs(records={}, views={}, latch=ACCOUNT_REPAIRS.latch),
    "view": AccountRepairs(records={}, views=ACCOUNT_REPAIRS.views),
    "record": AccountRepairs(records=ACCOUNT_REPAIRS.records, views={}),
}


@pytest.mark.parametrize("repairs", list(_ONE_PIECE.values()), ids=list(_ONE_PIECE))
def test_an_account_repair_state_holding_anything_is_saved_and_read_back(
    tmp_path: Path, repairs: AccountRepairs
) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(replace(StoredState.fresh(), account_repairs=repairs))
    assert set(pydantic_core.from_json(store.path.read_bytes())) == _PREVIOUS_BUILD_KEYS | {"account_repairs"}
    with store.lock():
        assert store.load().account_repairs == repairs


@pytest.mark.parametrize("stored", [None, {}], ids=["no-key", "empty-object"])
def test_a_file_without_account_repairs_loads_empty_and_saves_back_without_the_key(
    tmp_path: Path, stored: dict[str, typing.Any] | None
) -> None:
    # The empty object is what a save that always wrote the key left behind: it must not stay.
    store = _created(tmp_path)
    document = _valid_document() if stored is None else {**_valid_document(), "account_repairs": stored}
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
        store.save(loaded)
    assert loaded.account_repairs == AccountRepairs.empty()
    assert "account_repairs" not in pydantic_core.from_json(store.path.read_bytes())


@pytest.mark.parametrize(
    ("kind", "expected"),
    [(LatchingFileStateStore, AccountRepairs.replaced(at=EPOCH)), (FileStateStore, AccountRepairs.empty())],
)
def test_a_replaced_state_starts_latched_when_repair_is_enabled(
    tmp_path: Path, kind: type[FileStateStore], expected: AccountRepairs
) -> None:
    store = kind(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        store.load()
    store.path.write_bytes(b"{ not json")
    with store.lock():
        replaced = store.load()
    assert replaced.account_repairs == expected
    assert replaced.corrupt_notice is not None


def test_a_missing_file_starts_unlatched_whatever_the_setting(tmp_path: Path) -> None:
    # A file that never existed held nothing that could be lost: there is nothing to latch for.
    store = LatchingFileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        assert store.load().account_repairs == AccountRepairs.empty()


def test_the_opener_latches_a_replaced_state_only_while_account_repair_is_on(tmp_path: Path) -> None:
    state = StateSettings(directory=str(tmp_path / "state"))
    settings = WatchdogSettings(state=state)
    # Built through validation, as loading would: account repair on needs the speaker-facing URL
    # and a pass deadline that covers a repair phase.
    repair = RepairSettings(enabled=True, speaker_service_url="http://192.0.2.10:8000")
    on = WatchdogSettings(state=state, repair=repair, intervals=Intervals(pass_deadline_s=346))
    for current, latched in ((settings, False), (on, True)):
        store = state_store_opener(clock=FixedClock(EPOCH))(current, create=True)
        with store.lock():
            store.load()
        store.path.write_bytes(b"{ not json")
        with store.lock():
            assert (store.load().account_repairs.latch is not None) is latched


_PRESET_DOC = {"slot": 1, "name": "S1", "source": "LOCAL_INTERNET_RADIO", "location": "/x", "stream": "s"}
_ROW_DOC = {"index": 0, "slot": 1, "verdict": "ok", "location": "/x", "name": "S1"}
_RECORD_DOC: dict[str, typing.Any] = {
    "at": 1750,
    "result": "not-verified",
    "target": "D1",
    "writes": [{"slot": 1, "name": "S1", "compares_as": "s"}],
    "before": {"D1": [_PRESET_DOC], "D2": [_PRESET_DOC]},
    "after": {"D1": [_PRESET_DOC]},
    "pending_verify": ["D2"],
    "detail": "D2 not verified",
}
_VIEW_DOC: dict[str, typing.Any] = {
    "at": 1700,
    "presets": {"D1": [_PRESET_DOC]},
    "stored": {"D1": [_ROW_DOC]},
    "slot_since": [{"device_id": "D1", "slot": 2, "since": 1650}],
}
#: Each a valid record or view with ONE thing the watchdog never writes.
_NEVER_WRITTEN: dict[str, dict[str, typing.Any]] = {
    "unknown-result": {"records": {"A": {**_RECORD_DOC, "result": "fixed-by-magic"}}},
    "refused-recorded": {"records": {"A": {**_RECORD_DOC, "result": "refused"}}},
    "pending-twice": {"records": {"A": {**_RECORD_DOC, "pending_verify": ["D2", "D2"]}}},
    "pending-without-before": {"records": {"A": {**_RECORD_DOC, "pending_verify": ["D3"]}}},
    "record-without-target": {"records": {"A": {k: v for k, v in _RECORD_DOC.items() if k != "target"}}},
    "presets-and-rows-apart": {"views": {"A": {**_VIEW_DOC, "stored": {"D2": [_ROW_DOC]}}}},
    "slot-time-twice": {"views": {"A": {**_VIEW_DOC, "slot_since": [_VIEW_DOC["slot_since"][0]] * 2}}},
    "pending-after-a-held-repair": {"records": {"A": {**_RECORD_DOC, "result": "held"}}},
    "writes-on-a-dry-run": {"records": {"A": {**_RECORD_DOC, "result": "dry-run", "pending_verify": []}}},
    "before-while-in-progress": {
        "records": {"A": {**_RECORD_DOC, "result": "in-progress", "pending_verify": [], "after": {}}}
    },
    "after-while-in-progress": {
        "records": {"A": {**_RECORD_DOC, "result": "in-progress", "pending_verify": [], "before": {}}}
    },
    "slot-time-of-a-stranger": {
        "views": {"A": {**_VIEW_DOC, "slot_since": [{"device_id": "D9", "slot": 2, "since": 1650}]}}
    },
    "alert-held-without-a-write": {"records": {"A": {**_RECORD_DOC, "writes": [], "holds_alert": True}}},
}


def test_the_account_repairs_the_corrupt_cases_start_from_load(tmp_path: Path) -> None:
    # The control: without the one change each case makes, the same record and view load.
    store = _created(tmp_path)
    valid = {"records": {"A": _RECORD_DOC}, "views": {"A": _VIEW_DOC}}
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "account_repairs": valid}))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert set(loaded.account_repairs.records) == {"A"}


@pytest.mark.parametrize(("looked", "looked_at"), [({}, None), ({"looked_at": 1820}, 1820)], ids=["without", "with"])
def test_a_record_written_before_looks_were_kept_loads_as_never_looked_at(
    tmp_path: Path, looked: dict[str, typing.Any], looked_at: int | None
) -> None:
    # Builds before the first look was saved wrote records without the key; they load as never
    # looked at, so the next regular pass judges them.
    store = _created(tmp_path)
    repairs = {"records": {"A": {**_RECORD_DOC, **looked}}}
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "account_repairs": repairs}))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert loaded.account_repairs.records["A"].looked_at == looked_at


@pytest.mark.parametrize(
    ("kept", "expected"),
    [({}, (False, False)), ({"reported": True, "holds_alert": True}, (True, True))],
    ids=["without", "with"],
)
def test_a_record_keeps_its_report_and_its_held_alert_and_loads_without_them_as_owed_and_holding_nothing(
    tmp_path: Path, kept: dict[str, typing.Any], expected: tuple[bool, bool]
) -> None:
    store = _created(tmp_path)
    repairs = {"records": {"A": {**_RECORD_DOC, **kept}}}
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "account_repairs": repairs}))
    with store.lock():
        loaded = store.load()
        store.save(loaded)
        again = store.load()
    record = again.account_repairs.records["A"]
    assert _moved_aside(store) == []
    assert (record.reported, record.holds_alert) == expected


@pytest.mark.parametrize("repairs", list(_NEVER_WRITTEN.values()), ids=list(_NEVER_WRITTEN))
def test_account_repairs_the_watchdog_never_writes_are_corrupt(tmp_path: Path, repairs: dict[str, typing.Any]) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), "account_repairs": repairs}))
    with store.lock():
        loaded = store.load()
    assert len(_moved_aside(store)) == 1
    assert loaded.corrupt_notice is not None


# --- corrupt file -------------------------------------------------------------------------------


def _valid_document() -> dict[str, typing.Any]:
    return {
        "schema_version": 1,
        "last_pass_at": None,
        "service_version": None,
        "version_change": None,
        "keys": [],
        "baselines": {},
        "last_seen": {},
        "failing_passes": {"consecutive": 0, "since": None, "reported": None},
        "corrupt_notice": None,
        "first_pass_summary": {"due_since": None, "delivered": False},
        "notifier_health": {},
        "clock_repairs": {},
    }


def _baseline_document(device_id: str) -> dict[str, typing.Any]:
    return {
        "device": {"ip": "192.0.2.11", "device_id": device_id, "name": "Speaker 1"},
        "account": "ACCOUNT-0001",
        "presets": [],
        "taken_at": 1200,
    }


_CORRUPT = {
    "garbage bytes": b"\x00\xff not json at all",
    "truncated json": b'{"schema_version": 1, "keys": [',
    "a NaN literal": b'{"schema_version": 1, "last_pass_at": NaN}',
    "wrong schema_version": pydantic_core.to_json({**_valid_document(), "schema_version": 2}),
    "a field fails validation": pydantic_core.to_json({**_valid_document(), "last_pass_at": "yesterday"}),
    "a field is missing": pydantic_core.to_json({k: v for k, v in _valid_document().items() if k != "keys"}),
    "an unknown kind": pydantic_core.to_json(
        {
            **_valid_document(),
            "keys": [
                {
                    "kind": "no-such-kind",
                    "subject": "service",
                    "streak": 1,
                    "first_seen_at": 0,
                    "last_seen_at": 0,
                    "subject_name": "AfterTouch service",
                    "detail": "refused",
                    "accept_may_fix": False,
                    "alerted": False,
                    "last_alert_at": None,
                    "confirm_at": None,
                    "cleared_at": None,
                }
            ],
        }
    ),
    "a baseline filed under another speaker": pydantic_core.to_json(
        {**_valid_document(), "baselines": {"F0F000000002": _baseline_document("F0F000000001")}}
    ),
    "a notifier streak of no failures": pydantic_core.to_json(
        {**_valid_document(), "notifier_health": {"ntfy": {"failures": 0, "last_reason": "timed out"}}}
    ),
    "a failing streak without its start": pydantic_core.to_json(
        {**_valid_document(), "failing_passes": {"consecutive": 2, "since": None, "reported": None}}
    ),
    "the start of a failing streak that is not failing": pydantic_core.to_json(
        {**_valid_document(), "failing_passes": {"consecutive": 0, "since": 1500, "reported": None}}
    ),
    "a negative failing count": pydantic_core.to_json(
        {**_valid_document(), "failing_passes": {"consecutive": -1, "since": 1500, "reported": None}}
    ),
    "a report mark written as a bool": pydantic_core.to_json(
        {**_valid_document(), "failing_passes": {"consecutive": 3, "since": 1500, "reported": True}}
    ),
}


def _moved_aside(store: FileStateStore) -> list[Path]:
    return sorted(store.path.parent.glob("state.json.corrupt-*"))


@pytest.mark.parametrize("raw", list(_CORRUPT.values()), ids=list(_CORRUPT))
def test_a_corrupt_file_is_moved_aside_once_and_reported_until_the_notice_is_cleared(
    tmp_path: Path, raw: bytes
) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(raw)
    with store.lock():
        first = store.load()
        second = store.load()
    moved = store.path.with_name(f"state.json.corrupt-{EPOCH}")
    notice = CorruptNotice(moved_to=moved, found_at=EPOCH)
    assert first == StoredState.fresh(corrupt_notice=notice)
    assert moved.read_bytes() == raw
    assert second == first
    assert _moved_aside(store) == [moved]


def test_a_second_corrupt_file_in_the_same_second_is_copied_beside_the_first_without_touching_it(
    tmp_path: Path,
) -> None:
    store = _created(tmp_path)
    first = store.path.with_name(f"state.json.corrupt-{EPOCH}")
    first.write_bytes(b"the first copy")
    store.path.write_bytes(b"{second")
    with store.lock():
        loaded = store.load()
    second = store.path.with_name(f"state.json.corrupt-{EPOCH}-1")
    assert loaded.corrupt_notice == CorruptNotice(moved_to=second, found_at=EPOCH)
    assert (first.read_bytes(), second.read_bytes()) == (b"the first copy", b"{second")


def test_a_copy_of_a_corrupt_file_that_could_not_be_written_whole_is_not_left_behind(tmp_path: Path) -> None:
    # A full disk fails the copy's write: no partial copy may stay beside the corrupt file, or
    # every pass would add one more (the state file still holds the bytes, so the next pass
    # copies them again).
    corrupt = b"{not json"
    full = [True]

    def fsync(descriptor: int) -> None:
        if full[0]:
            raise OSError(errno.ENOSPC, "No space left on device")
        os.fsync(descriptor)

    store = FileStateStore(
        tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True, seams=StoreSeams(fsync=fsync)
    )
    store.check_path()
    store.path.parent.mkdir()
    store.path.write_bytes(corrupt)
    for _ in range(2):
        with pytest.raises(OSError, match="No space left") as raised, store.lock():
            store.load()
        assert raised.value.errno == errno.ENOSPC
        assert _moved_aside(store) == []
        assert store.path.read_bytes() == corrupt
    full[0] = False
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice == CorruptNotice(
        moved_to=store.path.with_name(f"state.json.corrupt-{EPOCH}"), found_at=EPOCH
    )
    assert len(_moved_aside(store)) == 1


def test_a_failed_replace_reaches_the_caller_even_when_the_copy_cannot_be_removed(tmp_path: Path) -> None:
    # The cleanup of the copy runs on the way out of a failed replace; its own failure must not
    # take the place of the error that says what went wrong.
    def replace_on_a_full_disk(_temporary: str, path: Path) -> None:
        kept = path.with_name(f"state.json.corrupt-{EPOCH}")
        kept.unlink()
        kept.mkdir()  # an entry the cleanup cannot unlink
        (kept / "inside").write_bytes(b"")
        raise OSError(errno.ENOSPC, "No space left on device")

    store = FileStateStore(
        tmp_path / "state" / "state.json",
        clock=FixedClock(EPOCH),
        create=True,
        seams=StoreSeams(replace=replace_on_a_full_disk),
    )
    store.path.parent.mkdir()
    store.path.write_bytes(b"{not json")
    with pytest.raises(OSError) as raised, store.lock():
        store.load()
    assert raised.value.errno == errno.ENOSPC


def test_the_copy_of_a_corrupt_file_is_private(tmp_path: Path) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(b"{not json")
    with store.lock():
        store.load()
    assert stat.S_IMODE(store.path.with_name(f"state.json.corrupt-{EPOCH}").stat().st_mode) == 0o600


def test_a_corrupt_notice_outlives_the_store_that_found_it_until_it_is_cleared(tmp_path: Path) -> None:
    finder = _created(tmp_path)
    finder.path.write_bytes(b"garbage")
    with finder.lock():
        found = finder.load()
    notice = found.corrupt_notice
    assert notice is not None
    # A restart (exit 70 mid-pass), a pass whose notifiers all failed, or accept's store: each opens
    # the file afresh and must still find the notice, since nothing delivered it yet.
    restarted = FileStateStore(finder.path, clock=FixedClock(EPOCH + 600), create=True)
    with restarted.lock():
        assert restarted.load().corrupt_notice == notice
    accepting = FileStateStore(finder.path, clock=FixedClock(EPOCH + 700), create=False)
    with accepting.lock():
        assert accepting.load().corrupt_notice == notice
    with restarted.lock():
        restarted.save(restarted.load().notices_delivered(CorruptNotices(state_file=notice)))
    with accepting.lock():
        assert accepting.load().corrupt_notice is None


def test_clearing_the_notice_keeps_everything_else() -> None:
    rich = _rich_state()
    assert rich.corrupt_notice is not None
    cleared = rich.notices_delivered(CorruptNotices(state_file=rich.corrupt_notice))
    assert cleared.corrupt_notice is None
    assert cleared.watch == rich.watch
    assert cleared.failing_passes == rich.failing_passes


def test_only_the_notice_a_message_delivered_is_cleared() -> None:
    # Compare and clear by the whole notice: a newer corrupt file found between the delivery and its record
    # (a second corruption, moved aside under a new name) must still be reported.
    rich = _rich_state()
    delivered = CorruptNotice(moved_to=Path("/state/state.json.corrupt-1600"), found_at=1600)
    assert rich.corrupt_notice is not None
    assert rich.corrupt_notice.found_at != delivered.found_at
    assert rich.notices_delivered(CorruptNotices(state_file=delivered)) == rich
    fresh = StoredState.fresh()
    assert fresh.notices_delivered(CorruptNotices(state_file=delivered)) == fresh


def test_a_second_corruption_in_the_same_second_is_not_cleared_by_the_first_ones_delivery() -> None:
    # The store moves a second corrupt file found in the same second aside under a suffixed name:
    # same found_at, another file. Delivering the first notice must not clear the second.
    first = CorruptNotice(moved_to=Path("/state/state.json.corrupt-1600"), found_at=1600)
    second = CorruptNotice(moved_to=Path("/state/state.json.corrupt-1600-1"), found_at=1600)
    stored = StoredState.fresh(corrupt_notice=second)
    assert stored.notices_delivered(CorruptNotices(state_file=first)) == stored
    assert stored.notices_delivered(CorruptNotices(state_file=second)).corrupt_notice is None


# --- the first-pass summary: due until delivered, cleared only by the delivery of THAT summary --


def test_a_delivered_first_pass_summary_is_cleared_and_everything_else_kept() -> None:
    due = _rich_state()
    cleared = due.first_pass_summary_delivered(due_since=1200)
    assert cleared.first_pass_summary == FirstPassSummary(due_since=1200, delivered=True)
    assert not cleared.first_pass_summary.due
    assert cleared.watch == due.watch
    assert (cleared.failing_passes, cleared.corrupt_notice) == (due.failing_passes, due.corrupt_notice)


def test_the_delivery_of_another_summary_does_not_clear_the_one_due_now() -> None:
    # A corrupt file restarted the watchdog after the older summary went out: its record must not
    # settle the summary the fresh state owes.
    due = _rich_state()
    assert due.first_pass_summary.due
    assert due.first_pass_summary_delivered(due_since=60) == due


def test_a_summary_not_yet_due_is_not_cleared_by_a_delivery_record() -> None:
    fresh = StoredState.fresh()
    assert not fresh.first_pass_summary.due
    assert fresh.first_pass_summary_delivered(due_since=1200) == fresh


def test_a_valid_document_is_not_corrupt(tmp_path: Path) -> None:
    # The control for the corrupt cases: the same builder, unbroken, loads without a move.
    store = _created(tmp_path)
    store.path.write_bytes(pydantic_core.to_json(_valid_document()))
    with store.lock():
        loaded = store.load()
    assert loaded == StoredState.fresh()
    assert _moved_aside(store) == []


def test_a_baseline_filed_under_its_own_speaker_is_not_corrupt(tmp_path: Path) -> None:
    # The control for the misfiled baseline: the same builder under the right device id loads.
    store = _created(tmp_path)
    document = {**_valid_document(), "baselines": {"F0F000000001": _baseline_document("F0F000000001")}}
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice is None
    assert set(loaded.watch.baselines) == {"F0F000000001"}


def test_a_notifier_streak_on_disk_loads_as_the_health(tmp_path: Path) -> None:
    # The control for the zero-failure case: the same record with one failure loads.
    store = _created(tmp_path)
    document = {**_valid_document(), "notifier_health": {"ntfy": {"failures": 1, "last_reason": "timed out"}}}
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert loaded.notifier_health == NotifierHealth(streaks={"ntfy": NotifierStreak(1, "timed out")})


def test_a_document_naming_one_key_twice_is_corrupt(tmp_path: Path) -> None:
    store = _created(tmp_path)
    with store.lock():
        store.save(replace(_rich_state(), corrupt_notice=None))
    document = pydantic_core.from_json(store.path.read_bytes())
    document["keys"].append(document["keys"][0])
    store.path.write_bytes(pydantic_core.to_json(document))
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice is not None


def test_a_second_corruption_in_the_same_second_keeps_the_first_copy(tmp_path: Path) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(b"first")
    with store.lock():
        first = store.load().corrupt_notice
    store.path.write_bytes(b"second")
    with store.lock():
        second = store.load().corrupt_notice
    assert first is not None
    assert second is not None
    assert first.moved_to != second.moved_to
    assert (first.moved_to.read_bytes(), second.moved_to.read_bytes()) == (b"first", b"second")


def test_a_store_that_may_not_create_refuses_a_corrupt_file_and_leaves_it_for_serve(tmp_path: Path) -> None:
    # Moving aside and starting over writes a new state: serve's job alone (decision 6), so an
    # accept run as another user cannot replace the file serve reads. serve reports it next pass.
    store = _created(tmp_path)
    store.path.write_bytes(b"garbage")
    accepting = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    with accepting.lock(), pytest.raises(StateFileCorruptError) as refused:
        accepting.load()
    assert refused.value.path == store.path
    assert str(store.path) in str(refused.value)
    assert store.path.read_bytes() == b"garbage"
    assert sorted({p.name for p in store.path.parent.iterdir()} - {"state.json.lock"}) == ["state.json"]


# --- only serve creates -------------------------------------------------------------------------


def test_a_store_that_may_not_create_refuses_a_missing_file_before_it_makes_the_lock_file(tmp_path: Path) -> None:
    # A lock file made by a refused command would be the refused user's: made by root under
    # sudo, serve could no longer open it.
    directory = tmp_path / "state"
    directory.mkdir()
    store = FileStateStore(directory / "state.json", clock=FixedClock(EPOCH), create=False)
    with pytest.raises(StateFileMissingError) as refused, store.lock():
        pass
    assert str(directory / "state.json") in str(refused.value)
    assert refused.value.path == directory / "state.json"
    assert list(directory.iterdir()) == []


def test_a_store_that_may_not_create_refuses_a_state_file_another_user_owns_before_it_locks(tmp_path: Path) -> None:
    # Run as root (sudo), a save would swap in a root-owned 0o600 file and the lock file would
    # be made root's too: serve, running as its own user, could read neither.
    store = _created(tmp_path)
    store.lock_path.unlink()
    before = store.path.read_bytes()
    uid, name = own_user()
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False, user=uid + 1)
    with pytest.raises(StateFileForeignOwnerError) as refused, another.lock():
        pass
    assert refused.value.path == store.path
    assert refused.value.owner == name
    assert str(store.path) in str(refused.value)
    assert f"owned by {name}" in str(refused.value)
    assert not store.lock_path.exists()
    assert store.path.read_bytes() == before


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not search: POSIX modes, and root searches any directory",
)
def test_a_store_that_may_not_create_refuses_a_state_file_it_may_not_reach_before_it_locks(tmp_path: Path) -> None:
    # serve's private 0o700 directory, met by another user (the owner's login user): even the
    # stat() that checks the owner is refused, which is a user to fix, never an internal error.
    store = _created(tmp_path)
    store.lock_path.unlink()
    directory = store.path.parent
    before = store.path.read_bytes()
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    directory.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError) as refused, another.lock():
            pass
    finally:
        directory.chmod(0o700)
    assert refused.value.path == store.path
    assert str(store.path) in str(refused.value)
    assert "run it as the user serve runs as" in str(refused.value)
    assert sorted(p.name for p in directory.iterdir()) == ["state.json"]
    assert store.path.read_bytes() == before


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a file this user may not read: POSIX modes, and root reads any file",
)
def test_a_store_that_may_not_create_refuses_its_own_file_it_may_not_read_before_it_locks(tmp_path: Path) -> None:
    # The directory is searchable and the file is this user's, so stat() and the owner check pass:
    # only the file's mode refuses, and that must stop the store before it makes a lock file.
    store = _created(tmp_path)
    store.lock_path.unlink()
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    store.path.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError) as refused, another.lock():
            pass
    finally:
        store.path.chmod(0o600)
    assert refused.value.reason is StateUnreadableReason.DENIED
    assert refused.value.path == store.path
    assert sorted(p.name for p in store.path.parent.iterdir()) == ["state.json"]


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a file this user may not read: POSIX modes, and root reads any file",
)
def test_a_store_that_may_not_create_refuses_a_file_that_became_unreadable_after_it_locked(tmp_path: Path) -> None:
    store = _created(tmp_path)
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    try:
        with pytest.raises(StateFileUnreadableError) as refused, another.lock():
            store.path.chmod(0o000)
            another.load()
    finally:
        store.path.chmod(0o600)
    assert refused.value.reason is StateUnreadableReason.DENIED


def _name_refused(path: Path) -> os.stat_result:
    # What stat raises on a file system that refuses a character in a name (vfat, a network share).
    raise OSError(errno.EINVAL, "Invalid argument", str(path))


def test_a_store_that_may_not_create_refuses_a_name_the_system_refuses_before_it_locks(tmp_path: Path) -> None:
    store = _created(tmp_path)
    store.lock_path.unlink(missing_ok=True)
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False, seams=StoreSeams(stat=_name_refused))
    with pytest.raises(StateFileUnreadableError) as refused, another.lock():
        pass
    assert refused.value.reason is StateUnreadableReason.INVALID_NAME
    assert str(refused.value) == (
        f"the state file {store.path} has a name this system refuses (a control character, or a character "
        "its file system does not allow): point the [watchdog.state] directory at a plain path"
    )
    assert sorted(p.name for p in store.path.parent.iterdir()) == ["state.json"]


def test_a_nul_in_the_state_path_is_a_name_the_system_refuses(tmp_path: Path) -> None:
    # Python refuses it itself (ValueError) on every platform, before the system is asked.
    store = FileStateStore(tmp_path / "st\x00ate" / "state.json", clock=FixedClock(EPOCH), create=False)
    with pytest.raises(StateFileUnreadableError) as refused, store.lock():
        pass
    assert refused.value.reason is StateUnreadableReason.INVALID_NAME
    assert not list(tmp_path.iterdir())


def test_serves_store_refuses_a_directory_at_the_state_path_before_it_locks(tmp_path: Path) -> None:
    path = tmp_path / "state" / "state.json"
    path.mkdir(parents=True)
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.DIRECTORY
    with pytest.raises(StateFileUnreadableError), store.lock():
        pass
    assert sorted(p.name for p in path.parent.iterdir()) == ["state.json"]


def test_checking_serves_store_path_lets_a_missing_file_be_and_touches_nothing(tmp_path: Path) -> None:
    FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True).check_path()
    assert not list(tmp_path.iterdir())


def test_checking_another_stores_path_refuses_what_its_lock_refuses(tmp_path: Path) -> None:
    store = FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=False)
    with pytest.raises(StateFileMissingError):
        store.check_path()
    assert not list(tmp_path.iterdir())


def test_any_other_failure_to_look_at_the_state_file_is_raised_as_it_is(tmp_path: Path) -> None:
    def disk_gone(path: Path) -> os.stat_result:
        raise OSError(errno.EIO, "Input/output error", str(path))

    store = _created(tmp_path)
    another = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False, seams=StoreSeams(stat=disk_gone))
    with pytest.raises(OSError, match="Input/output error") as raised, another.lock():
        pass
    assert type(raised.value) is OSError


@pytest.mark.skipif(
    runs_as_root(),
    reason="needs a file another user owns: POSIX /etc/passwd is root's, unless the suite runs as root",
)
def test_a_real_file_root_owns_is_refused_as_another_users_naming_root() -> None:
    # No injected user: the process's own effective user against a file root owns.
    store = FileStateStore(Path("/etc/passwd"), clock=FixedClock(EPOCH), create=False)
    with pytest.raises(StateFileForeignOwnerError) as refused, store.lock():
        pass
    assert refused.value.owner == "root"


def test_a_store_with_no_lock_file_present_still_takes_a_real_lock_on_a_read(tmp_path: Path) -> None:
    # load() has no lock-free path (snapshot() is the store's one lock-free reader): a caller
    # loading with no lock file yet present takes the lock exactly like a caller that saves, and
    # leaves the lock file as any holder does.
    store = _created(tmp_path)
    with store.lock():
        store.save(_rich_state())
    store.lock_path.unlink(missing_ok=True)
    reading = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    with reading.lock():
        assert try_lock_from_another_thread(store.lock_path) == "timed out"
        assert reading.load() == _rich_state()
    # Kept after the release: filelock's own rule, the same for every holder.
    assert store.lock_path.exists()
    with pytest.raises(StateLockNotHeldError):
        reading.load()


def test_a_store_with_no_lock_file_present_still_waits_for_a_lock_file_someone_holds(tmp_path: Path) -> None:
    store = _created(tmp_path)
    reading = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    other = FileLock(store.lock_path, fallback_to_soft=False)
    with other.acquire(timeout=0), pytest.raises(StateLockTimeoutError), reading.lock(timeout_s=0):
        pass
    with reading.lock():
        assert reading.load() == StoredState.fresh()


def test_a_store_that_may_not_create_refuses_a_missing_directory_before_locking(tmp_path: Path) -> None:
    store = _store(tmp_path, create=False)
    with pytest.raises(StateFileMissingError) as refused, store.lock():
        pass
    assert str(store.path) in str(refused.value)
    assert not store.path.parent.exists()


def test_the_serve_store_creates_the_directory_and_the_file(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.load()
    assert store.path.is_file()
    assert pydantic_core.from_json(store.path.read_bytes())["schema_version"] == 1


def test_a_created_directory_is_private_and_so_is_every_file_in_it(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with store.lock():
        store.load()
        store.save(_rich_state())
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.lock_path.stat().st_mode) == 0o600


def test_an_existing_directory_keeps_the_mode_its_owner_gave_it(tmp_path: Path) -> None:
    # A systemd StateDirectory= comes with its own mode; the store only sets one on a directory it made.
    directory = tmp_path / "state"
    directory.mkdir(mode=0o750)
    directory.chmod(0o750)
    store = FileStateStore(directory / "state.json", clock=FixedClock(EPOCH), create=True)
    with store.lock():
        store.load()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o750


def test_a_save_by_a_store_that_may_not_create_leaves_a_private_file_owned_by_the_saver(tmp_path: Path) -> None:
    store = _created(tmp_path)
    store.path.chmod(0o644)
    accepting = FileStateStore(store.path, clock=FixedClock(EPOCH), create=False)
    with accepting.lock():
        accepting.save(_rich_state())
    probe = tmp_path / "probe"
    probe.touch()
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.path.stat().st_uid == probe.stat().st_uid


# --- lock ---------------------------------------------------------------------------------------


def test_the_lock_is_the_lock_sibling_and_excludes_another_holder_until_released(tmp_path: Path) -> None:
    store = _created(tmp_path)
    assert store.lock_path == store.path.with_name("state.json.lock")
    with store.lock():
        assert try_lock_from_another_thread(store.lock_path) == "timed out"
    assert try_lock_from_another_thread(store.lock_path) == "acquired"


def test_a_lock_that_cannot_be_had_in_time_says_so_naming_the_lock(tmp_path: Path) -> None:
    store = _created(tmp_path)
    waited: list[Path] = []
    holder = FileLock(store.lock_path, fallback_to_soft=False)
    with holder, pytest.raises(StateLockTimeoutError) as refused, store.lock(timeout_s=0.1, on_wait=waited.append):
        pass
    assert waited == [store.lock_path]
    assert str(store.lock_path) in str(refused.value)


def test_a_bounded_wait_with_nobody_listening_still_times_out(tmp_path: Path) -> None:
    store = _created(tmp_path)
    holder = FileLock(store.lock_path, fallback_to_soft=False)
    with holder, pytest.raises(StateLockTimeoutError), store.lock(timeout_s=0.1):
        pass


def test_a_free_lock_is_taken_without_waiting(tmp_path: Path) -> None:
    store = _created(tmp_path)
    waited: list[Path] = []
    with store.lock(timeout_s=0.1, on_wait=waited.append):
        pass
    assert waited == []


def test_a_waiter_gets_the_lock_once_the_holder_lets_go(tmp_path: Path) -> None:
    store = _created(tmp_path)
    # Not thread-local: the timer thread releases what this thread took.
    holder = FileLock(store.lock_path, fallback_to_soft=False, thread_local=False)
    holder.acquire()
    release_after_wait = threading.Timer(0.2, holder.release)

    def on_wait(_lock: Path) -> None:
        release_after_wait.start()

    with store.lock(timeout_s=10, on_wait=on_wait):
        entered = True
    release_after_wait.join()
    assert entered


def test_the_state_is_never_read_outside_the_lock(tmp_path: Path) -> None:
    store = _created(tmp_path)
    with pytest.raises(StateLockNotHeldError):
        store.load()


def test_the_state_is_never_written_outside_the_lock(tmp_path: Path) -> None:
    store = _created(tmp_path)
    with pytest.raises(StateLockNotHeldError):
        store.save(StoredState.fresh())


# --- secrets and wiring -------------------------------------------------------------------------


def test_no_setting_and_no_secret_reaches_the_state_file(tmp_path: Path) -> None:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        admin=AdminCredentials(username="admin", password=SecretStr("PW-SENTINEL-4711")),
        heartbeat=HeartbeatSettings(secret_url=SecretStr("https://ping.example/TOKEN-SENTINEL-0815")),
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    store = state_store_opener(clock=FixedClock(EPOCH))(settings, create=True)
    with store.lock():
        store.load()
        store.save(_rich_state())
    text = store.path.read_text(encoding="utf-8")
    assert "SENTINEL" not in text
    assert "192.0.2.10" not in text


def _annotations_of(model: type[BaseModel]) -> list[object]:
    found: list[object] = []
    pending: list[object] = [field.annotation for field in model.model_fields.values()]
    while pending:
        annotation = pending.pop()
        found.append(annotation)
        pending.extend(typing.get_args(annotation))
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            pending.extend(field.annotation for field in annotation.model_fields.values())
    return found


def test_the_schema_has_no_place_for_a_secret() -> None:
    annotations = _annotations_of(StateDocument)
    # The control: the walk reaches a type that only a nested model (a key) declares.
    assert FindingKind in annotations
    assert SecretStr not in annotations
    assert WatchdogSettings not in annotations


def test_the_composition_root_opens_the_store_at_the_configured_state_file(tmp_path: Path) -> None:
    settings = WatchdogSettings(state=StateSettings(directory=str(tmp_path / "state")))
    store = build_testing(now=EPOCH).open_state_store(settings, create=False)
    assert store.path == state_file(settings.state)
    assert not store.path.parent.exists()


# --- a state path that can never exist, or that the system cannot follow ------------------------


@pytest.mark.parametrize("create", [True, False], ids=["serve", "other"])
@pytest.mark.parametrize("depth", [1, 2], ids=["parent", "grandparent"])
def test_a_file_where_a_directory_of_the_state_path_belongs_is_refused_as_never_existing(
    tmp_path: Path, create: bool, depth: int
) -> None:
    # serve's store would otherwise read it as missing and fail every pass on mkdir; the others
    # would say "only serve creates it", which serve never can.
    blocker = tmp_path / "state"
    blocker.write_bytes(b"not a directory")
    path = blocker / "state.json" if depth == 1 else blocker / "inner" / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=create)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.NOT_A_DIRECTORY
    assert "can never exist" in str(refused.value)
    with pytest.raises(StateFileUnreadableError), store.lock():
        pass
    assert blocker.read_bytes() == b"not a directory"


@pytest.mark.parametrize("create", [True, False], ids=["serve", "other"])
def test_a_state_path_with_a_name_over_the_system_s_limit_is_refused(tmp_path: Path, create: bool) -> None:
    path = tmp_path / ("a" * 300) / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=create)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.NAME_TOO_LONG
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("create", [True, False], ids=["serve", "other"])
def test_a_state_path_through_a_loop_of_symbolic_links_is_refused(tmp_path: Path, create: bool) -> None:
    (tmp_path / "loop1").symlink_to(tmp_path / "loop2", target_is_directory=True)
    (tmp_path / "loop2").symlink_to(tmp_path / "loop1", target_is_directory=True)
    store = FileStateStore(tmp_path / "loop1" / "state.json", clock=FixedClock(EPOCH), create=create)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.LINK_LOOP


@pytest.mark.parametrize("create", [True, False], ids=["serve", "other"])
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("a" * 256, id="256-bytes"),
        # 128 two-byte characters are 256 bytes of UTF-8, the unit NAME_MAX is counted in.
        pytest.param("\u00e9" * 128, id="256-bytes-of-utf8"),
    ],
)
def test_a_name_over_the_limit_behind_a_missing_directory_is_refused(tmp_path: Path, create: bool, name: str) -> None:
    # The lookup stops at the missing directory and says "not found"; the long name behind it is
    # what mkdir would refuse, so it is refused here before anything is made.
    path = tmp_path / "missing" / name / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=create)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.NAME_TOO_LONG
    assert not list(tmp_path.iterdir())


def test_a_name_at_the_limit_behind_a_missing_directory_stays_missing(tmp_path: Path) -> None:
    path = tmp_path / "missing" / ("a" * 255) / "state.json"
    FileStateStore(path, clock=FixedClock(EPOCH), create=True).check_path()
    with pytest.raises(StateFileMissingError):
        FileStateStore(path, clock=FixedClock(EPOCH), create=False).check_path()


@pytest.mark.parametrize("create", [True, False], ids=["serve", "other"])
def test_a_dangling_symlink_where_a_directory_of_the_state_path_belongs_is_refused(
    tmp_path: Path, create: bool
) -> None:
    # `check_path` refuses it before `serve`'s own store would meet it again at `mkdir` (as a bare
    # `FileExistsError`, too late to refuse cleanly), and names the link: it is no loop.
    link = tmp_path / "gone"
    link.symlink_to(tmp_path / "nowhere")
    store = FileStateStore(link / "state.json", clock=FixedClock(EPOCH), create=create)
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.DANGLING_LINK
    assert refused.value.where == link
    assert f"{link} on its path is a symbolic link that leads nowhere" in str(refused.value)
    assert "loop" not in str(refused.value)


def test_the_instance_lock_refuses_a_dangling_symlink_where_the_state_directory_belongs(tmp_path: Path) -> None:
    # Before the fix this reached `mkdir`'s bare FileExistsError (errno 17) as the process's exit
    # code: nothing about it said a state path was refused.
    link = tmp_path / "gone"
    link.symlink_to(tmp_path / "nowhere")
    path = link / "state.json"
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.DANGLING_LINK
    assert refused.value.where == link
    assert str(refused.value) == (
        f"the state file {path} cannot be reached: {link} on its path is a symbolic link that leads nowhere: "
        "point the link at a directory, remove it, or point the [watchdog.state] directory at a plain path"
    )


#: A directory this user may not write: POSIX modes, which root writes past.
UNWRITABLE_BY_MODE = pytest.mark.skipif(
    runs_as_root(),
    reason="needs a directory this user may not write into, and root writes past any mode",
)


def _serve_refused_to_set_up(path: Path, *, user: int | None = None) -> StateFileUnreadableError:
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path, user=user):
        pass
    assert refused.value.path == path
    # Each of these is serve's own user meeting the system's refusal: never the read denial,
    # whose remedy (another user, sudo) does not apply.
    assert "may not read" not in str(refused.value)
    return refused.value


@UNWRITABLE_BY_MODE
def test_the_instance_lock_refuses_an_unwritable_parent_of_a_missing_state_directory(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o500)
    path = parent / "state" / "state.json"
    try:
        refused = _serve_refused_to_set_up(path)
    finally:
        parent.chmod(0o700)
    assert (refused.reason, refused.where) == (StateUnreadableReason.NOT_WRITABLE, parent)
    assert f"may not write to {parent} (permission denied)" in str(refused)
    assert not (parent / "state").exists()


@UNWRITABLE_BY_MODE
def test_the_instance_lock_refuses_a_state_directory_it_may_not_write_to(tmp_path: Path) -> None:
    directory = tmp_path / "state"
    directory.mkdir(mode=0o500)
    try:
        refused = _serve_refused_to_set_up(directory / "state.json")
    finally:
        directory.chmod(0o700)
    assert (refused.reason, refused.where) == (StateUnreadableReason.NOT_WRITABLE, directory)
    assert list(directory.iterdir()) == []


@pytest.mark.skipif(runs_as_root(), reason="root writes past any mode")
def test_the_instance_lock_refuses_its_own_lock_file_it_may_not_write(tmp_path: Path) -> None:
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    lock = directory / "state.json.serve.lock"
    lock.touch(mode=0o400)
    refused = _serve_refused_to_set_up(directory / "state.json")
    assert (refused.reason, refused.where) == (StateUnreadableReason.NOT_WRITABLE, lock)
    assert f"may not write to {lock}" in str(refused)


@pytest.mark.skipif(
    runs_as_root(),
    reason="root writes past any mode",
)
def test_the_instance_lock_refuses_a_lock_file_another_user_left_and_names_that_user(tmp_path: Path) -> None:
    # serve run once through sudo leaves a root-owned 0o600 lock file serve's own user can never
    # open again. The user this process runs as is passed as another id, so the lock file this
    # test made reads as someone else's.
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    lock = directory / "state.json.serve.lock"
    lock.touch(mode=0o000)
    uid, name = own_user()
    refused = _serve_refused_to_set_up(directory / "state.json", user=uid + 1)
    assert (refused.reason, refused.where) == (StateUnreadableReason.LOCK_FOREIGN_OWNER, lock)
    assert f"the lock file {lock} of the state file" in str(refused)
    assert f"is owned by {name}" in str(refused)
    assert "remove it" in str(refused)


# --- an unenterable directory on the path, met looking before anything is touched ----------------


def test_a_create_store_maps_an_unenterable_ancestor_to_not_enterable(tmp_path: Path) -> None:
    # A pure-function proof with a fabricated stat seam: no real permission bit, no root, runs on
    # every platform. `blocked` stats cleanly itself (only its own parent's search permission is
    # needed for that); anything looked at *inside* it is refused, exactly as a real 0o700
    # directory owned by another user behaves.
    blocked = tmp_path / "blocked"
    path = blocked / "state" / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        # `blocked` itself stats fine (only its own parent's search permission is needed for
        # that, like a real 0o700 directory); only a LOOK INSIDE it is refused.
        if target != blocked and blocked in target.parents:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.NOT_ENTERABLE
    assert refused.value.where == blocked
    assert str(refused.value) == (
        f"the state file {path} cannot be set up: the user running this command may not enter {blocked} "
        "(permission denied): start serve as the user it is installed to run as, never through sudo, "
        "or point the [watchdog.state] directory at a directory that user can enter"
    )
    assert "may not write" not in str(refused.value)
    assert "may not read" not in str(refused.value)


def test_a_create_store_maps_an_unenterable_state_directory_to_not_enterable_with_the_sudo_clause(
    tmp_path: Path,
) -> None:
    # The nearest ancestor that refuses entry IS the configured state directory itself here
    # (install-service's own layout: a private 0o700 directory left behind by a run through sudo),
    # so the extra remedy applies, unlike the ancestor case above.
    state_dir = tmp_path / "state"
    path = state_dir / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        if target == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE
    assert refused.value.where == state_dir
    assert str(refused.value) == (
        f"the state file {path} cannot be set up: the user running this command may not enter {state_dir} "
        "(permission denied): start serve as the user it is installed to run as, never through sudo, "
        "or point the [watchdog.state] directory at a directory that user can enter; if it was left "
        "behind by a run through sudo, give it back to that user"
    )
    assert "may not write" not in str(refused.value)
    assert "may not read" not in str(refused.value)


@UNWRITABLE_BY_MODE
def test_a_create_store_names_the_real_unenterable_directory_before_making_anything(tmp_path: Path) -> None:
    # A 0o000 directory owned by this test's own user gives the same EACCES a root-owned 0o700
    # directory would, with no root needed to make it.
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o000)
    path = parent / "state" / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    try:
        with pytest.raises(StateFileUnreadableError) as refused:
            store.check_path()
    finally:
        parent.chmod(0o700)
    assert refused.value.reason is StateUnreadableReason.NOT_ENTERABLE
    assert refused.value.where == parent
    assert str(refused.value) == (
        f"the state file {path} cannot be set up: the user running this command may not enter {parent} "
        "(permission denied): start serve as the user it is installed to run as, never through sudo, "
        "or point the [watchdog.state] directory at a directory that user can enter"
    )
    assert "may not write" not in str(refused.value)
    assert "may not read" not in str(refused.value)
    assert not (parent / "state").exists()


@UNWRITABLE_BY_MODE
@pytest.mark.parametrize(
    "configured",
    [
        pytest.param("slink", id="the-configured-directory-is-the-link"),
        pytest.param("slink/state", id="a-link-above-the-configured-directory"),
        pytest.param("hop1/state", id="a-chain-of-relative-links"),
    ],
)
def test_a_create_store_names_the_unenterable_directory_behind_a_link_on_the_path(
    tmp_path: Path, configured: str
) -> None:
    # The link itself stats only as far as its target's parent lets it, so the last part of the
    # configured path that stats cleanly is the directory holding the link, which this user can
    # enter: naming it would send the owner to fix the wrong directory.
    blocked = tmp_path / "blocked"
    (blocked / "inner").mkdir(parents=True)
    (tmp_path / "slink").symlink_to(blocked / "inner")
    (tmp_path / "hop1").symlink_to("hop2")
    (tmp_path / "hop2").symlink_to("blocked/inner")
    path = tmp_path / configured / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    # Named by its real path once a link was followed.
    expected = Path(os.path.realpath(blocked))
    blocked.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError) as refused:
            store.check_path()
    finally:
        blocked.chmod(0o700)
    assert refused.value.reason is StateUnreadableReason.NOT_ENTERABLE
    assert refused.value.where == expected
    assert f"may not enter {expected} (permission denied)" in str(refused.value)


@UNWRITABLE_BY_MODE
def test_a_link_target_s_dotdot_is_named_from_where_the_link_really_lives(tmp_path: Path) -> None:
    # The system resolves a target's `..` from the directory the link really lives in, not from the
    # spelling that reached it: `a/../blocked` would read as the enterable `<d>/blocked`.
    (tmp_path / "x" / "y").mkdir(parents=True)
    real_blocked = tmp_path / "x" / "blocked"
    (real_blocked / "inner").mkdir(parents=True)
    (tmp_path / "blocked").mkdir()
    (tmp_path / "a").symlink_to(tmp_path / "x" / "y")
    (tmp_path / "x" / "y" / "slink").symlink_to("../blocked/inner")
    path = tmp_path / "a" / "slink" / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True)
    expected = Path(os.path.realpath(real_blocked))
    real_blocked.chmod(0o000)
    try:
        with pytest.raises(StateFileUnreadableError) as refused:
            store.check_path()
    finally:
        real_blocked.chmod(0o700)
    assert refused.value.where == expected


@UNWRITABLE_BY_MODE
def test_a_read_only_caller_keeps_the_read_denial_for_the_same_unenterable_directory(tmp_path: Path) -> None:
    # check, self-check and accept never make the directory: the read denial, naming the state
    # file itself, is the one text that fits a caller who has no business creating anything here.
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o000)
    path = parent / "state" / "state.json"
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=False)
    try:
        with pytest.raises(StateFileUnreadableError) as refused:
            store.check_path()
    finally:
        parent.chmod(0o700)
    assert refused.value.reason is StateUnreadableReason.DENIED
    assert refused.value.where == path
    assert "run it as the user serve runs as, never through sudo" in str(refused.value)


def test_a_read_only_store_keeps_the_read_denial_for_a_fabricated_permission_error_with_no_skip(
    tmp_path: Path,
) -> None:
    # The real test above needs a directory this user may not enter, which skips as root; this
    # fabricates the same PermissionError through the stat seam, so the DENIED exit of
    # `_looked_at`'s read-only branch (`create=False`) runs as any user.
    path = tmp_path / "parent" / "state" / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        raise PermissionError(errno.EACCES, "Permission denied", str(target))

    store = FileStateStore(path, clock=FixedClock(EPOCH), create=False, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.DENIED
    assert refused.value.where == path
    assert str(refused.value) == (
        f"the user running this command may not read the state file {path} (permission denied): "
        "run it as the user serve runs as, never through sudo"
    )


def test_blocked_ancestor_falls_back_to_the_parent_once_the_race_it_names_has_closed(tmp_path: Path) -> None:
    # `_blocked_ancestor` is reached only once `_looked_at`'s own first stat is refused. This fakes
    # exactly that: the first call (on the state file itself) raises, and every call afterwards,
    # inside `_blocked_ancestor`'s own fresh walk, succeeds, so no part of that walk ever raises
    # and it runs all the way to its own fallback: the permission that first refused this lookup
    # was lifted before the walk ran.
    path = tmp_path / "state" / "state.json"
    calls = 0

    def fake_stat(target: Path) -> os.stat_result:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE
    assert refused.value.where == path.parent
    assert calls > 1
    # The fallback names the configured state directory itself, so the sudo-clause rendering
    # applies here too; the template is pinned by the two tests above, this one only needs `where`
    # to actually appear in the rendered message.
    assert str(path.parent) in str(refused.value)


def test_the_sudo_clause_renders_without_resolving_a_path_resolve_cannot_touch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `where` already equals `path.parent` lexically here, so `_same_directory`'s plain `==`
    # answers before it ever reaches `os.path.realpath` (never `Path.resolve()`, which on Python
    # 3.10-3.12 a symlink loop in the configured path makes raise RuntimeError). This makes every
    # `Path.resolve()` call raise, as that loop would, and proves the sudo-clause rendering still
    # appears: if the fix regressed to resolving, this test would see the RuntimeError instead of
    # StateFileUnreadableError.
    state_dir = tmp_path / "state"
    path = state_dir / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        if target == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    def resolve_raises(self: Path, *, strict: bool = False) -> Path:
        del self, strict
        raise RuntimeError("Symlink loop from a fabricated path")

    monkeypatch.setattr(Path, "resolve", resolve_raises)
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE
    assert refused.value.where == state_dir
    assert str(refused.value).endswith("if it was left behind by a run through sudo, give it back to that user")


def test_a_create_store_keeps_the_sudo_clause_when_the_configured_directory_is_spelled_with_dotdot(
    tmp_path: Path,
) -> None:
    # The configured directory is `<d>/state`, spelled `<d>/state/../state`: pathlib keeps the
    # literal `..`, so `_blocked_ancestor`'s component-by-component walk refuses the intermediate
    # step `<d>/state/..` (resolving it means entering `<d>/state`, the real blocked directory)
    # without ever stating `path.parent`'s own spelling. A lexical `where == path.parent` compare
    # alone would miss that both name the same directory and drop the sudo clause; this
    # name no actual permission bit, no root, runs on every platform.
    state_dir = tmp_path / "state"
    path = state_dir / ".." / "state" / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        if target != state_dir and state_dir in target.parents:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.STATE_DIRECTORY_NOT_ENTERABLE
    assert refused.value.where == state_dir
    assert str(refused.value).endswith("if it was left behind by a run through sudo, give it back to that user")


def test_a_create_store_drops_the_sudo_clause_once_realpath_itself_cannot_be_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `where` and `path.parent` differ lexically (the `..` spelling above), and
    # `os.path.realpath` itself is made to fail (a loop or a name the system refuses, fabricated
    # here through the seam realpath never needed before): `_same_directory` must fall back to the
    # lexical answer (no clause) rather than let the failure escape the exception's own constructor.
    state_dir = tmp_path / "state"
    path = state_dir / ".." / "state" / "state.json"

    def fake_stat(target: Path) -> os.stat_result:
        if target != state_dir and state_dir in target.parents:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    def realpath_raises(path_argument: object) -> str:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links", str(path_argument))

    monkeypatch.setattr(os.path, "realpath", realpath_raises)
    store = FileStateStore(path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat))
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.NOT_ENTERABLE
    assert refused.value.where == state_dir
    assert "if it was left behind by a run through sudo" not in str(refused.value)


def test_a_create_store_blames_the_state_files_own_link_not_the_configured_directory(tmp_path: Path) -> None:
    # The configured directory `state` can be entered; the state file's own name is a symbolic
    # link whose target lies behind a directory this user cannot enter. No ancestor on the
    # configured path is at fault, so the refusal must name the link, not `state`, and must not
    # offer the sudo clause meant for a directory serve's own install left behind.
    state_dir = tmp_path / "state"
    path = state_dir / "state.json"
    link_stat = os.lstat(_make_symlink(tmp_path))

    def fake_stat(target: Path) -> os.stat_result:
        if target == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(target))
        return tmp_path.stat()

    def fake_lstat(target: Path) -> os.stat_result:
        assert target == path
        return link_stat

    store = FileStateStore(
        path, clock=FixedClock(EPOCH), create=True, seams=StoreSeams(stat=fake_stat, lstat=fake_lstat)
    )
    with pytest.raises(StateFileUnreadableError) as refused:
        store.check_path()
    assert refused.value.reason is StateUnreadableReason.LINK_TARGET_NOT_ENTERABLE
    assert refused.value.where == path
    assert str(refused.value) == (
        f"the state file {path} is a symbolic link: the user running this command may not reach its "
        "target (permission denied): point the link, or the [watchdog.state] directory, at a place "
        "that user can reach"
    )
    assert "may not enter" not in str(refused.value)
    assert "if it was left behind by a run through sudo" not in str(refused.value)


def _make_symlink(tmp_path: Path) -> Path:
    """A real symbolic link beside ``tmp_path``, only for a valid ``lstat`` result to fabricate from."""
    link = tmp_path / "a-real-link"
    link.symlink_to(tmp_path)
    return link


# --- the instance lock's name/path and system refusals: every branch, in process, no skip -------

#: Lets a fabricated error name a part of the path other than the directory `serve_instance_lock`
#: itself asks for, so a test can tell "named by `exc.filename`" apart from "fell back to
#: `path.parent`" (both would otherwise equal the same directory).
_NAMED_ELSEWHERE = "named-elsewhere"


def _fabricate_mkdir_failure(monkeypatch: pytest.MonkeyPatch, state_dir: Path, exc: OSError) -> None:
    """Make ``Path.mkdir`` raise ``exc`` for ``state_dir`` and fail the test for any other call.

    ``_private_directory`` always calls ``mkdir`` with keywords on the one directory
    ``serve_instance_lock`` makes, so a fake that only knows that one call needs no real fallback
    (and so no dead branch to exempt from coverage).
    """

    def fake_mkdir(self: Path, *, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        del mode, parents, exist_ok
        if self != state_dir:
            pytest.fail(f"mkdir called for {self}, expected only {state_dir}")
        raise exc

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)


#: The exact text the production message template renders, keyed by reason: a duplicate of the
#: templates `errors.py` keeps private, so a test can pin the full message without reaching into
#: that module's internals. Holds only the reasons whose text has no platform- or user-dependent
#: part; one that does (the owner's rendered name) is asserted by its reason, its exact ``where``
#: and a fragment instead, where it is used.
_PINNED_MESSAGES: dict[StateUnreadableReason, str] = {
    StateUnreadableReason.READ_ONLY: (
        "the state file {path} cannot be set up: {where} is on a read-only file system: point the "
        "[watchdog.state] directory at a writable place, or mount that file system read-write"
    ),
    StateUnreadableReason.NAME_TOO_LONG: (
        "the state file {path} has a name longer than this system allows: point the [watchdog.state] "
        "directory at a shorter path"
    ),
    StateUnreadableReason.LINK_LOOP: (
        "the state file {path} cannot be reached: its path runs through a loop of symbolic links: fix the "
        "links, or point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.INVALID_NAME: (
        "the state file {path} has a name this system refuses (a control character, or a character its file "
        "system does not allow): point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.DANGLING_LINK: (
        "the state file {path} cannot be reached: {where} on its path is a symbolic link that leads nowhere: "
        "point the link at a directory, remove it, or point the [watchdog.state] directory at a plain path"
    ),
    StateUnreadableReason.NOT_WRITABLE: (
        "the state file {path} cannot be set up: the user running this command may not write to {where} "
        "(permission denied): give the user serve runs as write access there, or point the [watchdog.state] "
        "directory at a place it may write"
    ),
    StateUnreadableReason.SYSTEM_REFUSED: (
        "the state file {path} cannot be set up: the system refused {where} ({cause}): fix that, or point "
        "the [watchdog.state] directory elsewhere"
    ),
}


def _unreadable_message(reason: StateUnreadableReason, path: Path, where: Path, *, cause: str | None = None) -> str:
    """The exact text ``_PINNED_MESSAGES`` renders for ``reason``, formatted with ``path``, ``where`` and ``cause``.

    A reason with no entry fails with ``KeyError`` naming it, which the table's own lookup does on
    its own.
    """
    return _PINNED_MESSAGES[reason].format(path=path, where=where, cause=cause)


def _erofs_exc(state_dir: Path) -> OSError:
    return OSError(errno.EROFS, "Read-only file system", str(state_dir / _NAMED_ELSEWHERE))


def _enametoolong_exc(state_dir: Path) -> OSError:
    return OSError(errno.ENAMETOOLONG, "File name too long", str(state_dir / _NAMED_ELSEWHERE))


def _eloop_exc(state_dir: Path) -> OSError:
    return OSError(errno.ELOOP, "Too many levels of symbolic links", str(state_dir / _NAMED_ELSEWHERE))


def _einval_exc(state_dir: Path) -> OSError:
    return OSError(errno.EINVAL, "Invalid argument", str(state_dir / _NAMED_ELSEWHERE))


def _enospc_exc(state_dir: Path) -> OSError:
    return OSError(errno.ENOSPC, "No space left on device", str(state_dir / _NAMED_ELSEWHERE))


def _eio_no_filename_exc(state_dir: Path) -> OSError:
    # No third argument: `exc.filename` stays `None`, so the refusal falls back to naming the
    # directory `serve_instance_lock` itself tried to make.
    del state_dir
    return OSError(errno.EIO, "Input/output error")


@pytest.mark.parametrize(
    ("make_exc", "reason", "where_is_named_elsewhere", "cause"),
    [
        pytest.param(_erofs_exc, StateUnreadableReason.READ_ONLY, True, None, id="erofs"),
        pytest.param(_enametoolong_exc, StateUnreadableReason.NAME_TOO_LONG, True, None, id="enametoolong"),
        pytest.param(_eloop_exc, StateUnreadableReason.LINK_LOOP, True, None, id="eloop"),
        pytest.param(_einval_exc, StateUnreadableReason.INVALID_NAME, True, None, id="einval"),
        pytest.param(
            _enospc_exc,
            StateUnreadableReason.SYSTEM_REFUSED,
            True,
            "No space left on device",
            id="enospc-system-refused",
        ),
        pytest.param(
            _eio_no_filename_exc,
            StateUnreadableReason.SYSTEM_REFUSED,
            False,
            "Input/output error",
            id="eio-no-filename-falls-back-to-the-state-directory",
        ),
    ],
)
def test_the_instance_lock_maps_every_name_and_system_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    make_exc: Callable[[Path], OSError],
    reason: StateUnreadableReason,
    where_is_named_elsewhere: bool,
    cause: str | None,
) -> None:
    # A pure-function proof of `_instance_lock_refusal`, driven through the public
    # `serve_instance_lock`, with `Path.mkdir` fabricating the one error a real host gives only on
    # a read-only mount or a full disk. No unshare, no root, no skip: runs on every platform.
    path = tmp_path / "state" / "state.json"
    state_dir = path.parent
    exc = make_exc(state_dir)
    _fabricate_mkdir_failure(monkeypatch, state_dir, exc)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    where = state_dir / _NAMED_ELSEWHERE if where_is_named_elsewhere else state_dir
    assert refused.value.path == path
    assert refused.value.reason is reason
    assert refused.value.where == where
    assert str(refused.value) == _unreadable_message(reason, path, where, cause=cause)
    assert "may not read" not in str(refused.value)


def test_the_instance_lock_maps_an_error_with_no_strerror_to_system_refused_with_the_type_name_as_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cause fallback (`exc.strerror or type(exc).__name__`) is reached only when the system
    # gives neither a named errno nor a strerror; no real host failure has been found that does
    # that, so this fabricates it directly.
    path = tmp_path / "state" / "state.json"
    state_dir = path.parent
    exc = OSError("boom")
    assert exc.errno is None
    assert exc.strerror is None
    _fabricate_mkdir_failure(monkeypatch, state_dir, exc)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.SYSTEM_REFUSED
    assert refused.value.where == state_dir
    assert refused.value.cause == "OSError"
    assert str(refused.value) == _unreadable_message(
        StateUnreadableReason.SYSTEM_REFUSED, path, state_dir, cause="OSError"
    )


def test_the_instance_lock_maps_a_fabricated_file_exists_error_to_dangling_link_with_no_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real dangling-symlink instance-lock test above skips where links cannot be made; this fabricates the
    # same FileExistsError `mkdir` gives meeting the link itself, so that branch of
    # `_instance_lock_refusal` runs on every platform too, with no skip.
    path = tmp_path / "state" / "state.json"
    state_dir = path.parent
    named = state_dir / _NAMED_ELSEWHERE
    exc = FileExistsError(errno.EEXIST, "File exists", str(named))
    _fabricate_mkdir_failure(monkeypatch, state_dir, exc)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.DANGLING_LINK
    assert refused.value.where == named
    assert str(refused.value) == _unreadable_message(StateUnreadableReason.DANGLING_LINK, path, named)


def test_the_instance_lock_maps_a_permission_error_naming_nothing_there_to_not_writable_with_no_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # UNWRITABLE_BY_MODE below needs a real directory this user may not write into, which skips as
    # root; this fabricates the same PermissionError with a filename that does not exist, so
    # `_write_refused`'s "nothing there" branch runs as any user.
    path = tmp_path / "state" / "state.json"
    state_dir = path.parent
    missing = state_dir / "missing-entry"
    exc = PermissionError(errno.EACCES, "Permission denied", str(missing))
    _fabricate_mkdir_failure(monkeypatch, state_dir, exc)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.NOT_WRITABLE
    assert refused.value.where == missing.parent
    assert str(refused.value) == _unreadable_message(StateUnreadableReason.NOT_WRITABLE, path, missing.parent)
    assert "may not read" not in str(refused.value)


def test_the_instance_lock_maps_a_permission_error_naming_a_grandchild_entry_to_not_writable_with_no_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The sibling test above names an entry directly under the state directory, whose parent
    # equals `path.parent` itself, so it cannot tell `failed.parent` from `path.parent`. This names
    # one two levels below the state directory, so `where=failed.parent` and `where=path.parent`
    # name different directories, and only the former is correct.
    path = tmp_path / "state" / "state.json"
    state_dir = path.parent
    missing = state_dir / "up" / "gone"
    exc = PermissionError(errno.EACCES, "Permission denied", str(missing))
    _fabricate_mkdir_failure(monkeypatch, state_dir, exc)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.NOT_WRITABLE
    assert refused.value.where == missing.parent
    assert refused.value.where != path.parent
    assert str(refused.value) == _unreadable_message(StateUnreadableReason.NOT_WRITABLE, path, missing.parent)
    assert "may not read" not in str(refused.value)


def test_the_instance_lock_maps_a_permission_error_on_a_lock_file_it_owns_to_not_writable_with_no_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real lock-file test below is skipif(runs_as_root()); this fabricates the same
    # PermissionError `FileLock.acquire` raises for a lock file that exists and this user owns, so
    # the "found, same owner" branch of `_write_refused` runs on every platform and as any user.
    path = tmp_path / "state" / "state.json"
    path.parent.mkdir(parents=True)
    lock_path = path.with_name(f"{path.name}.serve.lock")
    lock_path.touch()

    def fake_acquire(self: FileLock, *, blocking: bool = True, timeout: float = -1) -> None:
        del self, blocking, timeout
        raise PermissionError(errno.EACCES, "Permission denied", str(lock_path))

    monkeypatch.setattr(FileLock, "acquire", fake_acquire)
    with pytest.raises(StateFileUnreadableError) as refused, serve_instance_lock(path):
        pass
    assert refused.value.path == path
    assert refused.value.reason is StateUnreadableReason.NOT_WRITABLE
    assert refused.value.where == lock_path
    assert str(refused.value) == _unreadable_message(StateUnreadableReason.NOT_WRITABLE, path, lock_path)
    assert "may not read" not in str(refused.value)


def _name_of(uid: int) -> str:
    # Mirrors `_user_name` exactly, so a no-skip test can pin the rendered owner name.
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f"uid {uid}"


def test_the_instance_lock_maps_a_permission_error_on_a_foreign_lock_file_with_no_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real foreign-owner test below skips as root; an explicit `user` the real owner cannot
    # equal reaches `_write_refused`'s mismatch branch as any user: -1 is never a real uid.
    path = tmp_path / "state" / "state.json"
    path.parent.mkdir(parents=True)
    lock_path = path.with_name(f"{path.name}.serve.lock")
    lock_path.touch()
    real_owner = _name_of(lock_path.stat().st_uid)

    def fake_acquire(self: FileLock, *, blocking: bool = True, timeout: float = -1) -> None:
        del self, blocking, timeout
        raise PermissionError(errno.EACCES, "Permission denied", str(lock_path))

    monkeypatch.setattr(FileLock, "acquire", fake_acquire)
    refused = _serve_refused_to_set_up(path, user=-1)
    assert refused.reason is StateUnreadableReason.LOCK_FOREIGN_OWNER
    assert refused.where == lock_path
    assert str(refused) == (
        f"the lock file {lock_path} of the state file {path} is owned by {real_owner}, not by the user running "
        "this command, which cannot open it: remove it (it holds no state), and run every command as the user "
        "serve runs as, never through sudo"
    )


def test_a_file_written_before_the_floor_existed_loads_with_every_floor_open(tmp_path: Path) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(pydantic_core.to_json(_valid_document()))
    with store.lock():
        loaded = store.load()
    assert _moved_aside(store) == []
    assert dict(loaded.message_floors) == {}


def test_start_floors_are_saved_under_their_own_key_and_read_back(tmp_path: Path) -> None:
    store = _created(tmp_path)
    floors = {"email": MessageFloor(last_sent_at=1600).holding("[home] soundtouch-watchdog: started", at=1700)}
    with store.lock():
        store.save(replace(StoredState.fresh(), start_floors=floors))
    assert set(pydantic_core.from_json(store.path.read_bytes())) == _PREVIOUS_BUILD_KEYS | {"start_floors"}
    with store.lock():
        assert dict(store.load().start_floors) == floors


def test_a_file_without_start_floors_loads_with_every_start_floor_open_and_saves_back_without_the_key(
    tmp_path: Path,
) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(pydantic_core.to_json(_valid_document()))
    with store.lock():
        loaded = store.load()
        store.save(loaded)
    assert _moved_aside(store) == []
    assert dict(loaded.start_floors) == {}
    assert "start_floors" not in pydantic_core.from_json(store.path.read_bytes())


@pytest.mark.parametrize("key", ["message_floors", "start_floors"])
@pytest.mark.parametrize(
    "floor",
    [
        {"held_count": 0, "held": [{"at": 60, "subject": "started"}], "last_held_at": 60},
        {"held_count": 1, "held": [], "last_held_at": None},
        {"held_count": 0, "held": [], "last_held_at": 60},
        {"held_count": -1},
    ],
)
def test_a_floor_whose_count_disagrees_with_its_names_is_corrupt(
    tmp_path: Path, floor: dict[str, object], key: str
) -> None:
    store = _created(tmp_path)
    store.path.write_bytes(pydantic_core.to_json({**_valid_document(), key: {"email": floor}}))
    with store.lock():
        loaded = store.load()
    assert loaded.corrupt_notice is not None
