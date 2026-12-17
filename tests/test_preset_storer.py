"""The short repair's write: one storePreset to a speaker, each answer mapped to what it can have written.

Driven through the real adapter over the in-process site (``FakeSite``), which records every store a
speaker took and carries a scripted share to the other speakers and the copies; nothing of ours is
patched. One test reads the raw request to pin the exact bytes the guard's restore sends.
"""

from __future__ import annotations

import httpx2
import pytest

from soundtouch_watchdog.adapters.memory.account_fixtures import (
    PEER,
    SIX,
    TARGET,
    account_site,
    orion_rows,
    presets_body,
    stored_body,
)
from soundtouch_watchdog.adapters.speaker.preset_storer import HttpPresetStorer
from soundtouch_watchdog.domain.repair_types import AdoptFailure, RepairAction, RepairWrite

STATION = SIX[2]
WRITE = RepairWrite(RepairAction.STORE, TARGET, STATION.slot, STATION.location, STATION.name)


def _storer(transport: httpx2.BaseTransport) -> HttpPresetStorer:
    return HttpPresetStorer(timeout_s=8.0, budget_s=30.0, transport=transport)


def test_a_taken_store_is_a_success_and_the_share_reaches_every_speaker_and_copy() -> None:
    site = account_site()
    lacking = presets_body(tuple(p for p in SIX if p.slot != STATION.slot))
    site.speakers[TARGET.ip].presets = lacking
    site.store_answers(TARGET.ip, presets={TARGET.ip: presets_body()}, stored={TARGET.ip: stored_body(orion_rows())})
    attempt = _storer(site.transport()).store(WRITE)
    assert (attempt.ok, attempt.may_have_written, attempt.detail) == (True, True, "POST /storePreset button 3: taken")
    assert site.stored_presets == [(TARGET.ip, STATION.slot)]
    assert site.speakers[TARGET.ip].presets == presets_body()
    assert site.speakers[PEER.ip].presets == presets_body()
    assert site.stored[TARGET.ip] == stored_body(orion_rows())


def test_the_bytes_are_the_guard_s_restore_with_the_location_byte_for_byte() -> None:
    sent: list[tuple[str, str, bytes, str]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append((request.method, str(request.url), request.content, request.headers["content-type"]))
        return httpx2.Response(200)

    assert _storer(httpx2.MockTransport(handle)).store(WRITE).ok
    location = STATION.location.replace("&", "&amp;")
    body = (
        '<preset id="3"><ContentItem source="LOCAL_INTERNET_RADIO" type="stationurl" '
        f'location="{location}" sourceAccount="" isPresetable="true">'
        "<itemName>Station 3</itemName></ContentItem></preset>"
    ).encode()
    assert sent == [("POST", "http://192.0.2.11:8090/storePreset", body, "application/xml")]


@pytest.mark.parametrize(
    ("status", "failure", "taken"),
    [
        pytest.param(None, AdoptFailure.NOT_SENT, [], id="not-sent"),
        pytest.param(400, AdoptFailure.REFUSED, [(TARGET.ip, 3)], id="refused"),
        pytest.param(500, AdoptFailure.UNKNOWN, [(TARGET.ip, 3)], id="server-error"),
    ],
)
def test_each_answer_names_what_the_speaker_can_have_written(
    status: int | None, failure: AdoptFailure, taken: list[tuple[str, int]]
) -> None:
    site = account_site()
    before = site.speakers[PEER.ip].presets
    site.store_answers(TARGET.ip, status=status, presets={PEER.ip: b"<presets/>"})
    attempt = _storer(site.transport()).store(WRITE)
    assert attempt.failure is failure
    assert attempt.may_have_written is (failure is AdoptFailure.UNKNOWN)
    assert site.stored_presets == taken
    assert site.speakers[PEER.ip].presets == before


@pytest.mark.parametrize("status", [102, 303, 307], ids=["informational", "see-other", "temporary-redirect"])
def test_a_1xx_or_3xx_answer_is_not_a_store_taken_and_may_have_written(status: int) -> None:
    # Neither is the speaker's yes, nor a refusal: a 303 is the answer a server gives a POST it
    # already acted on, so the store may have written.
    site = account_site()
    site.store_answers(TARGET.ip, status=status)
    attempt = _storer(site.transport()).store(WRITE)
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert attempt.detail == f"POST /storePreset button 3: HTTP {status}"


def test_a_store_that_times_out_may_have_written() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    attempt = _storer(httpx2.MockTransport(handle)).store(WRITE)
    assert attempt.failure is AdoptFailure.UNKNOWN
    assert attempt.detail == "POST /storePreset button 3: timed out"


def test_the_call_budget_is_the_deadline_it_was_built_with() -> None:
    assert _storer(httpx2.MockTransport(lambda _: httpx2.Response(200))).call_budget_s == 30.0


#: A speaker's error document, as its API answers a request it could not act on.
ERRORS = (
    b'<errors deviceID="F0F000000001"><error value="1019" name="CLIENT_XML_ERROR" severity="Unknown">'
    b"invalid preset</error></errors>"
)


def test_a_2xx_answer_holding_an_error_document_is_not_a_store_taken() -> None:
    # storePreset has no published failure shape: an error document may still have written.
    site = account_site()
    site.store_answers(TARGET.ip, body=ERRORS)
    attempt = _storer(site.transport()).store(WRITE)
    assert (attempt.ok, attempt.failure) == (False, AdoptFailure.UNKNOWN)
    assert attempt.detail == "POST /storePreset button 3: the speaker answered an error (CLIENT_XML_ERROR)"


@pytest.mark.parametrize(
    "body", [presets_body(), b"", b"<status>/storePreset</status>"], ids=["presets", "empty", "other"]
)
def test_a_2xx_answer_with_any_other_body_is_a_store_taken(body: bytes) -> None:
    site = account_site()
    site.store_answers(TARGET.ip, body=body)
    attempt = _storer(site.transport()).store(WRITE)
    assert (attempt.ok, attempt.detail) == (True, "POST /storePreset button 3: taken")
