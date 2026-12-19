"""Boundary models for the AfterTouch service's JSON (v0.137.1 and v0.138.0).

Only the fields the watchdog reads are declared; ``extra="ignore"`` lets the rest of each body
change upstream without breaking a pass. Field names follow the wire.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

__all__ = [
    "BmxRegistryBody",
    "BmxServiceEntry",
    "BmxServiceId",
    "ControlDevice",
    "ControlDevicesBody",
    "ControlInfo",
    "HealthBody",
    "StoredPresetsBody",
    "StoredPresetsData",
    "StoredRowBody",
    "VersionBody",
]


class HealthBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /health``. Its ``version`` field is NOT the release (it reads 0.0.1 on v0.137.1)."""

    status: str


class VersionBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/setup/version``."""

    version: str = ""


class BmxServiceId(BaseModel, frozen=True, extra="ignore"):
    """The ``id`` block of one registry entry."""

    name: str = ""


class BmxServiceEntry(BaseModel, frozen=True, extra="ignore"):
    """One entry of ``GET /bmx/registry/v1/services``. Aliased: ``id`` shadows a builtin and
    ``baseUrl`` is not a Python name."""

    service_id: BmxServiceId = Field(default_factory=BmxServiceId, alias="id")
    base_url: str = Field(default="", alias="baseUrl")


class BmxRegistryBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /bmx/registry/v1/services``: the services the speakers are told to use.

    ``bmx_services`` is required: a JSON object without it (a starting or misrouted web app's
    answer) is not the registry and is refused as unreadable, while a present empty list is a
    registry that advertises nothing.
    """

    bmx_services: list[BmxServiceEntry]


class ControlInfo(BaseModel, frozen=True, extra="ignore"):
    """The ``info`` block of one entry of ``GET /api/control/devices``."""

    device_id: str = ""
    name: str = ""


class ControlDevice(BaseModel, frozen=True, extra="ignore"):
    """One entry of ``GET /api/control/devices``, keyed by IP in the enclosing map."""

    info: ControlInfo | None = None


class ControlDevicesBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/control/devices``."""

    success: bool
    data: dict[str, ControlDevice] = Field(default_factory=dict[str, ControlDevice])


class StoredRowBody(BaseModel, frozen=True, extra="ignore"):
    """One row of ``GET /api/control/devices/{ip}/stored-presets/``."""

    index: int
    slot: int = 0
    location: str = ""
    name: str = ""
    verdict: str = ""


class StoredPresetsData(BaseModel, frozen=True, extra="ignore"):
    """The ``data`` block of a stored-presets answer. ``disagrees`` and ``slots`` are ignored:
    upstream computes them from the player's cached status (see Task 6, rule 7)."""

    available: bool
    rows: list[StoredRowBody] = Field(default_factory=list[StoredRowBody])


class StoredPresetsBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/control/devices/{ip}/stored-presets/``."""

    success: bool
    data: StoredPresetsData
