"""Rebuilding a configuration with changed values while keeping where each value came from.

``Config.with_overrides`` records every key it supplies as layer ``override``, which is right for
``--set`` and wrong for a value this code only re-spells (a hidden URL credential for display, the
digits an unquoted ``.env`` number was written as): that value still came from its file or
variable, and ``config`` must keep saying so.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from .not_sensitive import app_config

if TYPE_CHECKING:
    from collections.abc import Mapping

    from lib_layered_config import Config
    from lib_layered_config.domain.config import SourceInfo

__all__ = ["with_data"]


def with_data(config: Config, data: Mapping[str, object]) -> Config:
    """A configuration holding ``data``, each leaf keeping the provenance ``config`` records for it.

    It redacts as the loaded configuration does (:func:`.app_config`).

    Args:
        config: The configuration whose provenance is kept.
        data: The new tree; a leaf key ``config`` has no provenance for gets none.

    Returns:
        The new configuration.

    Examples:
        >>> from lib_layered_config import Config
        >>> meta = {"a.b": {"layer": "dotenv", "path": "/x/.env", "key": "a.b"}}
        >>> rebuilt = with_data(Config({"a": {"b": 1}}, meta), {"a": {"b": "1"}})
        >>> rebuilt["a"]["b"], rebuilt.origin("a.b")["layer"]
        ('1', 'dotenv')
    """
    provenance: dict[str, SourceInfo] = {}
    for dotted in _leaf_keys(data, ""):
        origin = config.origin(dotted)
        if origin is not None:
            provenance[dotted] = origin
    return app_config(data, provenance)


def _leaf_keys(data: Mapping[str, object], prefix: str) -> list[str]:
    keys: list[str] = []
    for key, value in data.items():
        if isinstance(value, dict):
            keys.extend(_leaf_keys(cast("dict[str, object]", value), f"{prefix}{key}."))
        else:
            keys.append(f"{prefix}{key}")
    return keys
