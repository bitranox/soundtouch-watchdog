"""Adapters for a SoundTouch speaker: its local HTTP API, read-only, and ssh to it, which sets its clock."""

from __future__ import annotations

from .reader import SPEAKER_PORT, HttpSpeakerReader
from .ssh import SpeakerShell
from .ssh_clock import SshClockSetter

__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "SpeakerShell", "SshClockSetter"]
