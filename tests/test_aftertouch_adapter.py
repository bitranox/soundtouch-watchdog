"""AfterTouch adapter: parse the real service bodies and map every failure to a typed error."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.aftertouch.client import AfterTouchClient, ServiceCallLimits
from soundtouch_watchdog.adapters.config.watchdog import Timeouts
from soundtouch_watchdog.domain.errors import ServiceAuthRequiredError, ServiceUnavailableError
from soundtouch_watchdog.domain.readings import RowVerdict

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

LIMITS = Timeouts()
LIMIT = LIMITS.service_max_bytes

FIXTURES = Path(__file__).parent / "fixtures" / "service"
BASE = "http://192.0.2.10:8000"


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _client(
    handle: Callable[[httpx2.Request], httpx2.Response],
    *,
    auth: tuple[str, str] | None = None,
    max_body_bytes: int = LIMIT,
) -> AfterTouchClient:
    return AfterTouchClient(
        httpx2.Client(transport=httpx2.MockTransport(handle)),
        base_url=BASE,
        auth=auth,
        limits=ServiceCallLimits(budget_s=LIMITS.service_call_budget_s, max_body_bytes=max_body_bytes),
    )


def _routes(routes: dict[str, tuple[int, bytes]], *, max_body_bytes: int = LIMIT) -> AfterTouchClient:
    def handle(request: httpx2.Request) -> httpx2.Response:
        status, body = routes.get(request.url.path, (404, b'{"success":false}'))
        return httpx2.Response(status, content=body)

    return _client(handle, max_body_bytes=max_body_bytes)


def test_liveness_accepts_the_real_health_body() -> None:
    _routes({"/health": (200, _body("health.json"))}).liveness()


def test_liveness_raises_when_the_service_refuses() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    with pytest.raises(ServiceUnavailableError, match="refused"):
        _client(refuse).liveness()


def test_version_comes_from_the_setup_endpoint() -> None:
    assert _routes({"/api/setup/version": (200, _body("version.json"))}).version() == "v0.137.1"


@pytest.mark.parametrize("status", [401, 404, 500])
def test_an_unreadable_version_is_empty_not_an_error(status: int) -> None:
    assert _routes({"/api/setup/version": (status, b"")}).version() == ""


def test_the_registry_lists_every_advertised_service() -> None:
    registry = _routes({"/bmx/registry/v1/services": (200, _body("registry_ok.json"))}).registry()
    assert registry is not None
    assert [(s.name, s.base_url) for s in registry] == [
        ("TUNEIN", "http://192.0.2.10:8000/bmx/tunein"),
        ("LOCAL_INTERNET_RADIO", "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion"),
        ("SIRIUSXM", "http://192.0.2.10:8000/bmx/siriusxm"),
    ]


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [(404, b"", "404"), (401, b"", "401"), (500, b"", "HTTP 500"), (200, b"not json", "unexpected body")],
)
def test_an_unreadable_registry_raises_naming_why(status: int, body: bytes, reason: str) -> None:
    # The reason reaches the registry-unreadable finding's detail; the reading, not the adapter,
    # decides that an unreadable registry does not fail the pass.
    with pytest.raises(ServiceUnavailableError, match=reason):
        _routes({"/bmx/registry/v1/services": (status, body)}).registry()


@pytest.mark.parametrize("body", [b"{}", b'{"error": "starting"}'])
def test_a_json_object_without_the_services_list_is_not_the_registry(body: bytes) -> None:
    # A starting or misrouted web app answers 200 with some other object. Read as an empty
    # registry it would be reported as both entries missing, with the wrong fix and threshold.
    with pytest.raises(ServiceUnavailableError, match=r"unexpected body \(bmx_services: "):
        _routes({"/bmx/registry/v1/services": (200, body)}).registry()


def test_an_empty_services_list_is_a_registry_that_advertises_nothing() -> None:
    assert _routes({"/bmx/registry/v1/services": (200, b'{"bmx_services": []}')}).registry() == ()


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("path", ["/bmx/registry/v1/services", "/api/control/devices"])
def test_a_refusal_of_a_request_sent_without_credentials_names_no_credential_setting(path: str, status: int) -> None:
    # Both are read without credentials, so setting watchdog.admin would change nothing; the
    # reason is the refusal itself.
    client = _routes({path: (status, b"")})
    read = client.registry if path.startswith("/bmx") else client.devices
    with pytest.raises(ServiceUnavailableError, match=f"^GET {path}: HTTP {status}") as caught:
        read()
    assert "watchdog.admin" not in str(caught.value)


def test_the_registry_is_read_without_credentials() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx2.Response(200, content=_body("registry_ok.json"))

    _client(handle, auth=("admin", "secret")).registry()
    assert seen == [""]


def test_the_client_names_the_url_it_reaches_the_service_at() -> None:
    assert (
        AfterTouchClient(
            httpx2.Client(),
            base_url=BASE + "/",
            limits=ServiceCallLimits(budget_s=LIMITS.service_call_budget_s, max_body_bytes=LIMIT),
        ).base_url
        == BASE
    )


def test_the_player_device_list_is_keyed_by_ip() -> None:
    listing = _routes({"/api/control/devices": (200, _body("control_devices_home.json"))}).devices()
    assert len(listing.devices) == 6
    assert all(d.ip.startswith("192.0.2.") for d in listing.devices)
    assert all(d.device_id.startswith("F0F0") for d in listing.devices)
    assert all(d.name.startswith("Speaker ") for d in listing.devices)
    assert listing.unreadable == ()


def test_a_401_on_the_device_list_is_an_auth_error() -> None:
    with pytest.raises(ServiceAuthRequiredError):
        _routes({"/api/control/devices": (401, b"")}).devices()


def test_an_unexpected_body_names_the_endpoint_not_the_validator() -> None:
    with pytest.raises(ServiceUnavailableError, match=r"^GET /api/control/devices: unexpected body") as caught:
        _routes({"/api/control/devices": (200, b'{"success":true,"data":[1,2]}')}).devices()
    assert "pydantic" not in str(caught.value)


def test_an_oversized_body_is_refused() -> None:
    huge = b'{"success":true,"data":{}' + b" " * LIMIT + b"}"
    with pytest.raises(ServiceUnavailableError, match="bytes"):
        _routes({"/api/control/devices": (200, huge)}).devices()


def test_the_body_limit_follows_its_setting() -> None:
    body = _body("control_devices_home.json") + b" " * 70_000
    routes = {"/api/control/devices": (200, body)}
    with pytest.raises(ServiceUnavailableError, match="bytes"):
        _routes(routes, max_body_bytes=65_536).devices()
    assert len(_routes(routes, max_body_bytes=LIMIT).devices().devices) == 6


def test_an_oversized_streamed_body_is_refused_without_being_drained() -> None:
    # A generator body with no Content-Length: a buffered read (response.content) drains it
    # entirely before any length check runs, while a streaming read must stop early. Count the
    # bytes actually yielded and require it stays at or just above the limit, never the full size.
    chunk_size = 65_536
    total_chunks = (LIMIT // chunk_size) * 4
    yielded = 0

    def chunks() -> Iterator[bytes]:
        nonlocal yielded
        for _ in range(total_chunks):
            yielded += chunk_size
            yield b" " * chunk_size

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=chunks())

    with pytest.raises(ServiceUnavailableError, match="bytes"):
        _client(handle).devices()
    assert yielded <= LIMIT + chunk_size


def test_stored_rows_of_an_agreeing_speaker() -> None:
    rows = _routes({"/api/control/devices/192.0.2.11/stored-presets/": (200, _body("stored_agrees.json"))}).stored_rows(
        "192.0.2.11"
    )
    assert rows is not None
    assert [(r.slot, r.verdict) for r in rows] == [(s, RowVerdict.OK) for s in range(1, 7)]


def test_stored_rows_keep_a_no_slot_row() -> None:
    rows = _routes(
        {"/api/control/devices/192.0.2.11/stored-presets/": (200, _body("stored_no_slot_row.json"))}
    ).stored_rows("192.0.2.11")
    assert rows is not None
    assert rows[-1].verdict is RowVerdict.NO_SLOT
    assert rows[-1].slot == 0


def test_the_firmware_20_capture_has_no_rows() -> None:
    rows = _routes(
        {"/api/control/devices/192.0.2.12/stored-presets/": (200, _body("stored_fw20_rows_empty.json"))}
    ).stored_rows("192.0.2.12")
    assert rows == ()


def test_an_ip_the_player_does_not_know_is_not_comparable() -> None:
    assert _routes({}).stored_rows("192.0.2.99") is None


def test_basic_auth_is_sent_when_configured() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx2.Response(200, content=_body("version.json"))

    _client(handle, auth=("admin", "secret")).version()
    assert seen == ["Basic YWRtaW46c2VjcmV0"]


def test_basic_auth_is_sent_only_for_the_version_request() -> None:
    """The settings docstring says admin credentials are only needed to read the version."""
    seen: dict[str, str] = {}

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen[request.url.path] = request.headers.get("authorization", "")
        if request.url.path == "/api/setup/version":
            return httpx2.Response(200, content=_body("version.json"))
        if request.url.path == "/health":
            return httpx2.Response(200, content=_body("health.json"))
        return httpx2.Response(200, content=_body("control_devices_home.json"))

    client = _client(handle, auth=("admin", "secret"))
    client.liveness()
    client.devices()
    client.version()

    assert seen["/api/setup/version"] == "Basic YWRtaW46c2VjcmV0"
    assert seen["/health"] == ""
    assert seen["/api/control/devices"] == ""


def test_a_success_false_device_list_is_treated_as_unavailable() -> None:
    """A 200 with `success: false` must not read as zero devices, checked."""
    body = b'{"success":false,"data":{}}'
    with pytest.raises(ServiceUnavailableError, match="success false"):
        _routes({"/api/control/devices": (200, body)}).devices()


def test_a_success_false_stored_presets_answer_is_treated_as_unavailable() -> None:
    body = b'{"success":false,"data":{"available":false,"rows":[]}}'
    with pytest.raises(ServiceUnavailableError, match="success false"):
        _routes({"/api/control/devices/192.0.2.11/stored-presets/": (200, body)}).stored_rows("192.0.2.11")


def test_a_device_key_that_is_not_an_ip_address_is_skipped_not_a_crash() -> None:
    """A device key holding e.g. a stray newline must not abort the whole device list."""
    body = (
        b'{"success":true,"data":{'
        b'"192.0.2.11\\n":{"info":{"device_id":"F0F000000009","name":"Bad"}},'
        b'"192.0.2.12":{"info":{"device_id":"F0F000000002","name":"Speaker 2"}}'
        b"}}"
    )
    listing = _routes({"/api/control/devices": (200, body)}).devices()
    assert [d.ip for d in listing.devices] == ["192.0.2.12"]
    assert listing.unreadable == ("192.0.2.11\n",)


def test_devices_sort_by_the_parsed_address_not_the_string() -> None:
    """String order puts 192.0.2.10 before 192.0.2.9; address order must not."""
    body = (
        b'{"success":true,"data":{'
        b'"192.0.2.10":{"info":{"device_id":"F0F000000010","name":"Ten"}},'
        b'"192.0.2.9":{"info":{"device_id":"F0F000000009","name":"Nine"}}'
        b"}}"
    )
    listing = _routes({"/api/control/devices": (200, body)}).devices()
    assert [d.ip for d in listing.devices] == ["192.0.2.9", "192.0.2.10"]


def test_devices_sort_ipv4_before_ipv6_without_raising() -> None:
    """ipaddress refuses to order IPv4 against IPv6; sort by (version, address) instead."""
    body = (
        b'{"success":true,"data":{'
        b'"2001:db8::1":{"info":{"device_id":"F0F000000011","name":"Six"}},'
        b'"192.0.2.11":{"info":{"device_id":"F0F000000010","name":"Four"}}'
        b"}}"
    )
    listing = _routes({"/api/control/devices": (200, body)}).devices()
    assert [d.ip for d in listing.devices] == ["192.0.2.11", "2001:db8::1"]
