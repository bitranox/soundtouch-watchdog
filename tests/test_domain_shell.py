"""How a call ended (RunEnd) and the speaker address ssh may be given (SpeakerAddress)."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress


@pytest.mark.parametrize("text", ["192.0.2.5", "2001:db8::5"], ids=["ipv4", "ipv6"])
def test_an_ip_address_in_canonical_form_is_a_speaker_address(text: str) -> None:
    assert SpeakerAddress(text).text == text


@pytest.mark.parametrize(
    "text",
    ["-oProxyCommand=x", "192.0.2.5\n", " 192.0.2.5", "", "speaker.example"],
    ids=["option", "trailing-newline", "leading-blank", "empty", "host-name"],
)
def test_text_that_is_no_ip_address_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not an IP address"):
        SpeakerAddress(text)


def test_an_ipv6_scope_id_is_refused() -> None:
    # ipaddress takes it, and its canonical form keeps it: only the scope check refuses it.
    with pytest.raises(ValueError, match="scope id"):
        SpeakerAddress("fe80::1%eth0")


@pytest.mark.parametrize("text", ["2001:DB8::5", "::FFFF:192.0.2.5"], ids=["upper-case", "mapped-upper-case"])
def test_an_ip_address_not_in_canonical_form_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        SpeakerAddress(text)


def test_a_refusal_echoes_the_value_only_as_its_repr() -> None:
    # A newline in the value stays escaped, so the message is one line whatever was handed in.
    value = "192.0.2.5\nInjected: line"
    with pytest.raises(ValueError, match="not an IP address") as refused:
        SpeakerAddress(value)
    message = str(refused.value)
    assert "\n" not in message
    assert repr(value) in message


def test_every_way_a_call_ends_has_its_own_name() -> None:
    assert [end.value for end in RunEnd] == [
        "exited",
        "timed-out",
        "over-cap",
        "not-startable",
        "not-found",
        "not-started",
    ]
