"""A configured value has one default: the settings model's. Code that takes it has none of its own.

A second default in code drifts from the model unnoticed: a caller that forgets to pass the setting
runs on the code's number while `config` shows the model's.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.aftertouch.client import ServiceCallLimits
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.adapters.stream.prober import HttpStreamProber
from soundtouch_watchdog.domain.accept import accept_site
from soundtouch_watchdog.domain.classify import classify_site, classify_speaker
from soundtouch_watchdog.domain.policy import AlertPolicy

if TYPE_CHECKING:
    from collections.abc import Callable

_CONFIGURED: list[tuple[Callable[..., object], str]] = [
    (classify_site, "clock_tolerance_s"),
    (classify_speaker, "clock_tolerance_s"),
    (accept_site, "clock_tolerance_s"),
    (HttpSpeakerReader.__init__, "budget_s"),
    (ServiceCallLimits, "budget_s"),
    (ServiceCallLimits, "max_body_bytes"),
    (HttpStreamProber.__init__, "max_bytes"),
    (HttpStreamProber.__init__, "budget_s"),
    (AlertPolicy, "unreachable_scope"),
    (AlertPolicy, "cooldown_s"),
    (AlertPolicy, "confirm_hold_s"),
]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("function", "parameter"), _CONFIGURED, ids=[f"{function.__qualname__}-{name}" for function, name in _CONFIGURED]
)
def test_a_configured_value_has_no_second_default_in_code(function: Callable[..., object], parameter: str) -> None:
    assert inspect.signature(function).parameters[parameter].default is inspect.Parameter.empty
