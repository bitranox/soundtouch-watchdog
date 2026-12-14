"""terminal_json: JSON that holds nothing a terminal acts on, and loses nothing a reader needs."""

from __future__ import annotations

import pydantic_core
import pytest

from soundtouch_watchdog.adapters.cli.json_output import terminal_json
from soundtouch_watchdog.domain.text import is_control_character


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "value",
    [
        pytest.param("a\x7fb", id="del"),
        pytest.param("a\x9b31mb", id="c1-csi"),
        pytest.param("Fam\u00adily \U0001f468\u200d\U0001f469", id="soft-hyphen-and-zwj"),
        pytest.param("left\u202eright", id="bidi-override"),
        pytest.param("one\u2028two\u2029three", id="line-and-paragraph-separator"),
        pytest.param("tag\U000e0001end", id="astral-format-character"),
        pytest.param("tab\tnew\nline\x1b[0m", id="c0-the-encoder-escapes-itself"),
        pytest.param("Küche 中文 ✓", id="printable-unicode"),
    ],
)
def test_a_value_round_trips_and_no_control_character_is_left_raw(value: str) -> None:
    rendered = terminal_json({"name": value, "nested": [value]})

    assert pydantic_core.from_json(rendered) == {"name": value, "nested": [value]}
    assert [c for c in rendered if c != "\n" and is_control_character(c)] == []


@pytest.mark.os_agnostic
def test_the_output_is_ascii_so_no_console_encoding_can_change_a_value() -> None:
    """A cp1252 pipe (PYTHONIOENCODING) would otherwise degrade a name the stream cannot encode."""
    value = "K\u00fcche \U0001f468 \u4e2d\u6587 \u2713"
    rendered = terminal_json({"name": value})

    assert rendered.isascii()
    assert pydantic_core.from_json(rendered.encode("cp1252")) == {"name": value}


@pytest.mark.os_agnostic
def test_ascii_text_is_written_as_itself() -> None:
    assert terminal_json({"name": "Kitchen 1"}) == '{\n  "name": "Kitchen 1"\n}'
