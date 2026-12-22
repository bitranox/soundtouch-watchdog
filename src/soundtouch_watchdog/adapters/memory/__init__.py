"""In-memory adapter implementations for testing.

Provides lightweight implementations of all application ports that operate
entirely in memory -- no filesystem, no SMTP, no logging framework.

Contents:
    * :mod:`.clock` - In-memory clock setter and command runner (RecordingClockSetter, RecordingCommands)
    * :mod:`.config` - In-memory configuration adapters
    * :mod:`.email` - In-memory email adapters (EmailSpy class)
    * :mod:`.logging` - In-memory logging adapter
    * :mod:`.user` - A login with no name (NamelessLogin)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .clock import KnownPrograms, RecordingClockSetter, RecordingCommands
from .config import (
    deploy_configuration_in_memory,
    display_config_in_memory,
    get_config_in_memory,
    get_default_config_path_in_memory,
)
from .email import EmailSpy
from .install import InstallDoubles, install_ports_in_memory
from .logging import check_logging_config_in_memory, init_logging_in_memory
from .serve import (
    ClockedRunWithin,
    ClockedStop,
    RecordingTimers,
    ServeDoubles,
    SpyHeartbeat,
    SpyNotifier,
    SteppedMonotonic,
    configured_notifiers_in_memory,
    refuse_exit,
)
from .site import FakeClock, FakeSite, FakeSpeaker, FakeStream, FixedClock
from .state import HeldElsewhere
from .user import NamelessLogin

# Static conformance assertions
if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.process import TimedCommandRunner
    from soundtouch_watchdog.application.ports import (
        CheckLoggingConfig,
        ClockSetter,
        GetConfig,
        GetDefaultConfigPath,
        InitLogging,
        Which,
    )

    _assert_get_config: GetConfig = get_config_in_memory
    _assert_get_default_config_path: GetDefaultConfigPath = get_default_config_path_in_memory
    _assert_init_logging: InitLogging = init_logging_in_memory
    _assert_check_logging_config: CheckLoggingConfig = check_logging_config_in_memory
    _assert_clock_setter: ClockSetter = RecordingClockSetter()
    _assert_commands: TimedCommandRunner = RecordingCommands()
    _assert_which: Which = KnownPrograms()

__all__ = [
    "ClockedRunWithin",
    "ClockedStop",
    "EmailSpy",
    "FakeClock",
    "FakeSite",
    "FakeSpeaker",
    "FakeStream",
    "FixedClock",
    "HeldElsewhere",
    "InstallDoubles",
    "KnownPrograms",
    "NamelessLogin",
    "RecordingClockSetter",
    "RecordingCommands",
    "RecordingTimers",
    "ServeDoubles",
    "SpyHeartbeat",
    "SpyNotifier",
    "SteppedMonotonic",
    "check_logging_config_in_memory",
    "configured_notifiers_in_memory",
    "deploy_configuration_in_memory",
    "display_config_in_memory",
    "get_config_in_memory",
    "get_default_config_path_in_memory",
    "init_logging_in_memory",
    "install_ports_in_memory",
    "refuse_exit",
]
