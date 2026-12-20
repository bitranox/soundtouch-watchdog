"""Open the HTTP clients one pass uses, wired to the real adapters."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

import httpx2

from ..application.site import SiteAccess
from .aftertouch.client import AfterTouchClient, ServiceCallLimits
from .deadline_transport import DeadlineTransport
from .speaker.reader import HttpSpeakerReader, NetworkSpeakerReader
from .stream.prober import HttpStreamProber

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from ..application.ports import Clock, OpenSite
    from .config.watchdog import WatchdogSettings

__all__ = ["SystemClock", "site_opener"]


class SystemClock:
    """The host's clock."""

    def now(self) -> int:
        """Epoch seconds."""
        return int(time.time())


def site_opener(
    *,
    transport: httpx2.BaseTransport | None = None,
    clock: Clock | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> OpenSite:
    """Build the ``open_site`` port. Tests pass a ``FakeSite`` transport and a fixed clock.

    ``clock`` is the wall clock a reading is stamped with; ``monotonic`` is the clock every read
    deadline runs on, which a test replaces to drive a trickling peer without sleeping.

    Every client goes through ``DeadlineTransport``, so each read's deadline also bounds the
    socket. None follows redirects in httpx: that reads each 3xx body whole with no deadline and
    no cap, so the prober follows a station's redirects itself, and the service and speakers never
    redirect (following one there would hide a misconfiguration). Passing a transport also turns
    off httpx's environment proxies; the watchdog reads its LAN and the stations directly.
    """
    real_clock: Clock = clock if clock is not None else SystemClock()

    # Generator, not Iterator: typeshed marks @contextmanager deprecated on an Iterator return.
    @contextmanager
    def open_site(settings: WatchdogSettings) -> Generator[SiteAccess]:
        limits = settings.timeouts

        # The sixth GET, /networkInfo, only while Wi-Fi sampling is on: it feeds nothing else.
        def reader(client: httpx2.Client) -> HttpSpeakerReader:
            if settings.wifi.enabled:
                return NetworkSpeakerReader(
                    client,
                    budget_s=limits.speaker_budget_s,
                    clock=monotonic,
                    now=real_clock.now,
                    exclude=frozenset(settings.wifi.exclude),
                )
            return HttpSpeakerReader(client, budget_s=limits.speaker_budget_s, clock=monotonic, now=real_clock.now)

        with (
            httpx2.Client(timeout=limits.service_s, transport=transport or DeadlineTransport()) as service_http,
            httpx2.Client(timeout=limits.speaker_s, transport=transport or DeadlineTransport()) as speaker_http,
            httpx2.Client(timeout=limits.stream_s, transport=transport or DeadlineTransport()) as stream_http,
        ):
            yield SiteAccess(
                service=AfterTouchClient(
                    service_http,
                    base_url=settings.service_url,
                    auth=settings.admin.basic_auth(),
                    limits=ServiceCallLimits(
                        budget_s=limits.service_call_budget_s, max_body_bytes=limits.service_max_bytes
                    ),
                    clock=monotonic,
                ),
                speakers=reader(speaker_http),
                prober=HttpStreamProber(
                    stream_http,
                    max_bytes=limits.stream_max_bytes,
                    max_redirects=limits.stream_max_redirects,
                    budget_s=limits.stream_budget_s,
                    clock=monotonic,
                ),
                clock=real_clock,
            )

    return open_site
