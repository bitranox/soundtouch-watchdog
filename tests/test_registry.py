"""The BMX registry check: which advertised services point at a host nobody here uses."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.readings import BmxService
from soundtouch_watchdog.domain.registry import JUDGED_SERVICES, foreign_services

SERVICE = "http://192.0.2.10:8000"
ORION_BASE = "/core02/svc-bmx-adapter-orion/prod/orion"


def _registry(host: str, *, tunein_host: str | None = None) -> tuple[BmxService, ...]:
    return (
        BmxService("TUNEIN", f"{tunein_host or host}/bmx/tunein"),
        BmxService("LOCAL_INTERNET_RADIO", f"{host}{ORION_BASE}"),
    )


def test_the_two_judged_services_are_radio_and_tunein() -> None:
    assert set(JUDGED_SERVICES) == {"LOCAL_INTERNET_RADIO", "TUNEIN"}


def test_a_registry_on_the_configured_service_is_not_foreign() -> None:
    assert foreign_services(_registry(SERVICE), expected_urls=(SERVICE,)) == ()


def test_a_registry_on_another_host_is_foreign_for_both_services() -> None:
    foreign = foreign_services(_registry("http://198.51.100.20:8000"), expected_urls=(SERVICE,))
    assert [s.name for s in foreign] == ["TUNEIN", "LOCAL_INTERNET_RADIO"]


def test_one_foreign_service_is_reported_alone() -> None:
    registry = _registry(SERVICE, tunein_host="http://198.51.100.20:8000")
    assert [s.name for s in foreign_services(registry, expected_urls=(SERVICE,))] == ["TUNEIN"]


def test_another_port_on_the_same_host_is_foreign() -> None:
    foreign = foreign_services(_registry("http://192.0.2.10:8080"), expected_urls=(SERVICE,))
    assert len(foreign) == 2


@pytest.mark.parametrize(
    ("advertised", "configured"),
    [
        ("http://192.0.2.10", "http://192.0.2.10:80"),
        ("HTTP://Service.Example:8000", "http://service.example:8000/"),
        ("https://service.example", "https://service.example:443"),
    ],
)
def test_default_ports_and_host_case_do_not_make_a_host_foreign(advertised: str, configured: str) -> None:
    assert foreign_services(_registry(advertised), expected_urls=(configured,)) == ()


def test_a_bose_cloud_base_is_dns_mode_and_cannot_be_judged() -> None:
    assert foreign_services(_registry("https://content.api.bose.io"), expected_urls=(SERVICE,)) == ()


def test_a_service_other_than_the_two_is_never_judged() -> None:
    registry = (BmxService("SIRIUSXM", "http://198.51.100.20:8000/bmx/siriusxm"),)
    assert foreign_services(registry, expected_urls=(SERVICE,)) == ()


def test_the_address_a_speaker_uses_counts_as_ours() -> None:
    """The watchdog may reach the service by another name than the speakers (a loopback or a
    compose service name); a registry on the speakers' address is still the service's own."""
    foreign = foreign_services(
        _registry("http://192.0.2.10:8000"), expected_urls=("http://127.0.0.1:8000", "http://192.0.2.10:8000")
    )
    assert foreign == ()


def test_an_empty_base_url_is_foreign() -> None:
    registry = (BmxService("LOCAL_INTERNET_RADIO", ""),)
    assert [s.name for s in foreign_services(registry, expected_urls=(SERVICE,))] == ["LOCAL_INTERNET_RADIO"]


def test_nothing_to_compare_with_judges_nothing() -> None:
    assert foreign_services(_registry("http://198.51.100.20:8000"), expected_urls=("",)) == ()


def test_an_invalid_port_reads_as_foreign_not_a_crash() -> None:
    registry = (BmxService("TUNEIN", "http://192.0.2.10:99999/bmx/tunein"),)
    assert [s.name for s in foreign_services(registry, expected_urls=(SERVICE,))] == ["TUNEIN"]


def test_another_scheme_on_the_same_host_and_port_is_foreign() -> None:
    # A speaker told https tries TLS on a plain-http port; repair planning refuses it too.
    foreign = foreign_services(_registry("https://192.0.2.10:8000"), expected_urls=(SERVICE,))
    assert len(foreign) == 2


def test_a_bose_host_only_one_url_parser_sees_is_judged_not_excused() -> None:
    # urllib reads content.api.bose.io after the backslash-at, pydantic reads 192.0.2.10: a base
    # URL two parsers read apart names no origin, so it is not excused as DNS mode.
    registry = (BmxService("LOCAL_INTERNET_RADIO", f"http://192.0.2.10:8000{chr(92)}@content.api.bose.io{ORION_BASE}"),)
    assert [s.name for s in foreign_services(registry, expected_urls=(SERVICE,))] == ["LOCAL_INTERNET_RADIO"]
