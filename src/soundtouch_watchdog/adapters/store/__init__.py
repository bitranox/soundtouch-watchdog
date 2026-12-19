"""The store adapter: the watchdog's own SQLite database of Wi-Fi samples and the Wi-Fi set."""

from __future__ import annotations

from .sqlite import (
    DB_FILE_NAME,
    MIGRATIONS,
    SCHEMA_V1,
    SQLITE_FLOOR,
    PerCallWifiSet,
    RoundWritten,
    StoredWifiSet,
    WatchdogDb,
    fault_of,
    require_sqlite,
)

__all__ = [
    "DB_FILE_NAME",
    "MIGRATIONS",
    "SCHEMA_V1",
    "SQLITE_FLOOR",
    "PerCallWifiSet",
    "RoundWritten",
    "StoredWifiSet",
    "WatchdogDb",
    "fault_of",
    "require_sqlite",
]
