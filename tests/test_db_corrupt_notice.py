"""The state's slot for a damaged Wi-Fi sample database: kept until delivered, and absent from the file while empty.

A build before this one reads ``state.json`` with every unknown key refused, so the key must not be
written while the slot is empty: a rollback would otherwise set the whole state aside as corrupt.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import CorruptNotice, CorruptNotices, StoredState

pytestmark = pytest.mark.os_agnostic

EPOCH = 1_800_000_000
NOTICE = CorruptNotice(moved_to=Path("/state/watchdog.sqlite.corrupt-1800000000"), found_at=EPOCH)


def _store(tmp_path: Path) -> FileStateStore:
    return FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)


def _saved(tmp_path: Path, state: StoredState) -> dict[str, object]:
    store = _store(tmp_path)
    with store.lock():
        store.load()
        store.save(state)
    return json.loads(store.path.read_text(encoding="utf-8"))


def test_an_empty_slot_writes_no_key(tmp_path: Path) -> None:
    owed_elsewhere = dataclasses.replace(StoredState.fresh(), corrupt_notice=NOTICE)
    saved = _saved(tmp_path, owed_elsewhere)
    assert "db_corrupt_notice" not in saved
    assert "corrupt_notice" in saved


def test_a_waiting_notice_is_written_under_its_own_key_and_loads_back(tmp_path: Path) -> None:
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=NOTICE)
    saved = _saved(tmp_path, waiting)
    assert saved["db_corrupt_notice"] == {"moved_to": str(NOTICE.moved_to), "found_at": EPOCH}
    store = _store(tmp_path)
    with store.lock():
        assert store.load() == waiting


def test_a_delivered_notice_is_cleared_and_its_key_leaves_the_file(tmp_path: Path) -> None:
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=NOTICE)
    delivered = waiting.notices_delivered(CorruptNotices(database=NOTICE))
    assert delivered.db_corrupt_notice is None
    assert "db_corrupt_notice" not in _saved(tmp_path, delivered)


def test_only_the_notice_that_was_delivered_is_cleared() -> None:
    newer = dataclasses.replace(NOTICE, found_at=EPOCH + 1)
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=newer)
    assert waiting.notices_delivered(CorruptNotices(database=NOTICE)) == waiting


def test_the_state_files_own_notice_is_not_cleared_by_the_databases() -> None:
    both = dataclasses.replace(StoredState.fresh(), corrupt_notice=NOTICE, db_corrupt_notice=NOTICE)
    assert both.notices_delivered(CorruptNotices(database=NOTICE)).corrupt_notice == NOTICE
    assert both.notices_delivered(CorruptNotices(state_file=NOTICE)).db_corrupt_notice == NOTICE


@pytest.mark.os_agnostic
def test_a_delivered_settings_notice_clears_itself_and_no_newer_one() -> None:
    newer = dataclasses.replace(NOTICE, found_at=NOTICE.found_at + 1)
    waiting = dataclasses.replace(StoredState.fresh(), settings_corrupt_notice=newer)
    assert waiting.notices_delivered(CorruptNotices(settings=NOTICE)) == waiting
    assert waiting.notices_delivered(CorruptNotices(settings=newer)).settings_corrupt_notice is None
