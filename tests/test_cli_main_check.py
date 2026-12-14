"""`check` through the real `main()` entry point: this is what a user's shell actually runs.

`CliRunner.invoke(cli, ...)` (used elsewhere) calls the Click command tree directly and never
exercises `main()`'s `standalone_mode=False` exception handling, so a bug that only shows up
there needs a test that goes through `main()` itself.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

import pytest
from lib_layered_config import Config

from soundtouch_watchdog.adapters.cli.main import main
from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeSpeaker
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

SERVICE = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}


def _factory(site: FakeSite, data: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(site=site), get_config=get_config)


@pytest.fixture
def one_speaker_site() -> FakeSite:
    site = FakeSite()
    site.add_speaker(
        "192.0.2.11",
        FakeSpeaker(
            device_id="F0F000000001",
            name="Speaker 1",
            info=b'<?xml version="1.0"?><info deviceID="F0F000000001"><name>Speaker 1</name>'
            b"<margeAccountUUID>1000001</margeAccountUUID>"
            b"<margeURL>http://192.0.2.11:8000</margeURL></info>",
            presets=b'<?xml version="1.0"?><presets/>',
            sources=b'<?xml version="1.0"?><sources><sourceItem source="LOCAL_INTERNET_RADIO" '
            b'status="READY"/></sources>',
            now_playing=b'<?xml version="1.0"?><nowPlaying source="STANDBY"/>',
            clock_time=b'<?xml version="1.0"?><clockTime utcTime="1790519117"/>',
        ),
    )
    return site


def test_a_fine_check_exits_0_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str], one_speaker_site: FakeSite
) -> None:
    exit_code = main(["check"], services_factory=_factory(one_speaker_site, SERVICE))
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "SystemExit" not in captured.err


def test_findings_exits_1_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str], one_speaker_site: FakeSite
) -> None:
    one_speaker_site.speakers["192.0.2.11"].reachable = False
    exit_code = main(["check"], services_factory=_factory(one_speaker_site, SERVICE))
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "SystemExit" not in captured.err


def test_a_down_service_exits_2_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str], one_speaker_site: FakeSite
) -> None:
    one_speaker_site.service_up = False
    exit_code = main(["check"], services_factory=_factory(one_speaker_site, SERVICE))
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "SystemExit" not in captured.err


def test_a_config_error_exits_78_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str], one_speaker_site: FakeSite
) -> None:
    exit_code = main(["check"], services_factory=_factory(one_speaker_site, {}))
    captured = capsys.readouterr()
    assert exit_code == 78
    assert "watchdog.service_url" in captured.err
    assert "SystemExit" not in captured.err


def test_a_misspelt_setting_exits_78_and_never_prints_systemexit(
    capsys: pytest.CaptureFixture[str], one_speaker_site: FakeSite
) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "timeout": {"speaker_s": 3}}}
    exit_code = main(["check"], services_factory=_factory(one_speaker_site, data))
    captured = capsys.readouterr()
    assert exit_code == 78
    assert "SystemExit" not in captured.err
