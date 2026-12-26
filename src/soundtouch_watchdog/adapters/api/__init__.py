"""The status socket: what the running watchdog tells another program on the same host, and lets it change."""

from __future__ import annotations

from .answers import Answers
from .server import SocketConfig, SocketRefusedError, StatusSocket
from .settings_answers import SettingsAnswers

__all__ = ["Answers", "SettingsAnswers", "SocketConfig", "SocketRefusedError", "StatusSocket"]
