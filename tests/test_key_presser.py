"""The POWER press: press then release, each answer mapped to what the speaker can have done.

Driven through the real adapter over the in-process site (``FakeSite``), which records every key a
speaker took; nothing of ours is patched. One test reads the raw requests to pin the exact bytes
the front-panel button sends.
"""

from __future__ import annotations

import httpx2
import pytest

from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeSpeaker
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.wedge_repair import PressFailure

DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
SETUP = b'<nowPlaying deviceID="F0F000000001" source="SETUP"/>'
STANDBY = b'<nowPlaying deviceID="F0F000000001" source="STANDBY"/>'
PRESS = (DEVICE.ip, "press", "POWER")
RELEASE = (DEVICE.ip, "release", "POWER")


def _site() -> FakeSite:
    site = FakeSite()
    speaker = FakeSpeaker(
        device_id=DEVICE.device_id,
        name=DEVICE.name,
        info=b"<info/>",
        presets=b"<presets/>",
        sources=b"<sources/>",
        now_playing=SETUP,
        clock_time=b"<clockTime/>",
    )
    speaker.after_press = (200, STANDBY)
    site.add_speaker(DEVICE.ip, speaker)
    return site


def _presser(transport: httpx2.BaseTransport) -> HttpKeyPresser:
    return HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=transport)


def test_a_press_is_a_press_then_its_release_and_nothing_else() -> None:
    site = _site()
    attempt = _presser(site.transport()).press_power(DEVICE)
    assert attempt.ok
    assert site.keys == [PRESS, RELEASE]
    assert site.speakers[DEVICE.ip].now_playing == STANDBY


def test_the_bytes_are_the_front_panel_button_s() -> None:
    sent: list[tuple[str, str, bytes, str]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append((request.method, str(request.url), request.content, request.headers["content-type"]))
        return httpx2.Response(200)

    assert _presser(httpx2.MockTransport(handle)).press_power(DEVICE).ok
    url = "http://192.0.2.11:8090/key"
    assert sent == [
        ("POST", url, b'<key state="press" sender="Gabbo">POWER</key>', "application/xml"),
        ("POST", url, b'<key state="release" sender="Gabbo">POWER</key>', "application/xml"),
    ]


@pytest.mark.parametrize(
    ("press", "release", "failure", "keys"),
    [
        pytest.param(None, 200, PressFailure.NOT_SENT, [], id="press-not-sent"),
        pytest.param(400, 200, PressFailure.REFUSED, [PRESS], id="press-refused"),
        pytest.param(500, 200, PressFailure.UNKNOWN, [PRESS, RELEASE], id="press-unknown-release-taken"),
        pytest.param(200, None, PressFailure.NO_RELEASE, [PRESS], id="release-not-sent"),
        pytest.param(200, 500, PressFailure.NO_RELEASE, [PRESS, RELEASE], id="release-server-error"),
        pytest.param(500, 500, PressFailure.UNKNOWN, [PRESS, RELEASE], id="both-unknown"),
    ],
)
def test_each_answer_names_what_the_speaker_can_have_done(
    press: int | None, release: int | None, failure: PressFailure, keys: list[tuple[str, str, str]]
) -> None:
    site = _site()
    site.key_answers(DEVICE.ip, press=press, release=release)
    attempt = _presser(site.transport()).press_power(DEVICE)
    assert attempt.failure is failure
    assert site.keys == keys
    # The fake wakes on the press alone, as the firmware does, whatever became of the release.
    assert (site.speakers[DEVICE.ip].now_playing != SETUP) is (press == 200)


@pytest.mark.parametrize("status", [102, 303, 307], ids=["informational", "see-other", "temporary-redirect"])
def test_a_1xx_or_3xx_answer_to_the_press_is_not_a_press_taken_and_the_release_is_sent(status: int) -> None:
    # Neither is the speaker's yes, nor a refusal: the key may be down, so the release follows.
    site = _site()
    site.key_answers(DEVICE.ip, press=status)
    attempt = _presser(site.transport()).press_power(DEVICE)
    assert (attempt.failure, attempt.detail) == (PressFailure.UNKNOWN, f"POST /key press: HTTP {status}; release taken")
    assert site.keys == [PRESS, RELEASE]


@pytest.mark.parametrize("status", [102, 303, 307], ids=["informational", "see-other", "temporary-redirect"])
def test_a_1xx_or_3xx_answer_to_the_release_is_not_a_release_taken(status: int) -> None:
    site = _site()
    site.key_answers(DEVICE.ip, release=status)
    attempt = _presser(site.transport()).press_power(DEVICE)
    assert (attempt.failure, attempt.detail) == (PressFailure.NO_RELEASE, f"POST /key release: HTTP {status}")


def test_an_unreachable_speaker_is_never_pressed() -> None:
    site = _site()
    site.speakers[DEVICE.ip].reachable = False
    attempt = _presser(site.transport()).press_power(DEVICE)
    assert (attempt.failure, attempt.may_have_pressed) == (PressFailure.NOT_SENT, False)
    assert site.keys == []


def test_the_call_budget_covers_the_press_and_its_release() -> None:
    assert _presser(FakeSite().transport()).call_budget_s == 30.0
