"""The dead-man heartbeat: one GET to a monitoring service's ping URL, bounded by one overall deadline.

The URL is a secret: a service such as healthchecks.io takes the ping token in the path, and
anyone who knows it can keep a dead watchdog looking alive. So it must not reach a log line, a
message or an exception's text, and three things httpx would do with it are avoided:

* ``raise_for_status()``: httpx's message for it carries the full URL; the status is compared
  here instead.
* httpx's ``Client``: it logs every request at INFO with its full URL. The request goes straight
  to the transport, which logs no URL (httpcore's debug trace names the host, never the path).
* Quoting an exception: an httpx error, an invalid-URL refusal in particular, may quote the URL.
  Every failure is an outcome in this module's own words, naming the exception's type at most.

The transport is :class:`~.deadline_transport.DeadlineTransport` and the reply is read with
:func:`~.http_body.read_capped`, as for the ntfy notifier, so connecting, sending, the reply's
headers and its body all count against ``timeout_s``. No redirect is followed. Proxies named in
the environment are not used: the transport alone does not read them.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2

from soundtouch_watchdog.domain.notify import SendOutcome

from .deadline_transport import DeadlineTransport, bounded_by
from .http_body import UNENCODED, BodyDeadlineError, BodyRefusedError, Deadline, read_capped

if TYPE_CHECKING:
    from collections.abc import Callable

    from .config.watchdog import HeartbeatSettings

__all__ = ["HttpHeartbeat"]

#: A ping's reply is a few bytes ("OK"); anything larger is not a ping service.
_MAX_REPLY_BYTES = 65_536


class HttpHeartbeat:
    """Pings one dead-man URL with a GET.

    Args:
        settings: The ``[watchdog.heartbeat]`` settings; the URL must be set.
        transport: Builds the transport for one ping. Production uses
            :class:`~.deadline_transport.DeadlineTransport`; the seam exists for a test double.

    Raises:
        ValueError: The settings name no URL, so there is nothing to ping.
    """

    def __init__(
        self, settings: HeartbeatSettings, *, transport: Callable[[], httpx2.BaseTransport] = DeadlineTransport
    ) -> None:
        """Keep the settings; a transport is built per ping and closed with it."""
        if not settings.enabled:
            raise ValueError("no heartbeat is configured: watchdog.heartbeat.secret_url is empty")
        self._settings = settings
        self._transport = transport

    @property
    def budget_s(self) -> float:
        """``timeout_s``: one ping, connecting and the reply included (a name lookup is not cut)."""
        return self._settings.timeout_s

    def beat(self) -> SendOutcome:
        """Ping once; any failure is a failed outcome naming neither the URL nor any part of it."""
        timeout_s = self._settings.timeout_s
        deadline = Deadline.after(timeout_s)
        try:
            return self._get(deadline)
        except httpx2.TimeoutException, BodyDeadlineError:
            return SendOutcome.failed(f"no answer from the heartbeat URL within its deadline of {timeout_s:g} s")
        except BodyRefusedError:
            return SendOutcome.failed("the heartbeat URL's reply was refused (too large, or encoded)")
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            return SendOutcome.failed(f"could not reach the heartbeat URL ({type(exc).__name__})")

    def _get(self, deadline: Deadline) -> SendOutcome:
        timeout = httpx2.Timeout(self._settings.timeout_s)
        request = httpx2.Request(
            "GET",
            self._settings.secret_url.get_secret_value(),
            headers=UNENCODED,
            extensions={"timeout": timeout.as_dict()},
        )
        with self._transport() as transport, bounded_by(deadline):
            response = transport.handle_request(request)
            try:
                status = response.status_code
                if not HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
                    return SendOutcome.failed(f"the heartbeat URL answered HTTP {status}")
                read_capped(response, limit=_MAX_REPLY_BYTES, deadline=deadline)
            finally:
                response.close()
        return SendOutcome.sent()
