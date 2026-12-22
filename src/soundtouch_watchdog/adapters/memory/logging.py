"""In-memory logging adapter for testing.

Starts a quiet, minimal ``lib_log_rich`` runtime, so a command run under the testing
composition has a live runtime to log and bind against.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import lib_log_rich.runtime
from lib_log_rich.domain import LogLevel

if TYPE_CHECKING:
    from lib_layered_config import Config


def init_logging_in_memory(config: Config, *, dotenv_path: str | None = None) -> None:
    """Start a quiet lib_log_rich runtime for tests, unless one is already running.

    Every CLI command binds job context onto the process-global lib_log_rich
    runtime (``lib_log_rich.runtime.bind(...)``), so a true no-op here leaves that
    call with nothing to bind to: it raises ``RuntimeError('lib_log_rich.init()
    must be called before using the logging API')`` the moment a command under
    test reaches it. This starts a minimal runtime instead, scoped to tests.

    Journald, the Windows event log, Graylog and the background queue are all
    turned off (a test double has no business writing to any of those, and a
    queue means a background thread pytest would otherwise have to reap), and
    the console level is raised to ERROR so ordinary INFO-level command logging
    stays off stdout/stderr and cannot contaminate what a test asserts on.
    Unlike the production initializer (:func:`soundtouch_watchdog.adapters.
    logging.setup.init_logging`), this never loads a ``.env`` file: a test run
    must not pick up the developer's own environment.

    Args:
        config: Layered configuration object. Unused; satisfies the
            ``InitLogging`` protocol shared with the production initializer.
            The test runtime is fixed and does not vary with configuration
            content.
        dotenv_path: Unused for the same reason: no ``.env`` is read.
    """
    if lib_log_rich.runtime.is_initialised():
        return
    lib_log_rich.runtime.init(
        lib_log_rich.runtime.RuntimeConfig(
            service="soundtouch-watchdog-test",
            environment="test",
            console_level=LogLevel.ERROR,
            enable_journald=False,
            enable_eventlog=False,
            enable_graylog=False,
            queue_enabled=False,
        )
    )


def check_logging_config_in_memory(config: Config) -> None:
    """Refuse nothing: the test runtime ignores the configuration, so no setting in it can break it.

    :func:`init_logging_in_memory` starts a fixed runtime whatever the configuration holds.

    Args:
        config: Unused; satisfies the ``CheckLoggingConfig`` protocol.

    Example:
        >>> from lib_layered_config import Config
        >>> check_logging_config_in_memory(Config({"lib_log_rich": {"rate_limit": "100:60"}}, {}))
    """


__all__ = ["check_logging_config_in_memory", "init_logging_in_memory"]
