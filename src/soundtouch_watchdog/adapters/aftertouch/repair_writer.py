"""Write the account repair's one request to the AfterTouch service: adopt a speaker's own preset.

The service copies the preset the speaker at ``ip`` holds in ``slot`` into the account's stored
copy (``POST /api/control/devices/<ip>/stored-presets/adopt`` with ``{"slot": n}``) and answers
the copy it then keeps; 409 when the speaker holds nothing in that slot. Built only for a live
account repair (:func:`~soundtouch_watchdog.composition.writer_for`); no read path holds one.

The service's control area is ungated: like every read under ``/api/control``, the adopt sends no
credentials (only ``/api/setup/version`` takes the admin credentials). An answer of 401 or 403 is
therefore its own failure, ``unauthorized``: the service changed, not this one adopt.

A failed adopt says whether the service can have adopted the preset anyway
(:class:`~soundtouch_watchdog.domain.repair_types.AdoptFailure`): a connect that failed sent
nothing, and a client error is the service refusing the request; only an answer that did not come
whole, a server error or an answer that is not a kept copy leaves it open.
"""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2
from pydantic import ValidationError

from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport, bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.domain.repair_types import AdoptAttempt, AdoptFailure
from soundtouch_watchdog.domain.text import exception_text

from .models import StoredPresetsBody

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.repair_types import RepairWrite

    from .client import ServiceCallLimits

__all__ = ["HttpRepairWriter"]


class HttpRepairWriter:
    """Adopts presets into the account's copy at the service ``base_url`` (the watchdog's own view of it)."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float,
        limits: ServiceCallLimits,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep where the service is and what bounds each call.

        Args:
            base_url: The service as this host reaches it (``service_url``).
            timeout_s: The client's per-read timeout.
            limits: The overall deadline and the largest body of one call.
            transport: The HTTP transport; the deadline-bounded one when ``None`` (a test passes
                ``FakeSite.transport()``).
            clock: The monotonic clock the deadline is measured on.
        """
        self._base = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._limits = limits
        self._transport = transport
        self._monotonic = clock

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`adopt` takes, everything included."""
        return self._limits.budget_s

    def adopt(self, write: RepairWrite) -> AdoptAttempt:
        """Ask the service once to adopt ``write.slot`` from ``write.device``; never raises for a failure.

        Args:
            write: The adopt to send.

        Returns:
            The attempt: a success when the service answered with the copy it keeps, else why not
            and whether the service can have adopted it anyway.
        """
        path = f"/api/control/devices/{write.device.ip}/stored-presets/adopt"
        try:
            status, content = self._post(path, slot=write.slot)
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            # No connection was made: not one byte of the request reached the service.
            return _failed(write, AdoptFailure.NOT_SENT, f"POST {path}: {exception_text(exc)}")
        except (BodyRefusedError, httpx2.HTTPError) as exc:
            return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: {exception_text(exc)}")
        return _status(write, path, status, content)

    def _post(self, path: str, *, slot: int) -> tuple[int, bytes]:
        deadline = Deadline.after(self._limits.budget_s, clock=self._monotonic)
        transport = self._transport if self._transport is not None else DeadlineTransport()
        with (
            httpx2.Client(timeout=self._timeout_s, transport=transport) as client,
            bounded_by(deadline),
            client.stream("POST", self._base + path, json={"slot": slot}, headers=UNENCODED) as response,
        ):
            content = read_capped(response, limit=self._limits.max_body_bytes, deadline=deadline)
            return response.status_code, content


def _failed(write: RepairWrite, failure: AdoptFailure, detail: str) -> AdoptAttempt:
    return AdoptAttempt(write=write, detail=detail, failure=failure)


def _status(write: RepairWrite, path: str, status: int, content: bytes) -> AdoptAttempt:
    if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        detail = f"POST {path}: HTTP {status}: the service's control area asks for credentials"
        return _failed(write, AdoptFailure.UNAUTHORIZED, detail)
    if status == HTTPStatus.CONFLICT:
        return _failed(write, AdoptFailure.REFUSED, f"the speaker holds nothing in slot {write.slot} (HTTP 409)")
    if HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
        return _failed(write, AdoptFailure.REFUSED, f"POST {path}: HTTP {status}")
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        # A server error can come after the copy changed: what the service kept is read later.
        return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: HTTP {status}")
    return _answered(write, path, content)


def _answered(write: RepairWrite, path: str, content: bytes) -> AdoptAttempt:
    # A 2xx that is not a kept copy, or says success false, does not say the copy is unchanged.
    try:
        body = StoredPresetsBody.model_validate_json(content)
    except ValidationError:
        return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: the answer is not a stored copy")
    if not body.success:
        return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: success false")
    return AdoptAttempt(write=write, detail=f"adopted slot {write.slot}")
