"""The notifiers: the ways the watchdog reaches its owner, each behind the ``Notifier`` port."""

from __future__ import annotations

from .email import EmailNotifier, email_configured
from .ntfy import NtfyNotifier

__all__ = ["EmailNotifier", "NtfyNotifier", "email_configured"]
