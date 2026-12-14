"""The dead-man heartbeat, against a real local HTTP server.

The URL is a secret (a monitoring service's ping URL carries its token in the path), so no outcome,
log line or exception may quote it: every failure is an outcome in the adapter's own words, and
``raise_for_status()`` is never called, since httpx's message for it names the full URL.
"""

from __future__ import annotations

import logging
import socket
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from soundtouch_watchdog.adapters.config.watchdog import HeartbeatSettings
from soundtouch_watchdog.adapters.heartbeat import HttpHeartbeat

if TYPE_CHECKING:
    from pytest_httpserver import HTTPServer

TOKEN = "hc-TOKEN-SENTINEL-4711"
PATH = f"/ping/{TOKEN}"


def _settings(url: str, *, timeout_s: float = 5.0) -> HeartbeatSettings:
    return HeartbeatSettings(secret_url=SecretStr(url), timeout_s=timeout_s)


def _free_of_the_url(text: str | None, url: str) -> None:
    assert text is not None
    assert TOKEN not in text
    assert url not in text


def test_a_beat_is_one_get_to_the_url_and_logs_nothing_that_names_it(
    httpserver: HTTPServer, caplog: pytest.LogCaptureFixture
) -> None:
    # httpx's Client logs every request's full URL at INFO; the heartbeat must not go through it.
    url = httpserver.url_for(PATH)
    httpserver.expect_request(PATH, method="GET").respond_with_data("OK")
    with caplog.at_level(logging.DEBUG):
        outcome = HttpHeartbeat(_settings(url)).beat()
    assert outcome.ok
    for record in caplog.records:
        if record.name != "werkzeug":  # the test server's own access log
            _free_of_the_url(record.getMessage(), url)
    ((request, _response),) = httpserver.log
    assert request.method == "GET"
    assert request.path == PATH


def test_the_heartbeat_states_its_timeout_as_its_budget(httpserver: HTTPServer) -> None:
    assert HttpHeartbeat(_settings(httpserver.url_for(PATH), timeout_s=7.5)).budget_s == 7.5


@pytest.mark.parametrize("status", [301, 404, 500, 503])
def test_a_refusal_is_a_failed_outcome_naming_the_status_and_not_the_url(
    httpserver: HTTPServer, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    url = httpserver.url_for(PATH)
    # The reply's body echoes the token: a server's text is never quoted.
    httpserver.expect_request(PATH).respond_with_data(f"bad {TOKEN}", status=status, headers={"Location": "/next"})
    with caplog.at_level(logging.DEBUG):
        outcome = HttpHeartbeat(_settings(url)).beat()
    assert not outcome.ok
    assert outcome.reason == f"the heartbeat URL answered HTTP {status}"
    # A redirect is not followed: it would carry nothing new and could loop.
    assert len(httpserver.log) == 1
    for record in caplog.records:
        if record.name != "werkzeug":
            _free_of_the_url(record.getMessage(), url)


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_refused_connection_is_a_failed_outcome_without_the_url(caplog: pytest.LogCaptureFixture) -> None:
    url = f"http://127.0.0.1:{_closed_port()}{PATH}"
    with caplog.at_level(logging.DEBUG):
        outcome = HttpHeartbeat(_settings(url)).beat()
    assert not outcome.ok
    assert outcome.reason == "could not reach the heartbeat URL (ConnectError)"
    _free_of_the_url(outcome.reason, url)
    for record in caplog.records:
        _free_of_the_url(record.getMessage(), url)


def test_a_url_httpx_refuses_to_build_is_a_failed_outcome_without_the_url() -> None:
    # pydantic's URL check and httpx's can disagree; the refusal must still not quote it.
    url = f"http://[::1:{TOKEN}]/x"
    settings = HeartbeatSettings.model_construct(secret_url=SecretStr(url), timeout_s=5.0)
    outcome = HttpHeartbeat(settings).beat()
    assert not outcome.ok
    _free_of_the_url(outcome.reason, url)


def test_a_server_that_does_not_answer_in_time_is_a_failed_outcome() -> None:
    # A listener that accepts the connection and never answers.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}{PATH}"
        outcome = HttpHeartbeat(_settings(url, timeout_s=0.3)).beat()
    finally:
        listener.close()
    assert not outcome.ok
    assert outcome.reason == "no answer from the heartbeat URL within its deadline of 0.3 s"


def test_settings_without_a_url_make_no_heartbeat() -> None:
    assert not HeartbeatSettings().enabled
    assert HeartbeatSettings(secret_url=SecretStr("https://hc.example/ping/x")).enabled
    with pytest.raises(ValueError, match="secret_url is empty"):
        HttpHeartbeat(HeartbeatSettings())
