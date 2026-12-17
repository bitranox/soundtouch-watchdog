"""The ``--json`` of ``self-check`` and ``repair-reset`` for a state that holds no POWER press.

The wedge repair adds keys to both envelopes, and only while a press is open or released, so a
consumer of 0.2.0's JSON reads the same bytes from a state without one. Each expected text below is
what 0.2.0 printed for the same state; the module runs unchanged against 0.2.0's source.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import load_watchdog_settings, state_file
from soundtouch_watchdog.adapters.memory.account_fixtures import OTHER_ACCOUNT, PEER, SIX, TARGET, account_plan
from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.composition import AppServices, build_testing
from soundtouch_watchdog.domain.account_repair import AccountRepairRecord, AccountRepairs, LatchReason, RepairLatch
from soundtouch_watchdog.domain.repair_types import RepairResult

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest
    from click.testing import CliRunner

NOW = 1_790_519_120

#: What 0.2.0's self-check printed as ``data.state.account_repair`` for :func:`_saved`'s state.
SELF_CHECK = (
    '{"latch": {"since": 1790518520, "reason": "spread", "detail": "account ...0001, preset repair spread", '
    '"hint": "If you changed a preset yourself in the window, reset with `soundtouch-watchdog repair-reset`."}, '
    '"in_progress": [{"account": "...1000001", "at": 1790518820, "speakers": ["F0F000000001", "F0F000000002"]}], '
    '"pending": [{"account": "...2000001", "at": 1790518220, "speakers": ["F0F000000002"]}]}'
)

#: What 0.2.0's repair-reset printed for :func:`_saved`'s state, the state file's path as <STATE>.
REPAIR_RESET = """{
  "ok": false,
  "command": "repair-reset",
  "data": {
    "state_file": "<STATE>",
    "cleared": {
      "since": 1790518520,
      "reason": "spread",
      "detail": "account ...0001, preset repair spread",
      "hint": "If you changed a preset yourself in the window, reset with `soundtouch-watchdog repair-reset`."
    },
    "interrupted": [
      {
        "account": "...1000001",
        "at": 1790518820,
        "speakers": [
          "F0F000000001",
          "F0F000000002"
        ]
      }
    ],
    "latched": {
      "since": 1790519120,
      "reason": "interrupted",
      "detail": "the repair of account(s) ...1000001 was interrupted",
      "hint": null
    },
    "reset_by": "alice",
    "reset_at": 1790519120,
    "saved": true
  },
  "skipped": []
}
"""


def _data(tmp_path: Path) -> dict[str, Any]:
    return {
        "watchdog": {
            "service_url": "http://192.0.2.10:8000",
            "alerts": {"timezone": "Europe/Vienna"},
            "ntfy": {"topic": "watchdog-home"},
            "state": {"directory": str(tmp_path / "state")},
        }
    }


def _saved(data: dict[str, Any]) -> Path:
    # A latch, an account repair in progress and one still waiting for a speaker: every entry kind.
    pending = AccountRepairRecord(
        at=NOW - 900,
        result=RepairResult.NOT_VERIFIED,
        target=TARGET.device_id,
        writes=(),
        before={TARGET.device_id: SIX, PEER.device_id: SIX},
        after={TARGET.device_id: SIX},
        pending_verify=(PEER.device_id,),
        detail="adopted button 3",
    )
    running = AccountRepairs.empty().begun(account_plan(), at=NOW - 300)
    latch = RepairLatch(since=NOW - 600, reason=LatchReason.SPREAD, detail="account ...0001, preset repair spread")
    repairs = AccountRepairs(records={**running.records, OTHER_ACCOUNT: pending}, views={}, latch=latch)
    store = FileStateStore(state_file(load_watchdog_settings(data).state), clock=FixedClock(NOW), create=True)
    with store.lock():
        state = store.load()
        store.save(replace(state, watch=replace(state.watch, last_pass_at=NOW - 300), account_repairs=repairs))
    return store.path


def _factory(data: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    def build() -> AppServices:
        return dataclasses.replace(build_testing(now=NOW), get_config=get_config)

    return build


def test_self_check_prints_0_2_0_s_account_repair_object_for_a_state_without_a_press(
    cli_runner: CliRunner, tmp_path: Path
) -> None:
    data = _data(tmp_path)
    _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_factory(data))
    document = json.loads(result.stdout)
    assert json.dumps(document["data"]["state"]["account_repair"]) == SELF_CHECK


def test_repair_reset_prints_0_2_0_s_envelope_for_a_state_without_a_press(
    cli_runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUDO_USER", "alice")
    data = _data(tmp_path)
    path = _saved(data)
    result = cli_runner.invoke(cli_mod.cli, ["repair-reset", "--json"], obj=_factory(data))
    assert result.exit_code == 1, result.output
    assert result.stdout == REPAIR_RESET.replace("<STATE>", str(path))
