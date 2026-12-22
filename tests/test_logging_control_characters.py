"""No control character reaches a log sink: text from the network forges no log line and colours none.

The tests run the real logging path: ``init_logging``, then lib_log_rich's own ring buffer, which
holds what every sink is handed.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import lib_log_rich.runtime
import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters.logging.control_filter import ControlCharacterFilter, LineBreakFilter
from soundtouch_watchdog.adapters.logging.secret_filter import SecretFilter
from soundtouch_watchdog.adapters.logging.setup import init_logging

pytestmark = pytest.mark.os_agnostic

_LOGGER = logging.getLogger("soundtouch_watchdog.test_control_characters")
_FORGED = "Kitchen\x1b[31m\r\n2026-01-01 ERROR forged\u202e\u2028end\x9b"
_CLEANED = "Kitchen[31m 2026-01-01 ERROR forged end"


def _logged(message: str, *args: object, **extra: object) -> dict[str, Any]:
    """Log one error with no secret configured and return the event the sinks were handed for it."""
    init_logging(Config({}, {}))
    _LOGGER.error(message, *args, extra=extra)
    lib_log_rich.runtime.flush()
    [event] = json.loads(lib_log_rich.runtime.dump(dump_format="json"))
    return event


def test_a_message_loses_the_control_characters_of_its_text_and_its_arguments() -> None:
    assert _logged("read %s and %d", _FORGED, 3)["message"] == f"read {_CLEANED} and 3"
    lib_log_rich.runtime.shutdown()
    assert _logged(_FORGED)["message"] == _CLEANED


def test_a_field_loses_them_at_any_depth() -> None:
    extra = _logged("failure", error=_FORGED, found={"names": [_FORGED]}, port=25)["extra"]
    assert extra["error"] == _CLEANED
    assert extra["found"] == {"names": [_CLEANED]}
    assert extra["port"] == 25


def test_a_traceback_keeps_its_line_breaks_and_nothing_else() -> None:
    text = "Traceback:\n  line 1\n\x1b[31mValueError: a\u202eb\r\n"
    extra = _logged("failure", pass_traceback=text, traceback_note=text)["extra"]
    assert extra["pass_traceback"] == "Traceback:\n  line 1\n[31mValueError: ab\n"
    assert extra["traceback_note"] == "Traceback:   line 1 [31mValueError: ab "


def test_printable_text_of_any_script_is_kept_but_for_its_zero_width_joiners() -> None:
    text = "K\u00fcche \u53f0\u6240 \u0645\u06cc \U0001f3b5\u00a0100%"
    assert _logged("read %s", text, error=text)["extra"]["error"] == text
    lib_log_rich.runtime.shutdown()
    # They show as nothing, so they could hide a secret or make two names look alike.
    joined = "\u0645\u06cc\u200c\u062e \U0001f468\u200d\U0001f469"
    assert _logged("read", error=joined)["extra"]["error"] == "\u0645\u06cc\u062e \U0001f468\U0001f469"


@pytest.mark.parametrize(
    "between", ["\n", "\r\n\n", "\t", "\n\t\n", "\n\x1b\u200b\n", "\u2028", "\x85", "\x1c", "\v\f"]
)
def test_a_run_of_line_breaks_and_tabs_becomes_one_space(between: str) -> None:
    event = _logged(f"errors for M{between}Input", error=f"errors for M{between}Input")
    assert event["message"] == event["extra"]["error"] == "errors for M Input"


def test_a_record_without_any_is_passed_on_as_the_same_object() -> None:
    record = logging.makeLogRecord({"msg": "read %s", "args": ("K\u00fcche\u00a01",), "pass_traceback": "a\nb"})
    assert ControlCharacterFilter().filter(record) is record
    assert LineBreakFilter().filter(record) is record


def test_the_record_itself_is_left_as_it_was_logged() -> None:
    record = logging.makeLogRecord({"msg": "read %s", "args": (_FORGED,), "error": _FORGED})
    assert ControlCharacterFilter().filter(record) is not record
    assert (record.msg, record.args, record.__dict__["error"]) == ("read %s", (_FORGED,), _FORGED)


def test_starting_logging_again_keeps_one_filter_of_each_kind_in_their_order() -> None:
    config = Config({"email": {"smtp_password": "Fake-pw-1"}}, {})
    init_logging(config)
    lib_log_rich.runtime.shutdown()
    init_logging(config)
    filters = [type(entry) for handler in logging.getLogger().handlers for entry in handler.filters]
    ours = [kind for kind in filters if kind in (ControlCharacterFilter, SecretFilter, LineBreakFilter)]
    assert ours == [ControlCharacterFilter, SecretFilter, LineBreakFilter]
