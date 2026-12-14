"""Adapters for a SoundTouch speaker: its local HTTP API, read-only, and its clock, set over ssh."""

from __future__ import annotations

from .reader import SPEAKER_PORT, HttpSpeakerReader
from .ssh_clock import SshClockSetter

__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "SshClockSetter"]
