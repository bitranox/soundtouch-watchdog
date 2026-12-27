"""Each Wi-Fi speaker's last hour of samples, as a pass reads it for the ``wifi-link`` alert.

A pass asks a :class:`LinkWatch` once, right after it recorded the set of Wi-Fi speakers, so a speaker
that left the set is no longer read. The rule itself is
:mod:`~soundtouch_watchdog.domain.wifi_link`.

The samples are advisory to the pass: a database that cannot be read gives a view that says nothing
about any link, a warning at most once a wall-clock hour per fault, and the pass goes on. A database
nobody stored a sample in yet is no fault, and says nothing either.

Memory: one speaker's hour while it is read, one window per speaker after that; between passes the
hour of the last warning per fault and the names of the notifiers last warned about.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    WifiStoreError,
)
from ..domain.text import exception_text
from ..domain.wifi import HOUR_S
from ..domain.wifi_link import NO_LINKS, LinkView, link_window, sampled
from .wifi_set import HourlyCap

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..domain.wifi_link import LinkPolicy, LinkWindow
    from .ports import OpenSamples

__all__ = ["LinkWatch"]

logger = logging.getLogger(__name__)


class LinkWatch:
    """Reads every sampled speaker's last hour, for as long as ``serve`` runs."""

    def __init__(self, open_samples: OpenSamples) -> None:
        """Keep how the samples are opened; nothing warned about yet."""
        self._open_samples = open_samples
        self._warned = HourlyCap()
        self._deaf: tuple[str, ...] = ()

    def read(self, names: Mapping[str, str], *, policy: LinkPolicy, now: int) -> LinkView:
        """Read the last hour of every speaker in the Wi-Fi set but those the policy excludes.

        Args:
            names: Each speaker's name, by device id, for an exclusion by name.
            policy: The rule the windows are folded for.
            now: Epoch seconds of the pass.

        Returns:
            One window per speaker; no windows at all when the samples could not be read.
        """
        try:
            return LinkView(windows=self._windows(names, policy=policy, now=now))
        except DatabaseMissingError:
            return NO_LINKS
        except WifiStoreError as exc:
            self._warn(exc.fault.value, exc.detail, now=now)
        except (DatabaseNewerError, DatabaseOlderError, SqliteTooOldError) as exc:
            self._warn(type(exc).__name__, exception_text(exc), now=now)
        return NO_LINKS

    def tell_deaf(self, deaf: tuple[str, ...]) -> None:
        """Warn when a notifier is sent ``unreachable`` but not ``wifi-link``; once per list of names.

        Args:
            deaf: Those notifiers' names. While there is one, no ``unreachable`` alert is held back.
        """
        if deaf == self._deaf:
            return
        self._deaf = deaf
        if deaf:
            logger.warning(
                "wifi-link is switched off for %s, which is sent unreachable: no unreachable alert is held "
                "back for a lost Wi-Fi link, so one fault can give two alerts",
                ", ".join(deaf),
            )

    def _windows(self, names: Mapping[str, str], *, policy: LinkPolicy, now: int) -> dict[str, LinkWindow]:
        # A window that ends one interval before the running minute starts an hour before it.
        since = now - now % policy.interval_s - HOUR_S
        with self._open_samples() as reader:
            return {
                device_id: link_window(
                    reader.readings(device_id, since=since, until=now + 1),
                    now=now,
                    policy=policy,
                )
                for device_id in sampled(sorted(reader.wifi_set_ids()), names, exclude=policy.exclude)
            }

    def _warn(self, fault: str, detail: str, *, now: int) -> None:
        if self._warned.first_this_hour(fault, now):
            logger.warning(
                "Wi-Fi samples not read (%s): %s; this pass judges no Wi-Fi link (warned at most once an hour)",
                fault,
                detail,
                extra={"wifi_store_fault": fault},
            )
