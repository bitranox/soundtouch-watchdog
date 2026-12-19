"""The check command end to end: real CLI, real adapters, in-process site."""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

import pydantic_core
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeStream, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

SERVICE = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}
SETTINGS = WatchdogSettings(service_url="http://192.0.2.10:8000")
NOW = 1_790_519_120


def _factory(site: FakeSite, data: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(site=site), get_config=get_config)


def _all_streams(site: FakeSite) -> set[str]:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return {p.stream for d in access.service.devices().devices for p in access.speakers.read(d).presets if p.stream}


def test_a_healthy_site_exits_0_and_prints_one_line_per_speaker(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, SERVICE))
    assert result.exit_code == 0, result.output
    assert "Speaker 1" in result.output
    assert "Speaker 2" in result.output
    assert "unregistered" in result.output


def test_json_is_one_envelope_on_stdout(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 0
    assert envelope["ok"] is True
    assert envelope["command"] == "check"
    assert envelope["skipped"] == ["stations"]
    assert {s["name"] for s in envelope["data"]["speakers"]} == {"Speaker 1", "Speaker 2"}
    assert [f["kind"] for f in envelope["data"]["findings"]] == [
        "absolute-location",
        "absolute-location",
        "unregistered",
    ]
    assert not any(f["alerts"] for f in envelope["data"]["findings"])
    assert envelope["data"]["service"]["version"] == "v0.137.1"
    assert envelope["data"]["service"]["url"] == "http://192.0.2.10:8000"
    assert [s["name"] for s in envelope["data"]["service"]["registry"]] == ["TUNEIN", "LOCAL_INTERNET_RADIO"]


def test_json_says_null_for_an_unread_registry_and_reports_it_as_a_finding(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    home_site.registry = None
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 1
    assert envelope["data"]["service"]["registry"] is None
    kinds = [finding["kind"] for finding in envelope["data"]["findings"]]
    assert "registry-unreadable" in kinds


def test_stations_passed_gives_an_empty_skipped_list(cli_runner: CliRunner, home_site: FakeSite) -> None:
    for stream in _all_streams(home_site):
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json", "--stations"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 0
    assert envelope["skipped"] == []


def test_findings_exit_1_and_name_the_fix(cli_runner: CliRunner, home_site: FakeSite) -> None:
    home_site.speakers["192.0.2.11"].reachable = False
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, SERVICE))
    assert result.exit_code == 1
    assert "unreachable" in result.output
    assert "power and network" in result.output


def test_findings_json_ok_is_false(cli_runner: CliRunner, home_site: FakeSite) -> None:
    home_site.speakers["192.0.2.11"].reachable = False
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 1
    assert envelope["ok"] is False
    assert envelope["data"]["verdict"] == "findings"
    assert "unreachable" in {f["kind"] for f in envelope["data"]["findings"]}


def test_a_down_service_exits_2(cli_runner: CliRunner, home_site: FakeSite) -> None:
    home_site.service_up = False
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 2
    assert envelope["ok"] is False
    assert envelope["data"]["verdict"] == "unknown"


def test_an_empty_device_list_exits_2_and_says_why_in_both_formats(cli_runner: CliRunner) -> None:
    """C1 decision 5 through the real CLI: zero speakers is 'could not tell', never 'fine'."""
    as_json = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(FakeSite(), SERVICE))
    envelope = pydantic_core.from_json(as_json.stdout)
    assert as_json.exit_code == 2
    assert envelope["ok"] is False
    assert envelope["data"]["verdict"] == "unknown"
    assert envelope["data"]["reason"] == "the service lists no speakers"
    as_table = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(FakeSite(), SERVICE))
    assert as_table.exit_code == 2
    assert "could not tell: the service lists no speakers" in as_table.output


def test_an_unset_service_url_is_a_config_error(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, {}))
    assert result.exit_code == 78
    assert "watchdog.service_url" in result.stderr


def test_admin_auth_reaches_only_the_version_endpoint(cli_runner: CliRunner, home_site: FakeSite) -> None:
    """The devices list and health check must not carry the admin credentials `version` needs."""
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "admin": {"username": "admin", "password": "secret"}}}
    cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, data))
    auth_by_path = dict(home_site.request_auth)
    assert auth_by_path.get("/api/setup/version") == "Basic YWRtaW46c2VjcmV0"
    assert not auth_by_path.get("/api/control/devices")
    assert not auth_by_path.get("/health")


def test_a_misspelt_setting_is_a_config_error_naming_the_key(cli_runner: CliRunner, home_site: FakeSite) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "timeout": {"speaker_s": 3}}}
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, data))
    assert result.exit_code == 78
    assert "timeout" in result.stderr
    assert "pydantic" not in result.stderr


def test_the_old_start_message_key_is_a_config_error_naming_where_it_moved(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "heartbeat": {"start_message": False}}}
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, data))
    assert result.exit_code == 78
    envelope = pydantic_core.from_json(result.stdout)
    assert "set start in [watchdog.messages.email]" in envelope["error"]["problems"][0]["message"]


def test_an_ssh_key_left_in_the_clock_repair_table_is_a_config_error_naming_where_it_moved(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "repair": {"clock": {"ssh_user": "root"}}}}
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, data))
    assert result.exit_code == 78
    envelope = pydantic_core.from_json(result.stdout)
    assert "ssh_user has moved: set user in [watchdog.ssh] instead" in envelope["error"]["problems"][0]["message"]


def test_an_unreadable_device_key_alerts_and_still_reads_the_other_speaker(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    """A device key that is not an IP address must not vanish silently: it must alert, and the
    rest of the site must still be read."""
    home_site.devices_body = json.dumps(
        {
            "success": True,
            "data": {
                "192.0.2.11\n": {"info": {"device_id": "F0F000000009", "name": "Bad"}},
                "192.0.2.12": {"info": {"device_id": "F0F00000000D", "name": "Speaker 2"}},
            },
        }
    ).encode()
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = pydantic_core.from_json(result.stdout)
    assert result.exit_code == 1
    assert envelope["ok"] is False
    kinds = [f["kind"] for f in envelope["data"]["findings"]]
    assert "device-entry-unreadable" in kinds
    assert {s["name"] for s in envelope["data"]["speakers"]} == {"Speaker 2"}


def test_json_carries_a_name_s_format_characters_escaped_not_deleted(
    cli_runner: CliRunner, home_site: FakeSite
) -> None:
    """A JSON consumer gets the name the service holds; no raw format character reaches the terminal."""
    name = "Fam\u00adily \U0001f468\u200d\U0001f469\u200d\U0001f467"
    entries: dict[str, dict[str, object]] = {
        ip: {"info": {"device_id": speaker.device_id, "name": name if index == 0 else speaker.name}}
        for index, (ip, speaker) in enumerate(home_site.speakers.items())
    }
    home_site.list_devices(entries)

    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))

    envelope = pydantic_core.from_json(result.stdout)
    assert name in {s["name"] for s in envelope["data"]["speakers"]}
    assert "\u00ad" not in result.stdout
    assert "\u200d" not in result.stdout
