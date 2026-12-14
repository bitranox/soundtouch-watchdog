"""Integration tests for config display wrapper.

Tests the thin wrapper that delegates to lib_layered_config's display_config.
The wrapper adds log flushing before display. Core display behavior is tested
in lib_layered_config's test suite.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pydantic_core
import pytest
from lib_layered_config import REDACTED_PLACEHOLDER, Config

from soundtouch_watchdog.adapters.config.display import display_config
from soundtouch_watchdog.domain.enums import OutputFormat

if TYPE_CHECKING:
    from collections.abc import Callable

    from lib_layered_config.domain.config import SourceInfo

# ======================== display_config - error paths ========================


@pytest.mark.os_agnostic
def test_display_config_raises_for_nonexistent_section(
    config_factory: Callable[[dict[str, Any]], Config],
) -> None:
    """Requesting a section that doesn't exist must raise ValueError."""
    config = config_factory({"existing_section": {"key": "value"}})
    with pytest.raises(ValueError, match="not found"):
        display_config(config, output_format=OutputFormat.HUMAN, section="nonexistent")


@pytest.mark.os_agnostic
def test_display_config_raises_for_nonexistent_section_json(
    config_factory: Callable[[dict[str, Any]], Config],
) -> None:
    """Requesting a nonexistent section in JSON format must also raise ValueError."""
    config = config_factory({"existing_section": {"key": "value"}})
    with pytest.raises(ValueError, match="not found"):
        display_config(config, output_format=OutputFormat.JSON, section="nonexistent")


# ======================== display_config - wrapper integration ========================


@pytest.mark.os_agnostic
def test_display_human_renders_output(capsys: pytest.CaptureFixture[str]) -> None:
    """Wrapper must produce human-readable output via lib_layered_config."""
    config = Config({"app_name": "myapp", "section": {"key": "val"}}, {})
    display_config(config, output_format=OutputFormat.HUMAN)
    output = capsys.readouterr().out

    assert 'app_name = "myapp"' in output
    assert "[section]" in output


@pytest.mark.os_agnostic
def test_display_json_renders_output(capsys: pytest.CaptureFixture[str]) -> None:
    """Wrapper must produce JSON output via lib_layered_config."""
    config = Config({"section": {"key": "value"}}, {})
    display_config(config, output_format=OutputFormat.JSON)
    output = capsys.readouterr().out

    assert '"section"' in output
    assert '"key": "value"' in output


@pytest.mark.os_agnostic
def test_display_human_renders_profile_in_provenance(
    capsys: pytest.CaptureFixture[str],
    source_info_factory: Callable[..., SourceInfo],
) -> None:
    """Profile name must pass through to lib_layered_config."""
    metadata: dict[str, SourceInfo] = {
        "section.key": source_info_factory("section.key", "user", "/home/user/.config/app/config.toml"),
    }
    config = Config({"section": {"key": "value"}}, metadata)

    display_config(config, output_format=OutputFormat.HUMAN, profile="production")

    output = capsys.readouterr().out
    assert "# layer:user profile:production" in output


# ======================== Falsey value handling ========================


@pytest.mark.os_agnostic
def test_display_config_displays_section_with_zero_value(capsys: pytest.CaptureFixture[str]) -> None:
    """Section with integer zero value must display (not raise as 'not found')."""
    config = Config({"section": {"count": 0}}, {})

    display_config(config, output_format=OutputFormat.HUMAN, section="section")

    output = capsys.readouterr().out
    assert "count = 0" in output


@pytest.mark.os_agnostic
def test_display_config_displays_section_with_false_value(capsys: pytest.CaptureFixture[str]) -> None:
    """Section with boolean False value must display (not raise as 'not found')."""
    config = Config({"section": {"enabled": False}}, {})

    display_config(config, output_format=OutputFormat.HUMAN, section="section")

    output = capsys.readouterr().out
    # TOML uses lowercase 'false', not Python's 'False'
    assert "enabled = false" in output


@pytest.mark.os_agnostic
def test_display_config_json_displays_section_with_falsey_values(capsys: pytest.CaptureFixture[str]) -> None:
    """JSON format with falsey values must display (not raise as 'not found')."""
    config = Config({"section": {"count": 0, "enabled": False, "items": []}}, {})

    display_config(config, output_format=OutputFormat.JSON, section="section")

    output = capsys.readouterr().out
    assert '"count": 0' in output
    assert '"enabled": false' in output
    assert '"items": []' in output


# ======================== Characters a terminal may act on ========================

#: Characters a terminal acts on, each with the TOML escape the human display shows instead. The
#: library escapes the C0, C1 and DEL controls itself and this display the format characters, both
#: in the library's lower-case hex, so one output spells every escape the same way.
_ESCAPES = {
    "bidi-override": ("\u202e", "\\u202e"),
    "soft-hyphen": ("\u00ad", "\\u00ad"),
    "line-separator": ("\u2028", "\\u2028"),
    "c1-csi": ("\x9b", "\\u009b"),
    "delete": ("\x7f", "\\u007f"),
    "tag-character": ("\U000e0001", "\\U000e0001"),
}
_UNPRINTED = [pytest.param(character, escape, id=name) for name, (character, escape) in _ESCAPES.items()]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("character", "escape"), _UNPRINTED)
def test_display_human_shows_a_control_or_format_character_in_a_value_as_its_toml_escape(
    capsys: pytest.CaptureFixture[str], character: str, escape: str
) -> None:
    config = Config({"probe": {"name": f"left{character}right"}}, {})

    display_config(config, output_format=OutputFormat.HUMAN, section="probe")

    output = capsys.readouterr().out
    assert character not in output
    assert f'name = "left{escape}right"' in output


@pytest.mark.os_agnostic
def test_display_human_shows_a_format_character_in_a_section_name_as_its_toml_escape(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = Config({"pro\u202ebe": {"name": "x"}}, {})

    display_config(config, output_format=OutputFormat.HUMAN)

    output = capsys.readouterr().out
    assert "\u202e" not in output
    assert '["pro\\u202ebe"]' in output


@pytest.mark.os_agnostic
def test_display_human_shows_a_top_level_string_as_a_toml_string_with_every_control_escaped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Each character is escaped exactly once: the library quotes the string and escapes its
    # controls, and the display escapes only the format character the library leaves.
    config = Config({"name": 'a\x1b[31mb\x07c\u202ed\\e"f'}, {})

    display_config(config, output_format=OutputFormat.HUMAN, section="name")

    output = capsys.readouterr().out
    assert not any(character in output for character in ("\x1b", "\x07", "\u202e"))
    assert 'name = "a\\u001b[31mb\\u0007c\\u202ed\\\\e\\"f"' in output


@pytest.mark.os_agnostic
def test_display_human_keeps_its_colours_while_it_escapes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    config = Config({"probe": {"name": "left\u202eright"}}, {})

    display_config(config, output_format=OutputFormat.HUMAN, section="probe")

    output = capsys.readouterr().out
    assert "\x1b[" in output
    assert "\u202e" not in output
    assert "left\\u202eright" in output


@pytest.mark.os_agnostic
@pytest.mark.parametrize("section", [None, "probe"], ids=["everything", "one-section"])
def test_display_json_is_ascii_and_parses_back_to_the_redacted_configuration(
    capsys: pytest.CaptureFixture[str], section: str | None
) -> None:
    value = "".join(character for character, _escape in _ESCAPES.values()) + "\x1bK\u00fcche"
    config = Config({"probe": {"name": value, "smtp_password": "hunter2"}}, {})

    display_config(config, output_format=OutputFormat.JSON, section=section)

    output = capsys.readouterr().out
    assert output.isascii()
    assert pydantic_core.from_json(output) == {"probe": {"name": value, "smtp_password": REDACTED_PLACEHOLDER}}
