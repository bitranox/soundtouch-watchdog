"""``[watchdog.api]``: the status socket another program on this host asks."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from soundtouch_watchdog.domain.text import is_control_character

__all__ = ["SOCKET_NAME", "ApiSettings", "api_socket_path"]

#: The socket's file name in the directory systemd makes for the service.
SOCKET_NAME = "api.sock"
#: Linux keeps a socket's path in 108 bytes, the closing zero included.
_PATH_BYTES_MOST = 107
#: What Linux takes as a group name (32 characters at most).
_GROUP_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")


class ApiSettings(BaseModel, frozen=True, extra="forbid"):
    """Whether ``serve`` answers other programs of this host, where, and whom.

    Nothing asked there reaches a speaker. With ``change_settings`` off a caller sees the settings
    and changes none; the ``settings`` command changes them either way. ``socket_path`` is for a
    service manager that makes no runtime directory (a container) and for a caller that looks
    elsewhere; left empty, :func:`api_socket_path` says where the socket is. ``group`` is the group that
    may ask beside root and the service's own user, which has to be in it to hand it on.
    ``request_timeout_s`` bounds a request and, once more, its answer, so ``max_connections`` slow
    callers cannot hold the socket for long.

    Examples:
        >>> ApiSettings().enabled, ApiSettings().max_connections
        (True, 8)
    """

    enabled: bool = True
    socket_path: str = ""
    group: str = ""
    max_connections: int = Field(default=8, ge=1, le=64)
    request_timeout_s: int = Field(default=5, ge=1, le=60)
    change_settings: bool = True

    @field_validator("socket_path")
    @classmethod
    def _a_socket_can_be_there(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return cleaned
        if any(is_control_character(character) for character in cleaned):
            raise ValueError("holds a control character or an invisible formatting character")
        if not cleaned.startswith("/"):
            raise ValueError("must be an absolute path")
        if cleaned.endswith("/"):
            raise ValueError("names a directory; add the socket's file name")
        if len(cleaned.encode()) > _PATH_BYTES_MOST:
            raise ValueError(f"must not be longer than {_PATH_BYTES_MOST} bytes, the most a socket's path may have")
        return cleaned

    @field_validator("group")
    @classmethod
    def _a_group_name(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and _GROUP_NAME.fullmatch(cleaned) is None:
            raise ValueError("must be a group name: letters, digits, '_', '.' and '-', 32 characters at most")
        return cleaned


def api_socket_path(settings: ApiSettings, *, runtime_directory: str) -> Path | None:
    """Where the status socket is; ``None`` when there is none.

    Args:
        settings: The section.
        runtime_directory: What systemd put into ``RUNTIME_DIRECTORY``; empty without it. Two units
            on one host each have their own, so their sockets never meet.

    Examples:
        >>> print(api_socket_path(ApiSettings(), runtime_directory="/run/soundtouch-watchdog"))
        /run/soundtouch-watchdog/api.sock
        >>> api_socket_path(ApiSettings(), runtime_directory="") is None
        True
    """
    if not settings.enabled:
        return None
    if settings.socket_path:
        return Path(settings.socket_path)
    first = runtime_directory.partition(":")[0]
    return Path(first) / SOCKET_NAME if first else None
