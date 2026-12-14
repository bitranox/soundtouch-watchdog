"""Tests for the encode-safe console adapter.

These pin the behaviour that a console with a narrower encoding than UTF-8
(cp1252 here) must never turn a successful command into a crash, and the guard
that keeps the next output line someone adds covered by construction.
"""

from __future__ import annotations

import codecs
import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from soundtouch_watchdog.adapters.cli import safe_console

PKG = Path(__file__).resolve().parent.parent / "src" / "soundtouch_watchdog"
#: A JSON dump in any spelling: ``pydantic_core.to_json(``, ``json.dumps(`` or ``orjson.dumps(``,
#: or ``to_json`` / ``dumps`` imported by name.
_DUMPS = re.compile(
    r"\bpydantic_core\.to_json\(|\b(?:or)?json\.dumps\("
    r"|\bfrom pydantic_core import [^#]*\bto_json\b|\bfrom (?:or)?json import [^#]*\bdumps\b"
)


def _cp1252_stream() -> io.TextIOWrapper:
    """Build a strict cp1252 text stream, a console encoding that cannot hold every glyph."""
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", newline="")


def _read_back(stream: io.TextIOWrapper) -> str:
    stream.flush()
    buffer = stream.buffer
    assert isinstance(buffer, io.BytesIO)
    return buffer.getvalue().decode("cp1252")


class TestEchoOnALegacyCodepage:
    """A cp1252 console must degrade the character, not raise."""

    def test_check_mark_does_not_raise(self) -> None:
        stream = _cp1252_stream()
        safe_console.echo("\u2713 deployed", file=stream)
        assert "[OK]" in _read_back(stream)

    @pytest.mark.parametrize(
        ("glyph", "expected"),
        [("\u2713", "[OK]"), ("\u2717", "[X]"), ("\u26a0", "[!]"), ("\u2265", ">="), ("\u2192", "->")],
    )
    def test_a_character_cp1252_lacks_degrades_to_its_ascii_form(self, glyph: str, expected: str) -> None:
        stream = _cp1252_stream()
        safe_console.echo(f"{glyph} status", file=stream)
        assert expected in _read_back(stream)

    @pytest.mark.parametrize("glyph", ["\u2022", "\u2026", "\u2019"])
    def test_a_character_cp1252_has_is_left_alone(self, glyph: str) -> None:
        """Degrade only what the stream cannot take; cp1252 has these."""
        stream = _cp1252_stream()
        safe_console.echo(f"{glyph} status", file=stream)
        assert glyph in _read_back(stream)

    def test_an_unmapped_character_is_replaced_rather_than_raising(self) -> None:
        stream = _cp1252_stream()
        safe_console.echo("host \u4e2d\u6587 name", file=stream)
        assert "host" in _read_back(stream)

    def test_the_message_is_written_exactly_once(self) -> None:
        """A retry-after-failure would emit the surviving prefix twice."""
        stream = _cp1252_stream()
        safe_console.echo("\n\u2713 done", file=stream)
        assert _read_back(stream).count("done") == 1


class TestEchoOnAUtf8Console:
    """The common case must be untouched: the character survives verbatim."""

    def test_character_is_preserved(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", newline="")
        safe_console.echo("\u2713 deployed", file=stream)
        stream.flush()
        buffer = stream.buffer
        assert isinstance(buffer, io.BytesIO)
        assert "\u2713" in buffer.getvalue().decode("utf-8")


def _utf8_stream() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", newline="")


def _read_back_utf8(stream: io.TextIOWrapper) -> str:
    stream.flush()
    buffer = stream.buffer
    assert isinstance(buffer, io.BytesIO)
    return buffer.getvalue().decode("utf-8")


class TestEchoWritesNoControlCharacters:
    """Every terminal line goes through ``echo``, and many quote text the watchdog did not write.

    A file path, a TOML parser message quoting a config file, a relay's reply: a carriage return,
    BEL or an OSC sequence in any of them rewrites the operator's terminal. The guard below keeps
    every write on ``echo``, so stripping here covers the next line someone adds too.
    """

    def test_controls_inside_a_line_go_and_the_line_breaks_stay(self) -> None:
        stream = _utf8_stream()
        safe_console.echo("a\rb\x07c\x1b]0;title\x07d\nsecond\x1b line", file=stream)
        assert _read_back_utf8(stream) == "abc]0;titled\nsecond line\n"

    def test_a_leading_blank_line_survives(self) -> None:
        stream = _utf8_stream()
        safe_console.echo("\nError: x\x1b", file=stream, err=True)
        assert _read_back_utf8(stream) == "\nError: x\n"

    def test_a_bidi_override_goes(self) -> None:
        stream = _utf8_stream()
        safe_console.echo("Kitchen\u202eneh", file=stream)
        assert _read_back_utf8(stream) == "Kitchenneh\n"

    def test_text_without_controls_is_unchanged(self) -> None:
        stream = _utf8_stream()
        safe_console.echo("K\u00fcche \u2713 /etc/x.toml\n  + y", file=stream, nl=False)
        assert _read_back_utf8(stream) == "K\u00fcche \u2713 /etc/x.toml\n  + y"


class TestEchoOwnStylingKeepsTheProgramsEscapeSequences:
    """The help rich-click colours must reach the terminal whole, on every platform."""

    def test_an_sgr_sequence_survives(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stream = _utf8_stream()
        monkeypatch.setattr(sys, "stdout", stream)
        safe_console.echo_own_styling("\x1b[1;36mOPTIONS\x1b[0m", color=True)
        assert _read_back_utf8(stream) == "\x1b[1;36mOPTIONS\x1b[0m\n"

    def test_a_glyph_the_stream_cannot_encode_still_degrades(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stream = _cp1252_stream()
        monkeypatch.setattr(sys, "stdout", stream)
        safe_console.echo_own_styling("\u2713 \x1b[0m", color=True)
        assert _read_back(stream) == "[OK] \x1b[0m\n"


class TestTheDefaultTargetFollowsTheStreamEchoWritesTo:
    """With no `file`, the encoding must come from the stream `echo` lands on.

    click resolves that target itself from ``sys.stdout``/``sys.stderr``. Judge
    the wrong stream and a legacy-codepage console gets exactly the crash this
    module exists to prevent, while every test passing an explicit `file` stays
    green and says nothing about it.
    """

    def test_a_cp1252_stdout_degrades_the_glyph(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stream = _cp1252_stream()
        monkeypatch.setattr(sys, "stdout", stream)
        safe_console.echo("\u2713 deployed")
        assert "[OK]" in _read_back(stream)

    def test_err_is_judged_against_stderr_not_stdout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A stdout that could take the glyph must not excuse a cp1252 stderr."""
        stream = _cp1252_stream()
        monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline=""))
        monkeypatch.setattr(sys, "stderr", stream)
        safe_console.echo("\u2713 deployed", err=True)
        assert "[OK]" in _read_back(stream)


class TestEncodeSafeWithALoneSurrogate:
    """A lone surrogate (surrogateescape-decoded path byte) does not encode in ANY encoding,
    including the ones the universal-encoding fast path trusts unconditionally."""

    def test_a_lone_surrogate_does_not_survive_utf8_unchecked(self) -> None:
        text = "prefix-\udcff-suffix"
        result = safe_console.encode_safe(text, "utf-8")
        result.encode("utf-8")  # must not raise
        assert "prefix-" in result
        assert "suffix" in result

    def test_echo_of_a_lone_surrogate_on_a_utf8_stream_does_not_raise(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", newline="")
        safe_console.echo("path-\udcff-name", file=stream)
        stream.flush()
        buffer = stream.buffer
        assert isinstance(buffer, io.BytesIO)
        written = buffer.getvalue().decode("utf-8")
        assert "path-" in written
        assert "name" in written

    def test_only_the_surrogate_is_replaced_a_glyph_the_stream_can_print_survives(self) -> None:
        """utf-8 can print a check mark, so only the lone surrogate reaches the error handler;
        the check mark beside it is never rewritten to its ASCII form."""
        result = safe_console.encode_safe("check \u2713 \udcff", "utf-8")
        assert "\u2713" in result
        assert "?" in result
        assert "[OK]" not in result

    def test_cp1252_degrades_a_check_mark_it_cannot_encode(self) -> None:
        """cp1252 has no check mark, so the handler replaces it with its ASCII form."""
        result = safe_console.encode_safe("check \u2713 done", "cp1252")
        assert "[OK]" in result

    def test_a_non_bmp_emoji_on_cp1252_becomes_a_question_mark(self) -> None:
        """A non-BMP code point (outside ASCII_FALLBACKS) still degrades on a legacy codepage."""
        result = safe_console.encode_safe("Kitchen \U0001f3e0 speaker", "cp1252")
        result.encode("cp1252")  # must not raise
        assert "\U0001f3e0" not in result
        assert "?" in result

    def test_a_non_bmp_emoji_on_utf8_survives_beside_a_lone_surrogate(self) -> None:
        """utf-8 represents the emoji already; only the surrogate the handler is invoked for."""
        surrogate = chr(0xDCFF)
        result = safe_console.encode_safe(f"Kitchen \U0001f3e0 {surrogate} done", "utf-8")
        result.encode("utf-8")  # must not raise
        assert "\U0001f3e0" in result
        assert surrogate not in result


class TestEncodeSafeAcceptsEncodingAliases:
    """`encoding` comes from a real stream's `.encoding` attribute, which is free to spell a
    universal encoding as any alias Python's codec registry accepts (``utf_8``, ``UTF8``,
    ``utf-8-sig``, an underscore form, a case difference). The codec itself decides what is
    encodable, so every alias behaves like its canonical name."""

    @pytest.mark.parametrize("encoding", ["utf_8", "UTF8", "utf-8-sig", "utf_16", "utf-32-le"])
    def test_an_alias_of_a_universal_encoding_keeps_the_check_mark(self, encoding: str) -> None:
        result = safe_console.encode_safe("check \u2713 done", encoding)
        assert "\u2713" in result
        assert "[OK]" not in result

    @pytest.mark.parametrize("encoding", ["utf_8", "UTF8", "utf-8-sig", "utf_16", "utf-32-le"])
    def test_an_alias_of_a_universal_encoding_replaces_only_a_lone_surrogate(self, encoding: str) -> None:
        """Under any alias the check mark is encodable and stays; only the lone surrogate,
        which no encoding can represent, is replaced."""
        surrogate = chr(0xDCFF)
        result = safe_console.encode_safe(f"ok \u2713 {surrogate}", encoding)
        assert "\u2713" in result
        assert "[OK]" not in result
        assert "?" in result

    def test_cp1252_still_degrades_the_check_mark(self) -> None:
        result = safe_console.encode_safe("check \u2713 done", "cp1252")
        assert "[OK]" in result

    def test_cp1252_keeps_the_glyphs_it_can_encode_and_ascii_degrades_them(self) -> None:
        """Only characters the target cannot encode are replaced: cp1252 has curly quotes and
        the ellipsis, so they survive there beside a degraded check mark, while plain ASCII gets
        their ASCII forms."""
        text = "\u201cKitchen\u201d \u2026 \u2713"
        assert safe_console.encode_safe(text, "cp1252") == "\u201cKitchen\u201d \u2026 [OK]"
        assert safe_console.encode_safe(text, "ascii") == '"Kitchen" ... [OK]'

    def test_an_unknown_encoding_name_does_not_raise(self) -> None:
        result = safe_console.encode_safe("check \u2713 done", "not-a-real-encoding-xyz")
        assert isinstance(result, str)


class TestTheFallbackIsARegisteredCodecErrorHandler:
    """The degrading mechanism is a real codecs.register_error handler, registered under a
    name unique to this package -- not a hand-rolled whole-string rewrite."""

    def test_the_handler_is_registered_under_a_package_specific_name(self) -> None:
        name = safe_console._fallback_handler("strict")  # pyright: ignore[reportPrivateUsage]
        assert name.startswith("soundtouch_watchdog.")
        assert codecs.lookup_error(name) is not None

    def test_str_encode_with_the_handler_name_only_replaces_the_unencodable_run(self) -> None:
        """Driving str.encode directly (not through encode_safe/ascii_fallback) proves the
        handler is a real registered error handler, callable by name like any other."""
        name = safe_console._fallback_handler("strict")  # pyright: ignore[reportPrivateUsage]
        encoded = "check \u2713 done".encode("cp1252", errors=name)
        assert encoded == b"check [OK] done"


class TestOnlyTheUnencodableCharacterDegrades:
    """The fallback replaces what the stream cannot take, never the rest of the text."""

    def test_a_glyph_cp1252_has_survives_beside_one_it_lacks(self) -> None:
        """The check mark forces the fallback; the ellipsis and the apostrophe must not be rewritten."""
        assert safe_console.encode_safe("\u2713 done\u2026 it\u2019s", "cp1252") == "[OK] done\u2026 it\u2019s"

    def test_rich_output_keeps_what_cp1252_can_print(self) -> None:
        stream = _cp1252_stream()
        Console(file=safe_console.safe_stream(stream), legacy_windows=False, width=80).print("\u2713 done\u2026 ok")
        assert "[OK] done\u2026 ok" in _read_back(stream)


class TestALoneSurrogate:
    """A surrogate (a non-UTF-8 path byte decoded with surrogateescape) encodes in NO codec,
    including utf-8/16/32, so a universal encoding is no reason to skip the check."""

    @pytest.mark.parametrize("encoding", ["utf-8", "UTF-8", "utf-16", "utf-32", "cp1252"])
    def test_it_degrades_to_a_question_mark(self, encoding: str) -> None:
        result = safe_console.encode_safe("path-\udcff-name", encoding)

        result.encode(encoding)
        assert result == "path-?-name"

    def test_only_the_surrogate_is_replaced_on_utf8(self) -> None:
        assert safe_console.encode_safe("check \u2713 \udcff", "utf-8") == "check \u2713 ?"

    def test_echo_on_a_strict_utf8_stream_does_not_raise(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict", newline="")
        safe_console.echo("path-\udcff-name \u2713", file=stream)
        stream.flush()
        buffer = stream.buffer
        assert isinstance(buffer, io.BytesIO)
        assert buffer.getvalue().decode("utf-8") == "path-?-name \u2713\n"


def test_a_command_echoing_a_surrogate_escaped_path_still_exits_0(tmp_path: Path) -> None:
    """A destination holding a raw non-UTF-8 byte reaches echo as a lone surrogate; the files
    are written, so the path line must degrade rather than turn the run into a crash."""
    completed = subprocess.run(
        [sys.executable, "-m", "soundtouch_watchdog", "config-generate-examples", "--destination", "ex\udcff"],
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env={**os.environ, "PYTHONIOENCODING": "utf-8:strict"},
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert b"Generated" in completed.stdout
    assert any((tmp_path / os.fsdecode(b"ex\xff")).iterdir())


def _bytes_written(stream: io.TextIOWrapper) -> bytes:
    stream.flush()
    buffer = stream.buffer
    assert isinstance(buffer, io.BytesIO)
    return buffer.getvalue()


class TestTheStreamsOwnErrorHandlerIsHonoured:
    """What the fallback table does not cover goes to the stream's own error handler.

    Under Python's UTF-8 mode or a C/POSIX locale stdout uses ``surrogateescape``, which writes a
    non-UTF-8 path byte back exactly; stderr always uses ``backslashreplace``. Only a ``strict``
    stream gets ``?`` for such a character.
    """

    def test_a_surrogateescape_stream_writes_the_original_path_byte(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="surrogateescape", newline="")

        safe_console.echo("path-\udcff-name \u2713", file=stream)

        assert _bytes_written(stream) == b"path-\xff-name \xe2\x9c\x93\n"

    def test_a_known_glyph_still_gets_its_ascii_form_on_a_surrogateescape_codepage(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="surrogateescape", newline="")

        safe_console.echo("\u2713 \udcff \u4e2d", file=stream)

        # The check mark has an ASCII form; the surrogate is the stream's to write; surrogateescape
        # cannot take the CJK character, so that one becomes "?".
        assert _bytes_written(stream) == b"[OK] \xff ?\n"

    def test_a_backslashreplace_stream_escapes_what_the_table_lacks(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="backslashreplace", newline="")

        safe_console.echo("\u2713 \u4e2d", file=stream)

        assert _bytes_written(stream) == b"[OK] \\u4e2d\n"

    def test_rich_output_honours_the_handler_too(self) -> None:
        stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="surrogateescape", newline="")

        Console(file=safe_console.safe_stream(stream), legacy_windows=False, width=80).print("ex\udcff")

        assert b"ex\xff" in _bytes_written(stream)

    def test_encode_safe_takes_the_handler(self) -> None:
        assert safe_console.encode_safe("ex\udcff", "utf-8", errors="surrogateescape") == "ex\udcff"
        assert safe_console.encode_safe("ex\udcff", "utf-8") == "ex?"


def test_a_surrogateescape_stdout_prints_the_path_that_is_on_disk(tmp_path: Path) -> None:
    """End to end: with stdout at surrogateescape the printed path names the real directory."""
    completed = subprocess.run(
        [sys.executable, "-m", "soundtouch_watchdog", "config-generate-examples", "--destination", "ex\udcff"],
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env={**os.environ, "PYTHONIOENCODING": "utf-8:surrogateescape"},
    )

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert b"ex\xff" in completed.stdout
    assert b"ex?" not in completed.stdout


class TestSafeStreamProtectsRich:
    """Rich raises on a legacy codepage too; it renders through its own writer."""

    def test_rich_output_degrades_instead_of_raising(self) -> None:
        stream = _cp1252_stream()
        Console(file=safe_console.safe_stream(stream), legacy_windows=False, width=80).print(
            "check \u2713 done \u2265 90%"
        )
        written = _read_back(stream)
        assert "[OK]" in written
        assert ">= 90%" in written


class TestNoModuleBypassesTheAdapter:
    """The guard that keeps this fixed in every project derived from the template."""

    def test_no_module_calls_click_echo_directly(self) -> None:
        offenders = [
            f"{path.relative_to(PKG)}:{number}"
            for path in sorted(PKG.rglob("*.py"))
            if path.name != "safe_console.py"
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if "click.echo(" in line
        ]
        assert not offenders, (
            "these call click.echo directly and will crash on a cp1252 console; "
            f"use the adapters.cli.safe_console.echo adapter instead: {offenders}"
        )

    def test_no_cli_module_dumps_json_past_the_escaping_renderer(self) -> None:
        """A JSON encoder escapes only C0: a JSON dump anywhere else in the CLI would hand ``echo`` a raw
        format character inside a value, which it would delete."""
        offenders = [
            f"{path.relative_to(PKG)}:{number}"
            for path in sorted((PKG / "adapters" / "cli").rglob("*.py"))
            if path.name != "json_output.py"
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if _DUMPS.search(line)
        ]
        assert not offenders, f"render JSON for the terminal with json_output.terminal_json: {offenders}"

    def test_no_module_builds_an_unwrapped_rich_console_on_stdout(self) -> None:
        offenders = [
            f"{path.relative_to(PKG)}:{number}"
            for path in sorted(PKG.rglob("*.py"))
            if path.name != "safe_console.py"
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if "Console(file=sys.stdout" in line
        ]
        assert not offenders, f"wrap the writer with safe_console.safe_stream(sys.stdout): {offenders}"


class TestTheRealCliSurvivesALegacyCodepage:
    """End-to-end: the packaged CLI on a cp1252 stdout (PYTHONIOENCODING, UTF-8 mode off)."""

    def test_help_runs_under_a_cp1252_stdout(self) -> None:
        completed = subprocess.run(
            [sys.executable, "-X", "utf8=0", "-m", "soundtouch_watchdog", "--help"],
            capture_output=True,
            # Inherit the real environment: the child needs PATH and HOME like any other.
            env={**os.environ, "PYTHONIOENCODING": "cp1252:strict"},
            check=False,
        )
        assert completed.returncode == 0, completed.stderr.decode("cp1252", "replace")
        assert b"UnicodeEncodeError" not in completed.stderr
