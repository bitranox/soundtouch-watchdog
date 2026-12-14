"""Judge what a candidate stream URL returned. Ported from soundtouch-decloud's validate logic.

The content type alone is not enough, and trusting it is the trap: an .m3u playlist is served as
``audio/x-mpegurl``, so a check for ``audio/`` passes a text file that holds no audio, and a
preset built on it is accepted and never plays. HLS is separated because the speaker cannot play
a segment list, so resolving it gains nothing.
"""

from __future__ import annotations

from http import HTTPStatus

from .readings import StreamVerdict

__all__ = ["PLAYLIST_TYPES", "classify_stream", "playlist_targets"]

PLAYLIST_TYPES = (
    "audio/x-mpegurl",
    "audio/mpegurl",
    "application/x-mpegurl",
    "audio/x-scpls",
    "application/pls+xml",
    "audio/scpls",
)
_AUDIO_LIKE = ("application/ogg", "video/mp2t")


def classify_stream(status: int | None, content_type: str, head: str) -> StreamVerdict:
    """Classify one fetch of a stream URL.

    Examples:
        >>> classify_stream(200, "audio/mpeg", "").value
        'audio'
        >>> classify_stream(200, "audio/x-mpegurl", "http://x/y").value
        'playlist'
    """
    if status is None or status >= HTTPStatus.BAD_REQUEST:
        return StreamVerdict.DEAD
    ctype = content_type.split(";", 1)[0].strip().lower()
    if "#EXT-X-" in head:
        return StreamVerdict.HLS
    if ctype in PLAYLIST_TYPES or head.lstrip().startswith(("#EXTM3U", "[playlist]")):
        return StreamVerdict.PLAYLIST
    if ctype.startswith("audio/") or ctype in _AUDIO_LIKE:
        return StreamVerdict.AUDIO
    return StreamVerdict.NOT_AUDIO


def playlist_targets(body: str) -> tuple[str, ...]:
    """The http(s) stream URLs an .m3u or .pls body lists, in order, without duplicates."""
    found: list[str] = []
    for line in body.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        candidate = text.split("=", 1)[1].strip() if text.lower().startswith("file") and "=" in text else text
        if candidate.startswith(("http://", "https://")) and candidate not in found:
            found.append(candidate)
    return tuple(found)
