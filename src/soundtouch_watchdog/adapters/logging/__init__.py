"""Logging adapter - lib_log_rich setup.

Provides centralized logging initialization for all entry points.

Contents:
    * :func:`.setup.init_logging` - Idempotent logging initialization
    * :func:`.setup.check_logging_config` - Judge logging settings without starting logging
    * :mod:`.secret_filter` - Mask the configured secrets in every log record
"""

from __future__ import annotations

from .setup import check_logging_config, init_logging

__all__ = ["check_logging_config", "init_logging"]
