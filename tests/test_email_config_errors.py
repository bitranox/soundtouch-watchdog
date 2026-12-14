"""A rejected email configuration never shows the SMTP password, whole or in part.

pydantic puts the offending input into a ValidationError's text, and a model-level error's input
is the whole section, so an invalid ``timeout`` beside a valid password would print the password.
Pydantic also cuts a long input in the middle, which leaves a fragment rather than nothing, and a
password of a type that cannot be turned into text at all (a list, say, never an all-digit value
read from an unquoted ``.env``, which is read back as the digits it was written as) is echoed
whole by its own type error. Driven through the production loader and through the real ``main()``
entry point.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

import pytest
from lib_layered_config import Config
from pydantic import ValidationError

from soundtouch_watchdog.adapters.cli.main import main
from soundtouch_watchdog.adapters.email.sender import load_email_config_from_dict
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

_PASSWORD = "Zq7vX9kW2mPjR4tL"
_NUMERIC_PASSWORD = 918273645501928374
#: A password of a type an all-digit coercion never produces: it still fails its own type check.
_UNCOERCIBLE_PASSWORD: list[int] = [1, 2, 3]

#: A section long enough that pydantic cuts its rendering in the middle.
_FULL_SECTION: dict[str, Any] = {
    "smtp_hosts": ["smtp.example.com:587", "smtp2.example.com:587"],
    "from_address": "sender@example.com",
    "recipients": ["one@example.com", "two@example.com"],
    "smtp_username": "user@example.com",
    "use_starttls": True,
    "raise_on_missing_attachments": True,
    "raise_on_invalid_recipient": True,
    "timeout": -5,
}

_SECTIONS = pytest.mark.parametrize(
    "section", [{"timeout": -5}, _FULL_SECTION], ids=["one-invalid-field", "full-section"]
)
#: Each planted password with the field its rejection names: a string password passes its own
#: check, so the model-level ``timeout`` check rejects the section; a password of a type nothing
#: turns into text fails its own type check first, and pydantic then never runs the model-level
#: check at all.
_PASSWORDS = pytest.mark.parametrize(
    ("password", "named_field"),
    [(_PASSWORD, "timeout"), (_UNCOERCIBLE_PASSWORD, "smtp_password")],
    ids=["string", "uncoercible"],
)


#: The piece size for a secret made of digits only. Output carries numbers of its own (a
#: traceback's source line numbers, a port), all of at most five digits, so a 4-digit piece of the
#: numeric password could match one of them with nothing leaked; a 6-digit piece cannot.
_DIGIT_PIECE = 6


def _fragments_of(secret: object, *, size: int) -> set[str]:
    text = str(secret)
    return {text[start : start + size] for start in range(len(text) - size + 1)}


def _leaked(text: str, secret: object) -> set[str]:
    """Every piece of ``secret`` that appears in ``text``: 4 characters, or 6 for digits only."""
    size = _DIGIT_PIECE if str(secret).isdigit() else 4
    return {fragment for fragment in _fragments_of(secret, size=size) if fragment in text}


def test_a_digit_piece_is_longer_than_any_number_the_output_prints_itself() -> None:
    """Control for the piece size: a 5-digit line number next to the numeric password's digits is
    not a leak, while a 6-digit run of the password is."""
    assert not _leaked("File click/core.py, line 91827, in main", _NUMERIC_PASSWORD)
    assert _leaked("input_value=918273", _NUMERIC_PASSWORD)


@_PASSWORDS
@_SECTIONS
def test_a_rejected_email_section_keeps_the_password_out_of_the_error(
    password: object, named_field: str, section: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        load_email_config_from_dict({"email": {**section, "smtp_password": password}})

    message = str(excinfo.value)
    assert named_field in message, "the error must still name the field that is wrong"
    assert not _leaked(message, password)


def test_a_number_reaching_the_password_is_refused_without_showing_it() -> None:
    # The loader restores an unquoted .env/environment number to its digits before this point
    # (tests/test_config_text_fields.py); a number that still arrives came from a layer whose text
    # is gone, so it is refused rather than rewritten, and the refusal never shows it.
    with pytest.raises(ValidationError) as excinfo:
        load_email_config_from_dict({"email": {"smtp_hosts": ["h:587"], "smtp_password": _NUMERIC_PASSWORD}})
    message = str(excinfo.value)
    assert "smtp_password" in message
    assert "write it quoted" in message
    assert not _leaked(message, _NUMERIC_PASSWORD)


def _factory(email: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config({"email": email}, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(
        build_testing(), get_config=get_config, load_email_config_from_dict=load_email_config_from_dict
    )


@_PASSWORDS
@_SECTIONS
@pytest.mark.parametrize("traceback", [False, True], ids=["summary", "traceback"])
def test_the_cli_reports_a_rejected_email_section_without_the_password(
    *,
    capsys: pytest.CaptureFixture[str],
    strip_ansi: Callable[[str], str],
    password: object,
    named_field: str,
    section: dict[str, Any],
    traceback: bool,
) -> None:
    argv = ["send-email", "--to", "a@example.com", "--subject", "s", "--body", "b"]
    exit_code = main(
        ["--traceback", *argv] if traceback else argv, services_factory=_factory({**section, "smtp_password": password})
    )
    captured = capsys.readouterr()

    # Judged without colour codes, which could otherwise split a leaked fragment in two.
    output = strip_ansi(captured.out + captured.err)
    assert exit_code == 78, "a refused [email] section is a configuration error"
    assert named_field in output, "the rejection itself must reach the user"
    assert not _leaked(output, password)
