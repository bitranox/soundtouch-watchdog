"""The status socket: what the running watchdog tells another program on the same host."""

from __future__ import annotations

from .answers import Answers
from .server import SocketConfig, SocketRefusedError, StatusSocket

__all__ = ["Answers", "SocketConfig", "SocketRefusedError", "StatusSocket"]
