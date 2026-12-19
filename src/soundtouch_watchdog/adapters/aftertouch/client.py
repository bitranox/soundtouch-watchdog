"""Read the AfterTouch service over its ungated HTTP endpoints."""

from __future__ import annotations

import ipaddress
import logging
import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2
from pydantic import BaseModel, ValidationError

from soundtouch_watchdog.adapters.deadline_transport import bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.domain.errors import ServiceAuthRequiredError, ServiceUnavailableError
from soundtouch_watchdog.domain.readings import BmxService, DeviceListing, DeviceRef, RowVerdict, StoredRow
from soundtouch_watchdog.domain.text import exception_text

from .models import BmxRegistryBody, ControlDevice, ControlDevicesBody, HealthBody, StoredPresetsBody, VersionBody

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["AfterTouchClient", "ServiceCallLimits"]

logger = logging.getLogger(__name__)

_REGISTRY_PATH = "/bmx/registry/v1/services"

_IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class _NotFoundError(ServiceUnavailableError):
    """404: the path, or the device in it, is unknown to the service."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceCallLimits:
    """What bounds one service call beyond the client's per-read timeout.

    Attributes:
        budget_s: The overall deadline of one call (``timeouts.service_call_budget_s``).
        max_body_bytes: The largest body one call may return (``timeouts.service_max_bytes``).
    """

    budget_s: float
    max_body_bytes: int


class AfterTouchClient:
    """One service, reached at ``base_url`` from the watchdog's host."""

    def __init__(
        self,
        client: httpx2.Client,
        *,
        base_url: str,
        auth: tuple[str, str] | None = None,
        limits: ServiceCallLimits,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the client, the optional Basic credentials for admin-gated endpoints, and the limits
        of each call: its overall deadline (the client's timeout bounds only each read) and its
        largest body."""
        self._client = client
        self._base = base_url.rstrip("/")
        self._auth = auth
        self._limits = limits
        self._monotonic = clock

    @property
    def base_url(self) -> str:
        """The URL this watchdog reaches the service at, without a trailing slash."""
        return self._base

    def registry(self) -> tuple[BmxService, ...]:
        """The services the BMX registry advertises to speakers.

        Read without credentials (the speakers read it the same way). Raises
        ServiceUnavailableError, naming why, when the registry cannot be fetched or parsed: the
        reading records that reason, and an answering service whose registry stays unreadable is
        a finding of its own (``registry-unreadable``).
        """
        body = self._get(_REGISTRY_PATH, BmxRegistryBody)
        return tuple(BmxService(name=entry.service_id.name, base_url=entry.base_url) for entry in body.bmx_services)

    def liveness(self) -> None:
        """Raise ServiceUnavailableError unless ``/health`` answers ``up``."""
        body = self._get("/health", HealthBody)
        if body.status != "up":
            raise ServiceUnavailableError(f"GET /health: status {body.status!r}")

    def version(self) -> str:
        """The service's release, or ``""`` when it cannot be read (gated, missing, broken).

        Admin credentials are sent only for this request: it is the one endpoint the settings
        docstring says needs them, and every other request stays unauthenticated.
        """
        try:
            return self._get("/api/setup/version", VersionBody, use_auth=True).version
        except ServiceUnavailableError:
            return ""

    def devices(self) -> DeviceListing:
        """The speakers the service's player holds, keyed by IP.

        A key the service did not answer ``success: true`` for cannot be trusted at all, so it
        raises the same as an unreadable body. A key that is not a valid IP address (for example
        one carrying a stray newline) is skipped rather than aborting the whole pass: it cannot
        name a real speaker, and every other entry is still worth reading, but its raw key is
        carried in ``DeviceListing.unreadable`` so the caller can report it rather than drop it
        silently. Sorted by the parsed address, not the string, so ``192.0.2.9`` does not sort
        after ``192.0.2.10``; sorted by address family first, since ``ipaddress`` refuses to
        order an IPv4 address against an IPv6 one.
        """
        body = self._get("/api/control/devices", ControlDevicesBody)
        if not body.success:
            raise ServiceUnavailableError("GET /api/control/devices: success false")
        parsed: list[tuple[_IpAddress, str, ControlDevice]] = []
        unreadable: list[str] = []
        for ip, entry in body.data.items():
            try:
                address = ipaddress.ip_address(ip)
            except ValueError:
                logger.warning("GET /api/control/devices: skipping a device keyed by an invalid IP %r", ip)
                unreadable.append(ip)
                continue
            parsed.append((address, ip, entry))
        devices = tuple(
            DeviceRef(
                ip=ip,
                device_id=(entry.info.device_id if entry.info else "") or ip,
                name=(entry.info.name if entry.info else "") or ip,
            )
            for _, ip, entry in sorted(parsed, key=lambda item: (item[0].version, item[0]))
        )
        return DeviceListing(devices=devices, unreadable=tuple(unreadable))

    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None:
        """The rows the service stores for one speaker, or None when they cannot be compared."""
        try:
            body = self._get(f"/api/control/devices/{ip}/stored-presets/", StoredPresetsBody)
        except _NotFoundError:
            return None
        if not body.success:
            raise ServiceUnavailableError(f"GET /api/control/devices/{ip}/stored-presets/: success false")
        if not body.data.available:
            return None
        return tuple(
            StoredRow(
                index=row.index,
                slot=row.slot,
                verdict=RowVerdict.parse(row.verdict),
                location=row.location,
                name=row.name,
            )
            for row in body.data.rows
        )

    def _get[M: BaseModel](self, path: str, model: type[M], *, use_auth: bool = False) -> M:
        auth = self._auth if use_auth else None
        deadline = Deadline.after(self._limits.budget_s, clock=self._monotonic)
        try:
            with (
                bounded_by(deadline),
                self._client.stream("GET", self._base + path, auth=auth, headers=UNENCODED) as response,
            ):
                _raise_for_status(path, response.status_code, sent_credentials=auth is not None)
                content = read_capped(response, limit=self._limits.max_body_bytes, deadline=deadline)
        except BodyRefusedError as exc:
            raise ServiceUnavailableError(f"GET {path}: {exception_text(exc)}") from exc
        except httpx2.HTTPError as exc:
            raise ServiceUnavailableError(f"GET {path}: {exception_text(exc)}") from exc
        try:
            return model.model_validate_json(content)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:3])
            raise ServiceUnavailableError(f"GET {path}: unexpected body ({problems})") from exc


def _raise_for_status(path: str, status: int, *, sent_credentials: bool) -> None:
    # watchdog.admin is named only where it is sent: a request made without credentials is
    # refused whatever that setting holds, so the refusal itself is the reason.
    if status == HTTPStatus.UNAUTHORIZED and sent_credentials:
        raise ServiceAuthRequiredError(f"GET {path}: 401, the admin area needs credentials (watchdog.admin)")
    if status == HTTPStatus.UNAUTHORIZED:
        raise ServiceAuthRequiredError(f"GET {path}: HTTP 401, refused to a request sent without credentials")
    if status == HTTPStatus.NOT_FOUND:
        raise _NotFoundError(f"GET {path}: 404")
    if status >= HTTPStatus.BAD_REQUEST:
        raise ServiceUnavailableError(f"GET {path}: HTTP {status}")
