"""The state adapter: the state file's schema v1 and the store that reads and writes it."""

from __future__ import annotations

from .access import probe_state_access
from .document import SCHEMA_VERSION, StateDocument, document_of, state_of
from .settings_file import SettingsFile
from .store import (
    FileStateStore,
    LatchingFileStateStore,
    StoreSeams,
    check_serve_instance,
    serve_instance_lock,
    state_store_opener,
)

__all__ = [
    "SCHEMA_VERSION",
    "FileStateStore",
    "LatchingFileStateStore",
    "SettingsFile",
    "StateDocument",
    "StoreSeams",
    "check_serve_instance",
    "document_of",
    "probe_state_access",
    "serve_instance_lock",
    "state_of",
    "state_store_opener",
]
