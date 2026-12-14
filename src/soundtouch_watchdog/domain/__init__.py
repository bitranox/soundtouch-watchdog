"""Domain layer - pure business logic with no I/O or framework dependencies.

Contains entities, value objects, and domain services that form the core
business logic of the application. One accepted exception: rendering a
traceback for log text reads each frame's source line through the standard
library's linecache, which opens the source file on disk.

Contents:
    * :mod:`.enums` - Domain enumerations (OutputFormat, DeployTarget)
    * :mod:`.errors` - Domain exception types
"""

from __future__ import annotations

from .enums import DeployTarget, OutputFormat
from .errors import ConfigurationError, DeliveryError, InvalidRecipientError

__all__ = [
    # Errors
    "ConfigurationError",
    "DeliveryError",
    # Enums
    "DeployTarget",
    "InvalidRecipientError",
    "OutputFormat",
]
