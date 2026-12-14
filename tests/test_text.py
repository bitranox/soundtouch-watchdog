"""Tests for domain.text: text a network peer reported, made safe to put on a line."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.text import clip, scrubbed_traceback, strip_control_characters


@pytest.mark.os_agnostic
def test_a_c0_control_character_is_removed() -> None:
    assert strip_control_characters("Speaker \x1bred") == "Speaker red"


@pytest.mark.os_agnostic
def test_a_c1_control_character_is_removed() -> None:
    assert strip_control_characters("Speaker\x9fname") == "Speakername"


@pytest.mark.os_agnostic
def test_a_bidi_override_is_stripped() -> None:
    """U+202E RIGHT-TO-LEFT OVERRIDE can make a station name display as something else."""
    assert strip_control_characters("Kitchen\u202e") == "Kitchen"


@pytest.mark.os_agnostic
def test_a_zero_width_space_is_stripped() -> None:
    assert strip_control_characters("Living\u200broom") == "Livingroom"


@pytest.mark.os_agnostic
def test_a_zero_width_joiner_is_stripped() -> None:
    assert strip_control_characters("A\u200dB") == "AB"


@pytest.mark.os_agnostic
def test_a_soft_hyphen_is_stripped() -> None:
    assert strip_control_characters("Bed\u00adroom") == "Bedroom"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("separator", ["\u2028", "\u2029"], ids=["line-separator", "paragraph-separator"])
def test_a_unicode_line_or_paragraph_separator_is_stripped(separator: str) -> None:
    """``str.splitlines()`` breaks on these, so a name carrying one would be two lines."""
    assert strip_control_characters(f"Kitchen{separator}Fix: run this") == "KitchenFix: run this"


@pytest.mark.os_agnostic
def test_no_character_that_breaks_a_line_survives() -> None:
    """Whatever ``str.splitlines()`` treats as a line break is removed, so cleaned text is one line."""
    breaking = [chr(code) for code in range(0x110000) if len(f"a{chr(code)}b".splitlines()) > 1]

    assert breaking, "control: splitlines must break on some characters"
    assert [c for c in breaking if strip_control_characters(c)] == []


@pytest.mark.os_agnostic
def test_an_ordinary_emoji_survives() -> None:
    assert strip_control_characters("Kitchen \U0001f3e0") == "Kitchen \U0001f3e0"


@pytest.mark.os_agnostic
def test_umlauts_and_cjk_survive() -> None:
    assert strip_control_characters("Küche 中文") == "Küche 中文"


@pytest.mark.os_agnostic
def test_clip_marks_a_cut_with_ellipsis() -> None:
    assert clip("Kitchen", 10) == "Kitchen"
    assert clip("Living room speaker", 10) == "Living ..."


def _raised_through_a_cause() -> RuntimeError:
    try:
        try:
            raise OSError("refused by https://user:pw@hc.example:8443/ping/SECRET-TOKEN?k=1")
        except OSError as cause:
            raise RuntimeError("the ping failed at https://hc.example/ping/OTHER-TOKEN") from cause
    except RuntimeError as exc:
        return exc
    raise AssertionError("unreachable")


@pytest.mark.os_agnostic
def test_a_scrubbed_traceback_keeps_the_frames_and_hosts_but_no_secret_of_any_chained_exception() -> None:
    # The one traceback text both serve's failing pass and a raising notifier log: every URL in
    # it, the cause's included, cut to its host.
    text = scrubbed_traceback(_raised_through_a_cause())
    assert "Traceback (most recent call last)" in text
    assert "RuntimeError: the ping failed at https://hc.example/..." in text
    assert "OSError: refused by https://hc.example:8443/..." in text
    assert "_raised_through_a_cause" in text
    for secret in ("user:pw", "SECRET-TOKEN", "OTHER-TOKEN", "k=1"):
        assert secret not in text


class _BrokenStrError(Exception):
    """An exception whose own text can never be read."""

    def __str__(self) -> str:
        raise ValueError("broken __str__")


def _raised_with_a_broken_str_cause() -> RuntimeError:
    try:
        try:
            raise _BrokenStrError()
        except _BrokenStrError as cause:
            raise RuntimeError("down") from cause
    except RuntimeError as exc:
        return exc
    raise AssertionError("unreachable")


def _raised_by_recursion() -> RecursionError:
    def _recurse(n: int) -> None:
        _recurse(n + 1)

    try:
        _recurse(0)
    except RecursionError as exc:
        return exc
    raise AssertionError("unreachable")


@pytest.mark.os_agnostic
def test_a_broken_str_does_not_stop_the_traceback_from_being_rendered() -> None:
    # Both serve's failing-pass report and a notifier's delivery render the traceback of
    # whatever was raised, and neither path may itself raise over a broken __str__ in the chain.
    # The exact stand-in text for the unreadable exception differs by Python version (3.10's own
    # formatter writes "<unprintable ... object>"; 3.11+, and 3.10 once something in the process
    # has imported the exceptiongroup backport, write "<exception str() failed>"), so either is
    # accepted: what matters is that the call returns and still names the chain's types.
    text = scrubbed_traceback(_raised_with_a_broken_str_cause())
    assert "RuntimeError: down" in text
    assert "_BrokenStrError" in text
    assert any(fallback in text for fallback in ("<exception str() failed>", "<unprintable _BrokenStrError object>"))


@pytest.mark.os_agnostic
def test_a_recursion_error_is_compacted_instead_of_one_frame_per_level() -> None:
    # Every failing pass logs this field; an uncompacted recursive traceback would write one
    # frame line per recursion level into every log backend on each pass.
    text = scrubbed_traceback(_raised_by_recursion())
    assert "repeated" in text
    assert len(text.splitlines()) < 50
