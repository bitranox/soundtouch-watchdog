"""The settings whose names look secret to lib_layered_config but hold no secret.

lib_layered_config masks a value by its key's name in every redacted view (``config``, both
formats), and its name rule takes ``pass``, ``password``, ``secret``, ``token`` and ``_key`` as
stems wherever they stand between word boundaries. So ``site_pass_s`` (a pass interval) and
``extra_max_keys`` (a payload limit) are masked like a password, and an operator checking them
reads only the placeholder. The library takes the application's own list of such keys
(``read_config(not_sensitive=...)``); every other key keeps the name rule, so a setting nobody
listed stays masked when its name looks secret.

A :class:`~lib_layered_config.Config` keeps that list only where the library built it. A
``Config`` this application rebuilds (a ``--set`` override, a hidden URL login, a restored
``.env`` number) is made with :func:`app_config`, which carries the list, so no rebuild can show
the placeholder again for these keys.

lib_log_rich's scrubber is a separate mechanism: it matches exact key names from
``[lib_log_rich].scrub_patterns`` and never masks these keys in a log event.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from lib_layered_config import Config, NotSensitiveKeys

if TYPE_CHECKING:
    from collections.abc import Mapping

    from lib_layered_config.domain.config import SourceInfo

__all__ = ["NOT_SENSITIVE_KEYS", "app_config"]

#: Each path holds a duration, a switch, a count or a regular expression, never a credential.
#: The secrets (every ``SecretStr`` setting) are not listed and stay masked.
NOT_SENSITIVE_KEYS: Final[NotSensitiveKeys] = NotSensitiveKeys.of(
    [
        "watchdog.intervals.site_pass_s",
        "watchdog.intervals.station_pass_s",
        "watchdog.intervals.pass_deadline_s",
        "watchdog.messages.email.first_pass_summary",
        "watchdog.messages.ntfy.first_pass_summary",
        "lib_log_rich.payload_limits.extra_max_keys",
        "lib_log_rich.payload_limits.context_max_keys",
        # The patterns the scrubber applies: regular expressions keyed by the field they mask.
        "lib_log_rich.scrub_patterns.password",
        "lib_log_rich.scrub_patterns.secret",
        "lib_log_rich.scrub_patterns.token",
        "lib_log_rich.scrub_patterns.smtp_password",
    ]
)


def app_config(data: Mapping[str, object], provenance: Mapping[str, SourceInfo]) -> Config:
    """A configuration over ``data`` and ``provenance`` that redacts as the loaded one does.

    Args:
        data: The configuration tree.
        provenance: Where each dotted leaf came from.

    Returns:
        The configuration, carrying :data:`NOT_SENSITIVE_KEYS`.

    Examples:
        >>> shown = app_config({"watchdog": {"intervals": {"site_pass_s": 300}, "admin": {"password": "x"}}}, {})
        >>> redacted = shown.as_dict(redact=True)["watchdog"]
        >>> redacted["intervals"]["site_pass_s"], redacted["admin"]["password"]
        (300, '***REDACTED***')
    """
    return Config(data, provenance, NOT_SENSITIVE_KEYS)
