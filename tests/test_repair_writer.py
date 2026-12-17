"""The account repair's one write: an adopt POSTed to the service, and who may hold a writer at all.

Only a live account repair gets a writer (both switches off dry run, ``account-short`` repaired),
and nothing a read path holds can write (G13a, G14a, G29). The writer reaches the service at
``service_url``, the watchdog's own view of it, and never raises for a failed adopt: a refusal,
an HTTP error or an unreachable service is an attempt that did not succeed, saying why and whether
the service can have adopted it anyway. One adopt is bounded like every service call: by the call
budget, on the socket as well as on the body, and by the largest body a call may answer.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx2
import pytest

from soundtouch_watchdog.adapters.aftertouch.client import ServiceCallLimits
from soundtouch_watchdog.adapters.aftertouch.repair_writer import HttpRepairWriter
from soundtouch_watchdog.adapters.config.watchdog import AccountRepairSettings, RepairSettings, WatchdogSettings
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    SERVICE,
    STREAMS,
    TARGET,
    orion_preset,
    orion_rows,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.composition import writer_for
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.repair_types import AdoptAttempt, AdoptFailure, RepairAction, RepairWrite

if TYPE_CHECKING:
    from collections.abc import Iterator

ADOPT_URL = f"POST {SERVICE}/api/control/devices/{TARGET.ip}/stored-presets/adopt"
LIMITS = ServiceCallLimits(budget_s=30.0, max_body_bytes=65_536)
WHOLE = stored_body(orion_rows())


def _write(slot: int = 3) -> RepairWrite:
    preset = orion_preset(slot, STREAMS[slot - 1])
    return RepairWrite(
        action=RepairAction.ADOPT,
        device=TARGET,
        slot=slot,
        location=preset.location,
        name=preset.name,
    )


def _writer(site: FakeSite) -> HttpRepairWriter:
    return HttpRepairWriter(SERVICE, timeout_s=5.0, limits=LIMITS, transport=site.transport())


def test_an_adopt_posts_the_slot_and_the_service_keeps_what_it_was_scripted_to() -> None:
    site = FakeSite(SERVICE)
    site.stored[TARGET.ip] = stored_body(orion_rows(3))
    site.adopt(TARGET.ip, then={TARGET.ip: WHOLE})
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure, attempt.write) == (True, None, _write())
    assert site.requests == [ADOPT_URL]
    assert site.adopted == [(TARGET.ip, 3)]
    assert site.stored[TARGET.ip] == WHOLE


def test_an_adopt_the_service_ignores_still_answers_and_keeps_nothing() -> None:
    # Whether the copy held is the next regular pass's to judge: the attempt only says the
    # service took the request.
    site = FakeSite(SERVICE)
    site.stored[TARGET.ip] = stored_body(orion_rows(3))
    site.adopt(TARGET.ip)
    assert _writer(site).adopt(_write()).ok is True
    assert site.stored[TARGET.ip] == stored_body(orion_rows(3))


PATH = f"/api/control/devices/{TARGET.ip}/stored-presets/adopt"


def test_a_409_is_refused_naming_the_slot_the_speaker_does_not_hold() -> None:
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, status=409)
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.REFUSED)
    assert attempt.detail == "the speaker holds nothing in slot 3 (HTTP 409)"


@pytest.mark.parametrize(
    ("status", "failure"),
    [(400, AdoptFailure.REFUSED), (404, AdoptFailure.REFUSED), (500, AdoptFailure.UNKNOWN)],
)
def test_an_http_error_names_the_status_and_whether_the_service_may_have_adopted(
    status: int, failure: AdoptFailure
) -> None:
    # A client error is the service refusing the request: it adopted nothing. A server error
    # may have come after the copy changed, so a later read judges what it kept.
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, status=status)
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, failure)
    assert attempt.detail == f"POST {PATH}: HTTP {status}"


@pytest.mark.parametrize("status", [102, 303, 307], ids=["informational", "see-other", "temporary-redirect"])
def test_a_1xx_or_3xx_answer_names_its_status_and_may_have_adopted(status: int) -> None:
    # Neither is the service's answer to the adopt, nor a refusal: a 303 is the answer to a POST
    # already acted on, so what the service kept is read later. Its body is never read as a copy.
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, status=status)
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert attempt.detail == f"POST {PATH}: HTTP {status}"


@pytest.mark.parametrize("status", [401, 403])
def test_a_control_area_that_asks_for_credentials_is_its_own_failure(status: int) -> None:
    # The service's control area takes no credentials today; an answer asking for them means the
    # service changed, which is not a refusal of this one adopt.
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, status=status)
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNAUTHORIZED)
    assert attempt.detail == f"POST {PATH}: HTTP {status}: the service's control area asks for credentials"


def test_an_unreachable_service_is_an_adopt_never_sent() -> None:
    site = FakeSite(SERVICE)
    site.service_up = False
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.NOT_SENT)
    assert attempt.detail == f"POST {PATH}: connection refused"


def test_a_port_nobody_listens_on_is_an_adopt_never_sent() -> None:
    # Through the production transport: the connect is refused before any byte of the request.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    writer = HttpRepairWriter(f"http://127.0.0.1:{port}", timeout_s=2.0, limits=LIMITS)
    attempt = writer.adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.NOT_SENT)


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (b"not json", "the answer is not a stored copy"),
        (b'{"success":false,"data":{"available":false}}', "success false"),
    ],
    ids=["not-a-stored-copy", "success-false"],
)
def test_an_answer_that_is_not_a_kept_copy_may_have_been_adopted(answer: bytes, detail: str) -> None:
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, then={TARGET.ip: answer})
    attempt = _writer(site).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert attempt.detail == f"POST {PATH}: {detail}"


@pytest.mark.parametrize(
    ("failure", "may_have_written"),
    [(None, True), *((f, f is AdoptFailure.UNKNOWN) for f in AdoptFailure)],
    ids=["ok", *(f.value for f in AdoptFailure)],
)
def test_only_a_success_or_an_open_answer_may_have_written(
    failure: AdoptFailure | None, may_have_written: bool
) -> None:
    assert AdoptAttempt(write=_write(), detail="", failure=failure).may_have_written is may_have_written


# --- one adopt is bounded like every service call -------------------------------------------------

#: The call budget below, and the bound it is held to: generous slack for a slow host, far under
#: the per-read timeout a missing deadline would wait out instead.
BUDGET_S = 0.5
BOUND_S = 2.5
#: Far more chunks than the budget allows; reaching the end means no deadline fired.
TRICKLE_CHUNKS = 200


@pytest.fixture
def silent_service() -> Iterator[int]:
    """A service on 127.0.0.1 that reads the adopt and never answers; yields its port."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def read_and_say_nothing() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            stop.wait(timeout=10)

    thread = threading.Thread(target=read_and_say_nothing, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)


def test_a_service_that_never_answers_the_adopt_is_given_up_at_the_call_budget(silent_service: int) -> None:
    # Only the socket deadline stops this: there is no body yet, and the per-read timeout is 5 s.
    limits = ServiceCallLimits(budget_s=BUDGET_S, max_body_bytes=LIMITS.max_body_bytes)
    writer = HttpRepairWriter(f"http://127.0.0.1:{silent_service}", timeout_s=5.0, limits=limits)
    started = time.monotonic()
    attempt = writer.adopt(_write())
    elapsed = time.monotonic() - started
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert elapsed < BOUND_S, f"the adopt took {elapsed:.1f} s against a {BUDGET_S} s budget"


def test_a_trickling_adopt_answer_is_given_up_at_the_call_budget() -> None:
    clock = ManualMonotonic()
    sent: list[int] = []

    def trickle() -> Iterator[bytes]:
        for _ in range(TRICKLE_CHUNKS):
            clock.advance(1.0)
            sent.append(1)
            yield b" "

    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=trickle()))
    limits = ServiceCallLimits(budget_s=5.0, max_body_bytes=LIMITS.max_body_bytes)
    writer = HttpRepairWriter(SERVICE, timeout_s=5.0, limits=limits, transport=transport, clock=clock)
    attempt = writer.adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert len(sent) <= 6


def test_an_adopt_answer_over_the_body_limit_is_not_taken() -> None:
    # A kept copy, padded past the limit: read whole, it would parse as an adopt that succeeded.
    padded = WHOLE[:-1] + b" " * LIMITS.max_body_bytes + b"}"
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=padded))
    attempt = HttpRepairWriter(SERVICE, timeout_s=5.0, limits=LIMITS, transport=transport).adopt(_write())
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert str(LIMITS.max_body_bytes) in attempt.detail


def test_the_reservation_counts_one_service_call_budget_per_adopt() -> None:
    assert _writer(FakeSite(SERVICE)).call_budget_s == LIMITS.budget_s


# --- who holds a writer ------------------------------------------------------------------------

_LIVE: dict[str, Any] = {
    "enabled": True,
    "dry_run": False,
    "kinds": (FindingKind.ACCOUNT_SHORT,),
    "account": AccountRepairSettings(dry_run=False),
}
_MODES: dict[str, dict[str, Any]] = {
    "disabled": {**_LIVE, "enabled": False},
    "master-dry-run": {**_LIVE, "dry_run": True},
    "account-dry-run": {**_LIVE, "account": AccountRepairSettings(dry_run=True)},
    "clock-only": {**_LIVE, "kinds": (FindingKind.CLOCK_RESET,)},
    "live": _LIVE,
}


def _settings(mode: str) -> WatchdogSettings:
    # Built without validation: a live account repair would otherwise need a resolvable URL.
    repair = RepairSettings().model_copy(update=_MODES[mode])
    return WatchdogSettings(service_url=SERVICE).model_copy(update={"repair": repair})


@pytest.mark.parametrize("mode", ["disabled", "master-dry-run", "account-dry-run", "clock-only"])
def test_only_a_live_account_repair_is_given_a_writer(mode: str) -> None:
    site = FakeSite(SERVICE)
    assert writer_for(_settings(mode), transport=site.transport()) is None
    assert site.requests == []


def test_a_live_account_repair_s_writer_reaches_the_service_the_watchdog_reads() -> None:
    site = FakeSite(SERVICE)
    site.adopt(TARGET.ip, then={TARGET.ip: WHOLE})
    writer = writer_for(_settings("live"), transport=site.transport())
    assert writer is not None
    assert writer.adopt(_write()).ok is True
    assert site.requests == [ADOPT_URL]


def _held(owner: object) -> list[object]:
    slots = [name for cls in type(owner).__mro__ for name in getattr(cls, "__slots__", ())]
    held = [getattr(owner, name) for name in slots if hasattr(owner, name)]
    return held + list(getattr(owner, "__dict__", {}).values())


@pytest.mark.parametrize("mode", list(_MODES))
def test_nothing_a_read_path_holds_can_write(mode: str) -> None:
    site = FakeSite(SERVICE)
    with site_opener(transport=site.transport())(_settings(mode)) as access:
        reached: list[object] = [access]
        for adapter in _held(access):
            reached += [adapter, *_held(adapter)]
    assert len(reached) > 3, "control: the access holds adapters to look into"
    assert [type(obj).__name__ for obj in reached if hasattr(obj, "adopt")] == []
    assert not any(isinstance(obj, HttpRepairWriter) for obj in reached)
