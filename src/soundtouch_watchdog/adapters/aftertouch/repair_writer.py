"""Write the account repair's one request to the AfterTouch service: adopt a speaker's own preset.

The service copies the preset the speaker at ``ip`` holds in ``slot`` into the account's stored
copy (``POST /api/control/devices/<ip>/stored-presets/adopt`` with ``{"slot": n}``) and answers
the copy it then keeps; 409 when the speaker holds nothing in that slot. Built only for a live
account repair (:func:`~soundtouch_watchdog.composition.writer_for`); no read path holds one.

The service's control area is ungated: like every read under ``/api/control``, the adopt sends no
credentials (only ``/api/setup/version`` takes the admin credentials). An answer of 401 or 403 is
therefore its own failure, ``unauthorized``: the service changed, not this one adopt.

A failed adopt says whether the service can have adopted the preset anyway
(:class:`~soundtouch_watchdog.domain.repair_types.AdoptFailure`), by the one rule of
:mod:`soundtouch_watchdog.adapters.http_post` a store and a press follow too: a connect that
failed sent nothing, and a client error is the service refusing the request; an answer that did
not come whole, a server error, any other answer that is not 2xx, or a 2xx that is not a kept
copy leaves it open.
"""

from __future__ import annotations

import time
from http import HTTPStatus
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import httpx2
from pydantic import ValidationError

from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport
from soundtouch_watchdog.adapters.http_body import UNENCODED, Deadline
from soundtouch_watchdog.adapters.http_post import PostFailure, post_once
from soundtouch_watchdog.domain.repair_types import AdoptAttempt, AdoptFailure

from .models import StoredPresetsBody

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from soundtouch_watchdog.adapters.http_post import PostAnswer
    from soundtouch_watchdog.domain.repair_types import RepairWrite

    from .client import ServiceCallLimits

__all__ = ["HttpRepairWriter"]

#: What each answer that is no yes says of an adopt, before the statuses the service gives a
#: meaning of its own (401, 403, 409).
_FAILURES: Final[Mapping[PostFailure, AdoptFailure]] = MappingProxyType(
    {
        PostFailure.NOT_SENT: AdoptFailure.NOT_SENT,
        PostFailure.REFUSED: AdoptFailure.REFUSED,
        PostFailure.UNKNOWN: AdoptFailure.UNKNOWN,
    }
)


class HttpRepairWriter:
    """Adopts presets into the account's copy at the service ``base_url`` (the watchdog's own view of it).

    Examples:
        >>> set(_FAILURES) == set(PostFailure)
        True
    """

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
        answer = self._post(path, slot=write.slot)
        if answer.failure is None:
            return _answered(write, path, answer.body)
        return _not_taken(write, path, answer, answer.failure)

    def _post(self, path: str, *, slot: int) -> PostAnswer:
        deadline = Deadline.after(self._limits.budget_s, clock=self._monotonic)
        transport = self._transport if self._transport is not None else DeadlineTransport()
        with httpx2.Client(timeout=self._timeout_s, transport=transport) as client:
            return post_once(
                lambda: client.stream("POST", self._base + path, json={"slot": slot}, headers=UNENCODED),
                limit=self._limits.max_body_bytes,
                deadline=deadline,
            )


def _failed(write: RepairWrite, failure: AdoptFailure, detail: str) -> AdoptAttempt:
    return AdoptAttempt(write=write, detail=detail, failure=failure)


def _not_taken(write: RepairWrite, path: str, answer: PostAnswer, failure: PostFailure) -> AdoptAttempt:
    if answer.status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        detail = f"POST {path}: HTTP {answer.status}: the service's control area asks for credentials"
        return _failed(write, AdoptFailure.UNAUTHORIZED, detail)
    if answer.status == HTTPStatus.CONFLICT:
        return _failed(write, AdoptFailure.REFUSED, f"the speaker holds nothing in slot {write.slot} (HTTP 409)")
    # A server error, or an answer neither 2xx nor 4xx, can come after the copy changed: what
    # the service kept is read later.
    return _failed(write, _FAILURES[failure], f"POST {path}: {answer.said}")


def _answered(write: RepairWrite, path: str, content: bytes) -> AdoptAttempt:
    # A 2xx that is not a kept copy, or says success false, does not say the copy is unchanged.
    try:
        body = StoredPresetsBody.model_validate_json(content)
    except ValidationError:
        return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: the answer is not a stored copy")
    if not body.success:
        return _failed(write, AdoptFailure.UNKNOWN, f"POST {path}: success false")
    return AdoptAttempt(write=write, detail=f"adopted slot {write.slot}")
