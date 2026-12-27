"""The ntfy notifier: one JSON publish to the server's root, bounded by one overall deadline.

JSON publishing (``topic``, ``title``, ``message``, ``priority`` and ``tags`` in the body) keeps
the title out of the HTTP headers, where a title in any script other than Latin-1 cannot go. The
ntfy client libraries use ``requests``, which would bypass the watchdog's deadlines, so this is
httpx over :class:`~..deadline_transport.DeadlineTransport` with the reply read by
:func:`~..http_body.read_capped`: connecting, sending, the reply's headers and its body all count
against ``timeout_s``.

No redirect is followed (it would carry the token elsewhere) and ``raise_for_status()`` is never
called: httpx's message for it carries the full URL. Every failure is an outcome whose reason is
this module's own words; neither the server's reply, nor the token, nor the topic is quoted.

ntfy keeps a message of up to 4096 bytes inline (its default ``message-size-limit``, set by what
the phone push services relay); a longer one becomes an attachment, or is refused by a server
without an attachment cache, which would count as a failed delivery. So the title and the message
together are bounded to that size: the message is cut after its last whole line that fits and
ends with a line saying how many were left out. The email notifier sends the whole text.

ntfy also refuses a JSON publish whose request body exceeds 8192 bytes, and JSON escaping makes
text longer on the wire: every quote, backslash and line break is two bytes there. A message
within the 4096 inline bytes can therefore still make a request over 8192, so the message is bounded
by BOTH its own bytes and its escaped bytes within what the rest of the request leaves: no
message is ever refused for its size.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, NamedTuple

import httpx2
import pydantic_core

from soundtouch_watchdog.domain.notify import SendOutcome
from soundtouch_watchdog.domain.spoken import ENGLISH
from soundtouch_watchdog.domain.text import clip_bytes, exception_text, strip_control_characters

from ..deadline_transport import DeadlineTransport, bounded_by
from ..http_body import UNENCODED, BodyDeadlineError, BodyRefusedError, Deadline, read_capped

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.digest import Message
    from soundtouch_watchdog.domain.spoken import Words

    from ..config.watchdog import NtfySettings

__all__ = ["NtfyNotifier"]

#: ntfy answers a publish with a short JSON record of the message; anything larger is not ntfy.
_MAX_REPLY_BYTES = 65_536
#: UTF-8 bytes of the title and of the message; together within ntfy's 4096 inline.
_MAX_TITLE_BYTES = 256
_MAX_MESSAGE_BYTES = 4096 - _MAX_TITLE_BYTES
#: ntfy's limit on a JSON publish's whole request body, escaping included.
_MAX_REQUEST_BYTES = 8192
_CUT = "..."
#: A proxy in front of ntfy answers these when the server's own answer did not come: it may have published.
_GATEWAY_LOST_THE_ANSWER = frozenset({HTTPStatus.BAD_GATEWAY, HTTPStatus.GATEWAY_TIMEOUT})


class NtfyNotifier:
    """Publishes each message to one ntfy topic.

    Args:
        settings: The ``[watchdog.ntfy]`` settings; the topic must be set.
        transport: Builds the transport for one publish. Production uses
            :class:`~..deadline_transport.DeadlineTransport`; the seam exists for a test double.

    Raises:
        ValueError: The settings name no topic, so there is nothing to publish to.
    """

    def __init__(
        self, settings: NtfySettings, *, transport: Callable[[], httpx2.BaseTransport] = DeadlineTransport
    ) -> None:
        """Keep the settings; a transport is built per publish and closed with it."""
        if not settings.enabled:
            raise ValueError("ntfy is not configured: watchdog.ntfy.topic is empty")
        self._settings = settings
        self._transport = transport

    @property
    def name(self) -> str:
        """``ntfy``: the name its health and its ``notifier:ntfy`` subject go by."""
        return "ntfy"

    @property
    def budget_s(self) -> float:
        """``timeout_s``: one publish, connecting and the reply included (a name lookup is not cut)."""
        return self._settings.timeout_s

    def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
        """Publish ``message``; any failure is a failed outcome, never an exception.

        Args:
            message: What to publish.
            within_s: The longest it may take when that is less than ``timeout_s``.
        """
        settings = self._settings
        timeout_s = settings.timeout_s if within_s is None else min(settings.timeout_s, within_s)
        deadline = Deadline.after(timeout_s)
        try:
            with (
                httpx2.Client(transport=self._transport(), timeout=timeout_s, follow_redirects=False) as client,
                bounded_by(deadline),
                client.stream(
                    "POST", f"{settings.server}/", content=_payload(message, settings), headers=_headers(settings)
                ) as response,
            ):
                if not HTTPStatus.OK <= response.status_code < HTTPStatus.MULTIPLE_CHOICES:
                    return SendOutcome.failed(
                        f"the ntfy server answered HTTP {response.status_code}",
                        may_have_arrived=response.status_code in _GATEWAY_LOST_THE_ANSWER,
                    )
                read_capped(response, limit=_MAX_REPLY_BYTES, deadline=deadline)
        except httpx2.TimeoutException, BodyDeadlineError:
            return SendOutcome.failed(
                f"no answer from the ntfy server within the deadline of {timeout_s:g} s", may_have_arrived=True
            )
        except BodyRefusedError as exc:
            return SendOutcome.failed(
                f"the ntfy server's reply was refused: {exception_text(exc)}", may_have_arrived=True
            )
        except httpx2.HTTPError as exc:
            # httpx's own message may name the URL; the exception type says enough.
            return SendOutcome.failed(
                f"could not reach the ntfy server ({type(exc).__name__})",
                may_have_arrived=not isinstance(exc, httpx2.ConnectError),
            )
        return SendOutcome.sent()


def _payload(message: Message, settings: NtfySettings) -> bytes:
    # The digest cleans every field it takes from a speaker or the service; the title and every
    # line are cleaned again here, so nothing that reaches ntfy can forge a line of its own.
    lines = [strip_control_characters(line) for line in message.body.split("\n")]
    document: dict[str, object] = {
        "topic": settings.topic,
        "title": clip_bytes(strip_control_characters(message.subject), _MAX_TITLE_BYTES),
        "message": "",
        "priority": settings.urgent_priority if message.urgent else settings.default_priority,
        "tags": list(settings.urgent_tags if message.urgent else settings.default_tags),
    }
    # What the request leaves for the message once escaped: everything else is already in it.
    escaped_room = _MAX_REQUEST_BYTES - len(pydantic_core.to_json(document, inf_nan_mode="null"))
    words = ENGLISH if message.document is None else message.document.words
    document["message"] = _bounded_message(lines, words=words, room=_Room(raw=_MAX_MESSAGE_BYTES, escaped=escaped_room))
    return pydantic_core.to_json(document, inf_nan_mode="null")


class _Room(NamedTuple):
    """Bytes a text may take: as UTF-8, and as the JSON string content it becomes on the wire."""

    raw: int
    escaped: int

    def less(self, text: str) -> _Room:
        return _Room(self.raw - len(text.encode("utf-8")), self.escaped - _escaped_len(text))

    def holds(self, text: str) -> bool:
        return len(text.encode("utf-8")) <= self.raw and _escaped_len(text) <= self.escaped


def _escaped_len(text: str) -> int:
    # The bytes between the quotes of the JSON string written for ``text``.
    return len(pydantic_core.to_json(text)) - 2


_INLINE = _Room(raw=_MAX_MESSAGE_BYTES, escaped=_MAX_REQUEST_BYTES)


def _bounded_message(lines: list[str], *, words: Words, room: _Room = _INLINE) -> str:
    """The lines as one message within ``room``, cut after a whole line when too long.

    Examples:
        >>> _bounded_message(["one", "two"], words=ENGLISH)
        'one\\ntwo'
        >>> lines = _bounded_message(["x" * 100] * 100, words=ENGLISH).split("\\n")
        >>> len(lines), lines[-1]
        (38, '... 63 more line(s) not shown (ntfy size limit)')
        >>> small = _Room(raw=3840, escaped=3840)
        >>> quoted = _bounded_message(['"' * 100] * 100, words=ENGLISH, room=small)
        >>> len(quoted.split("\\n")), len(pydantic_core.to_json(quoted)) - 2 <= 3840
        (19, True)
    """
    whole = "\n".join(lines)
    if room.holds(whole):
        return whole
    # Room for the longer of the notes this message can need, and the line break before it.
    left = min(room.less(f"\n{_cut_note(missing, words)}") for missing in (0, len(lines)))
    kept = _whole_lines_within(lines, left)
    if not kept:
        kept = [_cut_to_fit(lines[0], left)]
    return "\n".join([*kept, _cut_note(len(lines) - len(kept), words)])


def _whole_lines_within(lines: list[str], room: _Room) -> list[str]:
    kept: list[str] = []
    for line in lines:
        # Each kept line after the first brings the line break before it.
        text = f"\n{line}" if kept else line
        if not room.holds(text):
            break
        room = room.less(text)
        kept.append(line)
    return kept


def _cut_to_fit(text: str, room: _Room) -> str:
    # One line longer than the whole room: the longest start of it that fits, marked "...".
    left = room.less(_CUT)
    end = 0
    for character in text:
        if not left.holds(character):
            break
        left = left.less(character)
        end += 1
    return text[:end] + _CUT


def _cut_note(missing: int, words: Words) -> str:
    if missing:
        return f"{_CUT} {words.say('{lines} more line(s) not shown (ntfy size limit)', lines=missing)}"
    return f"{_CUT} {words.say('cut to fit (ntfy size limit)')}"


def _headers(settings: NtfySettings) -> dict[str, str]:
    headers = {**UNENCODED, "Content-Type": "application/json"}
    token = settings.token.get_secret_value()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers
