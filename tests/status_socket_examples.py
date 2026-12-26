"""The recorded exchanges of docs/examples/status-socket, made from the test's site.

Run as a program it writes them; tests/test_protocol_page.py fails while they differ.
"""

from __future__ import annotations

import json
from pathlib import Path

from api_world import NOW, Board, answers, samples
from wifi_samples import SPEAKER, StoredSamples

from soundtouch_watchdog.application.live_status import LiveView
from soundtouch_watchdog.application.state import FailingPasses
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "examples" / "status-socket"

_STATUS = b'{"version": 1, "command": "status"}\n'
_NOW = b'{"version": 1, "command": "wifi_now"}\n'


def _history(asked: str) -> bytes:
    request = {"version": 1, "command": "wifi_history", "device_id": SPEAKER, "range": asked}
    return json.dumps(request).encode() + b"\n"


def _newer(answer: bytes) -> bytes:
    told = json.loads(answer)
    told["data"]["house_mood"] = {"word": "sunny"}
    told["data"]["speakers"][0]["battery_percent"] = 80
    told["data"]["findings"][0]["kind"] = "on_fire"
    return json.dumps(told, separators=(",", ":")).encode() + b"\n"


def examples() -> dict[str, bytes]:
    """Each file's name and its two lines."""
    site = answers()
    failing = Board(LiveView(None, FailingPasses(consecutive=2, since=NOW - 1200)))
    locked = StoredSamples(samples().speakers, refuses=WifiStoreError("locked", fault=StoreFault.BUSY))
    unknown = b'{"version": 1, "command": "reboot"}\n'
    future = b'{"version": 2, "command": "status"}\n'
    return {
        "status.jsonl": _STATUS + site.answer(_STATUS),
        "status-newer.jsonl": _STATUS + _newer(site.answer(_STATUS)),
        "not-ready.jsonl": _STATUS + answers(board=failing).answer(_STATUS),
        "wifi-now.jsonl": _NOW + site.answer(_NOW),
        "wifi-now-off.jsonl": _NOW + answers(sampling=False).answer(_NOW),
        "wifi-history.jsonl": _history("24h") + site.answer(_history("24h")),
        "sampling-off.jsonl": _history("24h") + answers(sampling=False).answer(_history("24h")),
        "bad-value.jsonl": _history("1y") + site.answer(_history("1y")),
        "unknown-command.jsonl": unknown + site.answer(unknown),
        "unsupported-version.jsonl": future + site.answer(future),
        "busy.jsonl": _NOW + answers(stored=locked).answer(_NOW),
    }


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, text in examples().items():
        (FOLDER / name).write_bytes(text)
