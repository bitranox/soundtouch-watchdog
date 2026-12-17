"""One write POSTed over HTTP, and what its answer says the far end can have done with it.

Three writers send one request at a time and must tell apart what came of it: a speaker's POWER
key (:mod:`.speaker.key_presser`), a preset stored on a speaker's button
(:mod:`.speaker.preset_storer`) and an adopt into the service's copy
(:mod:`.aftertouch.repair_writer`). The rule is stated here once, and each writer maps it onto its
own failure and detail:

- no connection was made (a connect refused or timed out): not one byte was sent;
- any other transport failure, or an answer cut, too late or too large: sent, and the far end
  may have acted on it;
- a client error (4xx): the far end refused the request and did nothing;
- a server error (5xx): it may have acted before it failed;
- any other answer but 2xx (1xx, 3xx): not its yes, and no refusal either. A 303 is what a server
  answers a POST it already acted on, so the far end may have acted: unknown, never refused,
  which would say the write provably changed nothing. No redirect is followed;
- 2xx: answered, and the writer reads the body for its own success shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.adapters.deadline_transport import bounded_by
from soundtouch_watchdog.adapters.http_body import BodyRefusedError, read_capped
from soundtouch_watchdog.domain.text import exception_text

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from soundtouch_watchdog.adapters.http_body import Deadline

__all__ = ["PostAnswer", "PostFailure", "post_once", "status_failure"]


class PostFailure(StrEnum):
    """Why an answer is no yes, told apart by what the far end can have done with the request."""

    NOT_SENT = "not-sent"
    """No connection was made, so no byte of the request left this host."""
    REFUSED = "refused"
    """The far end answered a client error (4xx): it refused the request and did nothing."""
    UNKNOWN = "unknown"
    """Sent, and nothing says what the far end did with it: a transport failure after the connect,
    an answer cut, late or too large, a server error (5xx), or an answer neither 2xx nor 4xx."""


@dataclass(frozen=True, slots=True)
class PostAnswer:
    """What one POST met.

    Attributes:
        failure: Why the answer is no yes; ``None`` for a 2xx answer, whose body the writer reads.
        status: The HTTP status; ``None`` when no answer came whole.
        body: The answer's body, read under the cap; empty when none came whole.
        error: The transport failure's text when no answer came whole; empty otherwise.
    """

    failure: PostFailure | None
    status: int | None = None
    body: bytes = b""
    error: str = ""

    @property
    def said(self) -> str:
        """What it met, for a detail line: the failure's text, else ``HTTP <status>``.

        Examples:
            >>> PostAnswer(PostFailure.REFUSED, status=404).said
            'HTTP 404'
            >>> PostAnswer(PostFailure.NOT_SENT, error="connection refused").said
            'connection refused'
        """
        return self.error if self.status is None else f"HTTP {self.status}"


def status_failure(status: int) -> PostFailure | None:
    """Why an answer of ``status`` is no yes; ``None`` for a 2xx.

    Examples:
        >>> [status_failure(s) for s in (200, 204)]
        [None, None]
        >>> [status_failure(s).value for s in (102, 303, 307, 400, 404, 500, 503)]
        ['unknown', 'unknown', 'unknown', 'refused', 'refused', 'unknown', 'unknown']
    """
    if HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
        return None
    if HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
        return PostFailure.REFUSED
    return PostFailure.UNKNOWN


def post_once(
    opened: Callable[[], AbstractContextManager[httpx2.Response]], *, limit: int, deadline: Deadline
) -> PostAnswer:
    """Send one request and read its answer under ``limit`` and ``deadline``; never raises for a failure.

    Args:
        opened: Opens the streamed request (``client.stream("POST", ...)``), so each writer sends
            its own body and headers byte for byte.
        limit: The largest body read; a larger one is an answer too large.
        deadline: The deadline over the connect, the headers and the body.

    Returns:
        What the request met.
    """
    try:
        with bounded_by(deadline), opened() as response:
            body = read_capped(response, limit=limit, deadline=deadline)
            status = response.status_code
    except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
        return PostAnswer(PostFailure.NOT_SENT, error=exception_text(exc))
    except (BodyRefusedError, httpx2.HTTPError) as exc:
        return PostAnswer(PostFailure.UNKNOWN, error=exception_text(exc))
    return PostAnswer(status_failure(status), status=status, body=body)
