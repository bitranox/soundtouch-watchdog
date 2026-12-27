"""The ntfy notifier, against a real local HTTP server.

It publishes as JSON to the server root, so a title in any script is a JSON string and never an
HTTP header. Every failure is an outcome, never an exception, and its reason is the notifier's own
text: nothing the server said, and neither the token nor the topic.
"""

from __future__ import annotations

import re
import socket
import time
from datetime import UTC
from email import policy
from email.parser import BytesParser
from typing import IO, TYPE_CHECKING, cast

import httpx2
import pydantic_core
import pytest
from pydantic import SecretStr
from werkzeug import Request, Response

from soundtouch_watchdog.adapters.config.watchdog import NtfySettings
from soundtouch_watchdog.adapters.email import EmailConfig
from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.adapters.notifiers import EmailNotifier, NtfyNotifier
from soundtouch_watchdog.application.delivery import deliver_each
from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult
from soundtouch_watchdog.domain.clock_report import owed_reports, with_clock_reports
from soundtouch_watchdog.domain.digest import Message
from soundtouch_watchdog.domain.mail_document import Document, Summary
from soundtouch_watchdog.domain.notify import SendOutcome
from soundtouch_watchdog.domain.spoken import ENGLISH, Language

if TYPE_CHECKING:
    from collections.abc import Iterator

    from btx_lib_mail.lib_mail import DeliveryOptions
    from pytest_httpserver import HTTPServer

TOKEN = "tk_TOKEN-SENTINEL-4711"
TOPIC = "watchdog_TOPIC-SENTINEL"
ALERT = Message(subject="[K\u00fcche \u5bb6] soundtouch-watchdog: 1 alert", body="Site\n  service-down", urgent=True)
SUMMARY = Message(subject="[home] soundtouch-watchdog: watching 2 speakers", body="Last-known-good taken", urgent=False)


def _settings(server: HTTPServer, *, token: str = TOKEN, timeout_s: float = 5.0, path: str = "") -> NtfySettings:
    return NtfySettings(
        server=server.url_for(path).rstrip("/"), topic=TOPIC, token=SecretStr(token), timeout_s=timeout_s
    )


def _published(server: HTTPServer) -> Request:
    ((request, _response),) = server.log
    return request


def _free_of(reason: str | None, *also: str) -> None:
    assert reason is not None
    for secret in (TOKEN, TOPIC, *also):
        assert secret not in reason


def _secret_free(reason: str | None, server: HTTPServer) -> None:
    _free_of(reason, server.url_for("/"), f"{server.host}:{server.port}")


def test_a_message_is_published_as_json_to_the_server_root(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1", "event": "message"})
    outcome = NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert outcome.ok
    request = _published(httpserver)
    assert request.headers["Content-Type"] == "application/json"
    assert request.query_string == b""
    assert pydantic_core.from_json(request.get_data()) == {
        "topic": TOPIC,
        "title": ALERT.subject,
        "message": ALERT.body,
        "priority": 4,
        "tags": ["warning"],
    }


def test_a_message_that_is_not_urgent_goes_at_the_default_priority(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    assert NtfyNotifier(_settings(httpserver)).send(SUMMARY).ok
    published = pydantic_core.from_json(_published(httpserver).get_data())
    assert published["priority"] == 3
    assert published["tags"] == ["information_source"]


def test_the_priority_and_tags_follow_the_settings(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    settings = _settings(httpserver).model_copy(
        update={"urgent_priority": 5, "urgent_tags": ("rotating_light", "speaker")}
    )
    assert NtfyNotifier(settings).send(ALERT).ok
    published = pydantic_core.from_json(_published(httpserver).get_data())
    assert (published["priority"], published["tags"]) == (5, ["rotating_light", "speaker"])


def test_empty_tags_send_an_empty_list(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    settings = _settings(httpserver).model_copy(update={"default_priority": 2, "default_tags": ()})
    assert NtfyNotifier(settings).send(SUMMARY).ok
    published = pydantic_core.from_json(_published(httpserver).get_data())
    assert (published["priority"], published["tags"]) == (2, [])


def test_a_title_in_any_script_arrives_intact_and_in_no_header(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    NtfyNotifier(_settings(httpserver)).send(ALERT)
    request = _published(httpserver)
    assert pydantic_core.from_json(request.get_data())["title"] == "[K\u00fcche \u5bb6] soundtouch-watchdog: 1 alert"
    assert all("soundtouch-watchdog" not in value for _, value in request.headers.items())


def test_the_token_is_sent_as_a_bearer_header(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert _published(httpserver).headers["Authorization"] == f"Bearer {TOKEN}"


def test_no_token_sends_no_authorization_header(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    NtfyNotifier(_settings(httpserver, token="")).send(ALERT)
    assert "Authorization" not in _published(httpserver).headers


def test_a_server_under_a_path_is_published_to_that_path(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/ntfy/", method="POST").respond_with_json({"id": "x1"})
    assert NtfyNotifier(_settings(httpserver, path="/ntfy/")).send(ALERT).ok


def test_control_characters_in_the_title_and_body_are_stripped_but_lines_are_kept(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    forged = Message(subject="[home]\r\nX-Evil: 1\x1b[2J", body="one\x1b[31m\ntwo\u202e", urgent=True)
    NtfyNotifier(_settings(httpserver)).send(forged)
    published = pydantic_core.from_json(_published(httpserver).get_data())
    assert published["title"] == "[home]X-Evil: 1[2J"
    assert published["message"] == "one[31m\ntwo"


# --- ntfy's message size limit -------------------------------------------------------------------

#: ntfy keeps a message of up to 4096 bytes inline; above it the message becomes an attachment, or
#: is refused by a server without an attachment cache.
NTFY_LIMIT = 4096


def _publish(server: HTTPServer, message: Message) -> dict[str, object]:
    server.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    assert NtfyNotifier(_settings(server)).send(message).ok
    return pydantic_core.from_json(_published(server).get_data())


def _text(published: dict[str, object], key: str) -> str:
    value = published[key]
    assert isinstance(value, str)
    return value


def _assert_cut_at_a_line(sent: list[str], published: str) -> None:
    *kept, marker = published.split("\n")
    assert kept == sent[: len(kept)]
    assert kept
    missing = len(sent) - len(kept)
    assert marker == f"... {missing} more line(s) not shown (ntfy size limit)"
    assert marker.isascii()


def test_a_digest_over_ntfys_size_limit_is_cut_at_a_line_and_says_how_many_lines_are_missing(
    httpserver: HTTPServer,
) -> None:
    lines = [f"  speaker-{number:03d} offline since the last pass, last seen at 192.0.2.10" for number in range(400)]
    published = _publish(httpserver, Message(subject="[home] 400 alerts", body="\n".join(lines), urgent=True))
    message, title = _text(published, "message"), _text(published, "title")
    assert len(message.encode()) + len(title.encode()) <= NTFY_LIMIT
    _assert_cut_at_a_line(lines, message)


@pytest.mark.parametrize("letter", ["d", "\u5bb6"], ids=["ASCII", "3 bytes each"])
def test_an_overlong_fix_of_a_clock_repair_leaves_room_for_the_lines_after_it(
    httpserver: HTTPServer, letter: str
) -> None:
    # A line that does not fit is dropped with every line after it.
    fix = (
        "the speaker's ssh host key changed; if it was reset, run: ssh-keygen -R 192.0.2.11 -f /"
        + letter * 4000
        + "/kh"
    )
    record = ClockRepairRecord(
        at=1_790_519_120,
        result=ClockRepairResult.NOT_CONNECTED,
        clock_before=None,
        source=None,
        clock_after=None,
        detail="192.0.2.1 rc 255: " + "x" * 1000,
        reported=False,
        fix=fix,
    )
    device_id = "F0F000000001"
    owed = owed_reports({device_id: record}, names={device_id: "Kitchen"}, window_s=21_600)
    message = with_clock_reports(None, owed, site="home", tz=UTC)
    assert message is not None
    shown = _text(_publish(httpserver, message), "message").split("\n")
    [fix_line] = [line for line in shown if line.startswith("    Fix: ")]
    assert fix_line.endswith(f"{letter}...")
    assert shown[-1] == "    Next attempt: on the next pass"


@pytest.mark.parametrize("language", list(Language))
@pytest.mark.parametrize("filling", ["x", "\u20ac", '"'], ids=["ascii", "3-bytes", "escaped"])
def test_a_cut_message_says_so_in_its_language_and_still_fits(
    httpserver: HTTPServer, language: Language, filling: str
) -> None:
    words = words_of(language).for_one_message()
    document = Document(title="[home] alerts", summary=Summary(site="home"), blocks=(), words=words)
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    notifier = NtfyNotifier(_settings(httpserver))
    told = {
        "lines": "\n".join([filling * 100] * 200),
        "one line": filling * 9000,
        # One byte more or less at the edge of the room: the note's own length decides.
        **{f"edge {size}": f"{'x' * size}\nlast" for size in range(3700, 3850, 3)},
    }
    for body in told.values():
        assert notifier.send(Message(subject=document.title, body=body, urgent=True, document=document)).ok
    ends: set[str] = set()
    for request, _ in httpserver.log:
        published = pydantic_core.from_json(request.get_data())
        message = _text(published, "message")
        assert len(request.get_data()) <= NTFY_REQUEST_LIMIT
        assert len(message.encode()) + 256 <= NTFY_LIMIT
        ends.add(re.sub("[0-9]+", "N", message.rpartition("\n")[2]))
    ends = {end for end in ends if end.startswith("... ")}
    texts = ("{lines} more line(s) not shown (ntfy size limit)", "cut to fit (ntfy size limit)")
    assert ends == {f"... {words.say(text, lines='N')}" for text in texts}
    assert words.unsaid == frozenset()


def test_multi_byte_characters_at_the_cut_are_counted_in_bytes_and_never_split(httpserver: HTTPServer) -> None:
    # 4-byte and 3-byte characters: counting characters instead of bytes would overshoot fourfold.
    lines = ["\U0001f50a K\u00fcche \u5bb6 " + "\u20ac" * 30 for _ in range(200)]
    published = _publish(httpserver, Message(subject="[K\u00fcche] alerts", body="\n".join(lines), urgent=True))
    message = _text(published, "message")
    assert len(message.encode()) + len(_text(published, "title").encode()) <= NTFY_LIMIT
    _assert_cut_at_a_line(lines, message)


def test_a_single_line_over_the_limit_is_cut_inside_it_on_a_character(httpserver: HTTPServer) -> None:
    line = "\u5bb6" * 3000
    published = _publish(httpserver, Message(subject="[home] 1 alert", body=f"{line}\nsecond", urgent=True))
    first, marker = _text(published, "message").split("\n")
    assert len(first.encode()) < NTFY_LIMIT
    assert first.endswith("...")
    assert line.startswith(first.removesuffix("..."))
    assert marker == "... 1 more line(s) not shown (ntfy size limit)"


def test_a_message_of_one_line_over_the_limit_says_it_was_cut(httpserver: HTTPServer) -> None:
    published = _publish(httpserver, Message(subject="[home] 1 alert", body="\u5bb6" * 3000, urgent=True))
    first, marker = _text(published, "message").split("\n")
    assert len(first.encode()) + len(marker) < NTFY_LIMIT
    assert marker == "... cut to fit (ntfy size limit)"


def test_a_long_title_is_bounded_on_a_character(httpserver: HTTPServer) -> None:
    subject = "[" + "\u00fc" * 400 + "] soundtouch-watchdog: 1 alert"
    title = _text(_publish(httpserver, Message(subject=subject, body="x", urgent=True)), "title")
    assert len(title.encode()) <= 256
    assert title.endswith("...")
    assert subject.startswith(title.removesuffix("..."))


#: ntfy refuses a JSON publish whose request body is larger than this, whatever the message inside.
NTFY_REQUEST_LIMIT = 8192


@pytest.mark.parametrize(
    "body",
    [
        "\n".join(['"' * 100] * 100),
        "\n".join(["\\" * 100] * 100),
        '"' * 5000,
        "\n".join(['"' * 3] * 2000),
        "\n".join(['"\\ ' * 30] * 200),
    ],
    ids=["lines-of-quotes", "lines-of-backslashes", "one-line-of-quotes", "short-lines-of-quotes", "mixed"],
)
def test_a_body_that_json_escaping_doubles_still_fits_ntfys_request_limit(httpserver: HTTPServer, body: str) -> None:
    # Every quote and backslash is two bytes once escaped, so text within the 4096-byte inline
    # limit can still make a request over ntfy's 8192. The subject is escaped too.
    subject = "[home] " + '"' * 300
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    assert NtfyNotifier(_settings(httpserver)).send(Message(subject=subject, body=body, urgent=True)).ok
    raw = _published(httpserver).get_data()
    assert len(raw) <= NTFY_REQUEST_LIMIT
    published = pydantic_core.from_json(raw)
    message, title = _text(published, "message"), _text(published, "title")
    assert len(message.encode()) + len(title.encode()) <= NTFY_LIMIT
    sent = body.split("\n")
    if len(sent) > 1:
        _assert_cut_at_a_line(sent, message)
    else:
        assert message.endswith("... cut to fit (ntfy size limit)")


def test_the_most_tags_the_settings_allow_still_fit_ntfys_request_limit(httpserver: HTTPServer) -> None:
    # The room left for the message is taken after the tags are in: the largest allowed tags
    # shorten the message, never push the request over the limit.
    tags = tuple(chr(ord("a") + n) * 64 for n in range(5))
    settings = NtfySettings.model_validate({**_settings(httpserver).model_dump(), "urgent_tags": tags})
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    body = "\n".join(['"\\ ' * 30] * 200)
    assert NtfyNotifier(settings).send(Message(subject="[home] " + '"' * 300, body=body, urgent=True)).ok
    raw = _published(httpserver).get_data()
    assert len(raw) <= NTFY_REQUEST_LIMIT
    assert pydantic_core.from_json(raw)["tags"] == list(tags)


def test_a_message_within_the_limit_is_sent_whole(httpserver: HTTPServer) -> None:
    lines = [f"line {number}" for number in range(300)]
    body = "\n".join(lines)
    assert len(body.encode()) < 3000
    assert _text(_publish(httpserver, Message(subject="s", body=body, urgent=False)), "message") == body


def test_the_email_keeps_the_whole_digest_that_ntfy_cuts(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_json({"id": "x1"})
    lines = [f"  speaker-{number:03d} offline since the last pass" for number in range(400)]
    message = Message(subject="[home] 400 alerts", body="\n".join(lines), urgent=True)
    mail = _MailCatcher()
    email = EmailNotifier(
        EmailConfig(smtphosts=["smtp.example.com"], from_address="w@example.com", recipients=["o@example.com"]),
        budget_s=60,
        transport=mail,
    )
    notifiers = (email, NtfyNotifier(_settings(httpserver)))
    delivery = deliver_each({each.name: message for each in notifiers}, notifiers, words=ENGLISH)
    assert delivery.all_delivered
    assert mail.bodies == [message.body]
    _assert_cut_at_a_line(lines, _text(pydantic_core.from_json(_published(httpserver).get_data()), "message"))


class _MailCatcher:
    """A btx_lib_mail Transport double keeping each plain-text body it was handed."""

    def __init__(self) -> None:
        self.bodies: list[str] = []

    def deliver(self, *, host: str, sender: str, recipient: str, message: IO[bytes], delivery: DeliveryOptions) -> None:
        mail = BytesParser(policy=policy.default).parsebytes(message.read())
        part = mail.get_body(preferencelist=("plain",))
        assert part is not None
        self.bodies.append("\n".join(cast("str", part.get_content()).splitlines()))


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
def test_a_refusal_is_a_failed_outcome_naming_the_status_and_no_secret(httpserver: HTTPServer, status: int) -> None:
    # The server's reply is not quoted: it is text a server chose, and this one echoes the token.
    httpserver.expect_request("/", method="POST").respond_with_json(
        {"error": f"forbidden {TOKEN} {TOPIC}", "http": status}, status=status
    )
    outcome = NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert not outcome.ok
    assert f"HTTP {status}" in (outcome.reason or "")
    _secret_free(outcome.reason, httpserver)


def test_a_redirect_is_not_followed_and_fails(httpserver: HTTPServer) -> None:
    # Following it would send the token to wherever the redirect points.
    httpserver.expect_request("/", method="POST").respond_with_data("", status=307, headers={"Location": "/elsewhere"})
    outcome = NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert not outcome.ok
    assert "HTTP 307" in (outcome.reason or "")
    assert len(httpserver.log) == 1


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_refused_connection_is_a_failed_outcome_with_no_secret() -> None:
    server = f"127.0.0.1:{_closed_port()}"
    settings = NtfySettings(server=f"http://{server}", topic=TOPIC, token=SecretStr(TOKEN), timeout_s=5.0)
    outcome = NtfyNotifier(settings).send(ALERT)
    assert not outcome.ok
    assert "could not reach the ntfy server" in (outcome.reason or "")
    _free_of(outcome.reason, server)


def _trickle() -> Iterator[bytes]:
    # One byte every 0.1 s: each read arrives well inside the per-read timeout, so only the
    # overall deadline can stop it.
    for _ in range(40):
        time.sleep(0.1)
        yield b" "


def test_a_server_trickling_its_reply_is_cut_by_the_deadline(httpserver: HTTPServer) -> None:
    def handler(_request: Request) -> Response:
        return Response(_trickle(), status=200, mimetype="application/json", direct_passthrough=True)

    httpserver.expect_request("/", method="POST").respond_with_handler(handler)
    started = time.monotonic()
    outcome = NtfyNotifier(_settings(httpserver, timeout_s=0.5)).send(ALERT)
    elapsed = time.monotonic() - started
    assert not outcome.ok
    assert "deadline" in (outcome.reason or "")
    assert elapsed < 2.0
    _secret_free(outcome.reason, httpserver)


def test_a_reply_too_large_to_be_ntfys_is_a_failed_outcome(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/", method="POST").respond_with_data(b"x" * 100_000, content_type="application/json")
    outcome = NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert not outcome.ok
    _secret_free(outcome.reason, httpserver)


@pytest.mark.parametrize(("status", "unanswered"), [(413, False), (500, False), (502, True), (504, True)])
def test_a_status_says_whether_the_message_may_have_been_published(
    httpserver: HTTPServer, status: int, unanswered: bool
) -> None:
    httpserver.expect_request("/", method="POST").respond_with_data("", status=status)
    outcome = NtfyNotifier(_settings(httpserver)).send(ALERT)
    assert not outcome.ok
    assert outcome.may_have_arrived is unanswered


def test_a_reply_cut_off_or_refused_may_have_been_published_and_a_refused_connection_not(
    httpserver: HTTPServer,
) -> None:
    httpserver.expect_ordered_request("/", method="POST").respond_with_data(b"x" * 100_000)
    assert NtfyNotifier(_settings(httpserver)).send(ALERT).may_have_arrived
    settings = NtfySettings(server=f"http://127.0.0.1:{_closed_port()}", topic=TOPIC, timeout_s=5.0)
    assert not NtfyNotifier(settings).send(ALERT).may_have_arrived


class _HangsUp(httpx2.BaseTransport):
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise httpx2.RemoteProtocolError("the server closed the connection without a reply", request=request)


def test_a_connection_closed_without_a_reply_may_have_been_published() -> None:
    outcome = NtfyNotifier(NtfySettings(topic=TOPIC), transport=_HangsUp).send(ALERT)
    assert not outcome.ok
    assert outcome.may_have_arrived


@pytest.mark.parametrize(("timeout_s", "within_s"), [(30, 0.5), (0.5, 30)])
def test_a_publish_is_held_to_the_shorter_of_its_timeout_and_what_it_is_given(
    httpserver: HTTPServer, timeout_s: float, within_s: float
) -> None:
    def handler(_request: Request) -> Response:
        return Response(_trickle(), status=200, mimetype="application/json", direct_passthrough=True)

    httpserver.expect_request("/", method="POST").respond_with_handler(handler)
    outcome = NtfyNotifier(_settings(httpserver, timeout_s=timeout_s)).send(ALERT, within_s=within_s)
    assert outcome == SendOutcome.failed(
        "no answer from the ntfy server within the deadline of 0.5 s", may_have_arrived=True
    )


def test_the_notifier_is_named_ntfy() -> None:
    assert NtfyNotifier(NtfySettings(topic=TOPIC)).name == "ntfy"
