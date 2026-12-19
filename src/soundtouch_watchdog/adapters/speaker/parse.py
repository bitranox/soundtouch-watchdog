"""Parse a SoundTouch speaker's XML answers into domain readings.

The body comes from the network, so it is treated as hostile: a body over MAX_BODY_BYTES is
refused before parsing, and lxml runs with entity resolution, DTD loading and network access
off. A parser is built per call because an lxml parser must not be shared between the threads
that read several speakers at once.
"""

from __future__ import annotations

import re

from lxml import etree

from soundtouch_watchdog.domain.locations import decode_stream
from soundtouch_watchdog.domain.readings import RADIO_SOURCE, NowPlaying, Preset, SpeakerInfo
from soundtouch_watchdog.domain.text import exception_text
from soundtouch_watchdog.domain.wifi import NetworkInfo, NetworkInterface

__all__ = [
    "MAX_BODY_BYTES",
    "SpeakerBodyError",
    "parse_clock",
    "parse_info",
    "parse_network_info",
    "parse_now_playing",
    "parse_presets",
    "parse_radio_ready",
    "parse_wedged",
    "wedged_by",
]

#: Far above any real answer (a /presets body with six buttons is about 3 KB).
MAX_BODY_BYTES = 262_144

# ``str.isdigit()`` accepts Unicode digits ("2" superscript, etc.) that ``int()`` then refuses,
# and a decimal string of thousands of digits makes ``int()`` refuse too (Python's integer string
# conversion limit). Match ASCII digits only, bounded well above any real value, so a hostile
# body is skipped like any other malformed one rather than raising past the callers below.
#: A preset button number: SoundTouch speakers expose at most a handful of buttons, so 3 digits
#: (up to 999) is generous headroom.
_PRESET_SLOT = re.compile(r"[0-9]{1,3}")
#: A Unix epoch in seconds: 10 digits covers every date through the year 2286.
_EPOCH_SECONDS = re.compile(r"[0-9]{1,10}")
#: The source a speaker stuck in setup names before anyone touched it.
_SETUP_SOURCE = "SETUP"


class SpeakerBodyError(ValueError):
    """A speaker answered with something that is not the document asked for."""


def parse_info(body: bytes) -> SpeakerInfo:
    """Read ``/info``: identity, the account the speaker reports, and its ``margeURL``."""
    root = _parse(body, "info")
    return SpeakerInfo(
        device_id=root.get("deviceID", ""),
        name=(root.findtext("name") or "").strip(),
        account=(root.findtext("margeAccountUUID") or "").strip(),
        marge_url=(root.findtext("margeURL") or "").strip(),
    )


def parse_presets(body: bytes) -> tuple[Preset, ...]:
    """Read ``/presets``: one ``Preset`` per button that holds something, ordered by button.

    Raises:
        SpeakerBodyError: The body is not ``<presets>``, or it reports one button twice; keeping
            either copy would hide the other from the stored-copy comparison.
    """
    found: list[Preset] = []
    for element in _parse(body, "presets").iter("preset"):
        item = element.find("ContentItem")
        slot_text = element.get("id", "")
        if item is None or not _PRESET_SLOT.fullmatch(slot_text):
            continue
        if any(p.slot == int(slot_text) for p in found):
            raise SpeakerBodyError(f"/presets reports button {int(slot_text)} twice")
        location = item.get("location", "")
        found.append(
            Preset(
                slot=int(slot_text),
                name=(item.findtext("itemName") or "").strip(),
                source=item.get("source", ""),
                location=location,
                stream=decode_stream(location),
            )
        )
    return tuple(sorted(found, key=lambda preset: preset.slot))


def parse_radio_ready(body: bytes) -> bool:
    """Read ``/sources``: is the internet-radio source mounted?

    The entries are self-closing tags whose status is an attribute; matching a text label finds
    nothing and reports every source missing.
    """
    root = _parse(body, "sources")
    return any(item.get("source") == RADIO_SOURCE and item.get("status") == "READY" for item in root.iter("sourceItem"))


def parse_wedged(body: bytes) -> bool:
    """Read ``/now_playing``: is the state machine stuck in setup?

    Two shapes, both from the owner's journal: ``source="SETUP"`` before anyone touched the box,
    and ``EVENT_IN_WRONG_STATE`` (sent with HTTP 500) once a button was pressed. The size check
    runs before either shape is matched, so an oversized body is refused even though the
    ``EVENT_IN_WRONG_STATE`` shortcut never calls ``_parse``.
    """
    return wedged_by(parse_now_playing(body))


def wedged_by(playing: NowPlaying | None) -> bool:
    """Whether what :func:`parse_now_playing` read is the wedge: no source at all, or ``SETUP``.

    The reader parses ``/now_playing`` once and asks this of the result, so the body is never read
    twice.

    Examples:
        >>> wedged_by(None), wedged_by(NowPlaying(source="SETUP", device_id=""))
        (True, True)
        >>> wedged_by(NowPlaying(source="STANDBY", device_id="F0F000000001"))
        False
    """
    return playing is None or playing.source == _SETUP_SOURCE


def parse_now_playing(body: bytes) -> NowPlaying | None:
    """Read ``/now_playing``: the source the speaker plays from and the device id it names.

    ``None`` for the ``EVENT_IN_WRONG_STATE`` answer, which names no source; :func:`parse_wedged`
    reads that answer as wedged. Like it, the size check runs first.

    Examples:
        >>> parse_now_playing(b'<nowPlaying deviceID="F0F000000001" source="STANDBY"/>')
        NowPlaying(source='STANDBY', device_id='F0F000000001')
        >>> parse_now_playing(b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>") is None
        True
    """
    _refuse_oversized(body)
    if b"EVENT_IN_WRONG_STATE" in body:
        return None
    root = _parse(body, "nowPlaying")
    return NowPlaying(source=root.get("source", ""), device_id=root.get("deviceID", ""))


def parse_clock(body: bytes) -> int | None:
    """Read ``/clockTime``: the speaker's UTC clock in epoch seconds, or None if it gives none."""
    value = _parse(body, "clockTime").get("utcTime", "")
    if not _EPOCH_SECONDS.fullmatch(value):
        return None
    parsed = int(value)
    return parsed if parsed > 0 else None


def parse_network_info(body: bytes) -> NetworkInfo:
    """Read ``/networkInfo``: one interface per ``interfaces/interface`` element, in the answer's order.

    Only the attributes the Wi-Fi set is judged by are kept (``type``, ``name``, ``state`` and
    ``ipAddress``); a missing one reads as ``""``. The values are kept as the speaker wrote them:
    the interface name is untrusted until :class:`~soundtouch_watchdog.domain.wifi.Interface`
    accepts it. Memory: the one capped body and one small record per element in it.

    Args:
        body: The answer's body.

    Returns:
        The interfaces the answer lists.

    Raises:
        SpeakerBodyError: The body is over :data:`MAX_BODY_BYTES`, not XML, or not ``<networkInfo>``.

    Examples:
        >>> body = b'<networkInfo><interfaces><interface name="wlan0"/></interfaces></networkInfo>'
        >>> parse_network_info(body).interfaces[0].name
        'wlan0'
        >>> parse_network_info(b"<info/>")
        Traceback (most recent call last):
        ...
        soundtouch_watchdog.adapters.speaker.parse.SpeakerBodyError: expected <networkInfo>, got <info>
    """
    root = _parse(body, "networkInfo")
    return NetworkInfo(
        interfaces=tuple(
            NetworkInterface(
                kind=element.get("type", ""),
                name=element.get("name", ""),
                state=element.get("state", ""),
                ip=element.get("ipAddress", ""),
            )
            for element in root.iterfind("interfaces/interface")
        )
    )


def _refuse_oversized(body: bytes) -> None:
    if len(body) > MAX_BODY_BYTES:
        raise SpeakerBodyError(f"refusing a {len(body)} bytes body (limit {MAX_BODY_BYTES})")


# No return annotation: the type is lxml's _Element, which types-lxml declares private, so
# naming it trips pyright's reportPrivateUsage. Inferred, it stays fully typed without a
# suppression, which is also why no function here takes an element as a parameter.
def _parse(body: bytes, expected: str):
    _refuse_oversized(body)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(body, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise SpeakerBodyError(f"not XML: {exception_text(exc)}") from exc
    if root.tag != expected:
        raise SpeakerBodyError(f"expected <{expected}>, got <{root.tag}>")
    return root
