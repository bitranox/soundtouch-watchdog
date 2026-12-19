"""The BMX registry check: does the service advertise a host the speakers actually use?

A speaker resolves a relative preset location, and every TuneIn request, against the base URL
the service's BMX registry advertises. AfterTouch builds those base URLs from its own
``server_url``, and a value persisted in its settings file beats the environment, so a cloned
container can advertise the host it was cloned from while every speaker still looks migrated.

Only the scheme, host and port are compared, each URL read through
:meth:`~.repair_types.ServiceOrigin.of_url`, the normalisation repair planning judges the same
registry with: one pass must never call a registry foreign and repair through it, nor the other
way round. A base URL two parsers could read apart (a backslash, userinfo or a percent sign in
its authority) names no origin and so counts as foreign. The expected ones are the service URL
the watchdog uses and every non-cloud ``margeURL`` a speaker reports: the watchdog may reach the service by another
name than the speakers do (loopback, a compose service name), and either being matched means
the registry names the service itself.

A base URL on a Bose cloud host is not judged: in AfterTouch's DNS mode the registry
legitimately advertises ``content.api.bose.io``, which the site's resolver redirects, and
whether DNS mode is on is behind the admin gate. So a Bose host advertised with DNS mode off goes
unreported, a limit CONFIG.md states.

A judged entry the registry does not carry at all is :func:`missing_services`' to report. That
needs no expected address, so it is judged on every registry that was read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .locations import is_cloud_name
from .repair_types import ServiceOrigin

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from .readings import BmxService

__all__ = ["JUDGED_SERVICES", "foreign_services", "missing_services"]

#: The registry entries a speaker needs for internet radio and TuneIn; others are not judged.
JUDGED_SERVICES = ("LOCAL_INTERNET_RADIO", "TUNEIN")


def foreign_services(registry: Sequence[BmxService], *, expected_urls: Iterable[str]) -> tuple[BmxService, ...]:
    """Return the judged registry entries whose scheme, host and port match none of ``expected_urls``.

    Args:
        registry: What the service's BMX registry advertises.
        expected_urls: Base URLs that name this service (the watchdog's own, the speakers').

    Returns:
        The foreign entries in registry order; empty when nothing can be compared.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import BmxService
        >>> entry = BmxService("TUNEIN", "http://198.51.100.20:8000/bmx/tunein")
        >>> [s.name for s in foreign_services((entry,), expected_urls=("http://192.0.2.10:8000",))]
        ['TUNEIN']
    """
    expected = {origin for origin in map(ServiceOrigin.of_url, expected_urls) if origin is not None}
    if not expected:
        return ()
    return tuple(
        service
        for service in registry
        if service.name in JUDGED_SERVICES and not _ours_or_cloud(ServiceOrigin.of_url(service.base_url), expected)
    )


def missing_services(registry: Sequence[BmxService]) -> tuple[str, ...]:
    """Return the names in :data:`JUDGED_SERVICES` that no registry entry carries, in that order.

    Matched by the exact name, as :func:`foreign_services` and the speakers match it. Whether a
    present entry names the right host is :func:`foreign_services`' question, not this one.

    Args:
        registry: What the service's BMX registry advertises.

    Returns:
        The missing names; empty when every judged entry is there.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import BmxService
        >>> missing_services((BmxService("LOCAL_INTERNET_RADIO", "http://192.0.2.10:8000/orion"),))
        ('TUNEIN',)
        >>> missing_services(())
        ('LOCAL_INTERNET_RADIO', 'TUNEIN')
    """
    present = {service.name for service in registry}
    return tuple(name for name in JUDGED_SERVICES if name not in present)


def _ours_or_cloud(origin: ServiceOrigin | None, expected: set[ServiceOrigin]) -> bool:
    # The cloud test reads the host the origin names, never the raw URL: a second parser could
    # take "http://192.0.2.10\@content.api.bose.io" for a Bose host and excuse it from judgement.
    return origin is not None and (origin in expected or is_cloud_name(origin.host))
