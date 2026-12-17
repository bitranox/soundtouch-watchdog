"""Write a preset to a speaker's own button over its local HTTP API: ``POST :8090/storePreset``.

The body is one ``<preset>`` holding a ``ContentItem`` of the radio source with the location byte
for byte as its source row holds it and the station's name, the request the guard's restore sends.
The speaker takes the preset and hands it to its account, which carries it to the stored copy and,
as the share allows, to the account's other speakers. Built only for a live short repair; no read path holds one.

A failed store says whether the speaker can have taken it
(:class:`~soundtouch_watchdog.domain.repair_types.AdoptFailure`), by the one rule of
:mod:`soundtouch_watchdog.adapters.http_post` an adopt and a press follow too: a connect that
failed sent nothing and a client error is the speaker refusing the preset; anything else that is
not a 2xx may have written. A 2xx answer whose body is an ``<errors>`` document is not a store
taken either: the speaker answered with an error, and since ``storePreset`` has no published
failure shape it may have written anyway, as an adopt answered ``success`` false may have.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from lxml import etree

from soundtouch_watchdog.adapters.http_post import PostFailure
from soundtouch_watchdog.domain.readings import RADIO_SOURCE
from soundtouch_watchdog.domain.repair_types import AdoptAttempt, AdoptFailure
from soundtouch_watchdog.domain.text import clip, strip_control_characters

from .writer import SpeakerWriter, post_xml

if TYPE_CHECKING:
    from collections.abc import Mapping

    from soundtouch_watchdog.domain.repair_types import RepairWrite

__all__ = ["HttpPresetStorer", "preset_body", "speaker_error"]

#: The most of a speaker's error names a store's detail line carries: it goes into logs and mail.
_ERROR_TEXT_CHARS = 120

#: What each answer that is no yes says of a store.
_FAILURES: Final[Mapping[PostFailure, AdoptFailure]] = MappingProxyType(
    {
        PostFailure.NOT_SENT: AdoptFailure.NOT_SENT,
        PostFailure.REFUSED: AdoptFailure.REFUSED,
        PostFailure.UNKNOWN: AdoptFailure.UNKNOWN,
    }
)


def preset_body(write: RepairWrite) -> bytes:
    """The ``storePreset`` body for ``write``: its button, location and name, escaped for XML.

    Serialized by lxml, the parser the speaker adapter reads with, so a location or a name holding
    ``&``, ``<`` or a quote reaches the speaker as the text it is.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef
        >>> from soundtouch_watchdog.domain.repair_types import RepairAction, RepairWrite
        >>> device = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
        >>> write = RepairWrite(RepairAction.STORE, device, 3, "/station?data=a&b", "R & B")
        >>> preset_body(write).decode()[:46]
        '<preset id="3"><ContentItem source="LOCAL_INTE'
        >>> body = preset_body(write)
        >>> b'location="/station?data=a&amp;b"' in body, b"<itemName>R &amp; B</itemName>" in body
        (True, True)
    """
    preset = etree.Element("preset", id=str(write.slot))
    item = etree.SubElement(
        preset,
        "ContentItem",
        source=RADIO_SOURCE,
        type="stationurl",
        location=write.location,
        sourceAccount="",
        isPresetable="true",
    )
    etree.SubElement(item, "itemName").text = write.name
    return etree.tostring(preset)


class HttpPresetStorer(SpeakerWriter):
    """Stores presets on speakers at their own addresses, each store under one deadline.

    Examples:
        >>> set(_FAILURES) == set(PostFailure)
        True
    """

    def store(self, write: RepairWrite) -> AdoptAttempt:
        """Send ``write`` to the speaker it names once; never raises for a failure.

        Args:
            write: The store, naming the speaker at the address it answered on.

        Returns:
            The attempt: a success when the speaker answered 2xx with anything but an ``<errors>``
            document, else why not.
        """
        deadline = self._deadline()
        what = f"POST /storePreset button {write.slot}"
        with self._client() as client:
            url = self._url(write.device.ip, "/storePreset")
            answer = post_xml(client, url, preset_body(write), deadline=deadline)
        if answer.failure is not None:
            return AdoptAttempt(write, f"{what}: {answer.said}", _FAILURES[answer.failure])
        error = speaker_error(answer.body)
        if error is not None:
            return AdoptAttempt(write, f"{what}: the speaker answered an error ({error})", AdoptFailure.UNKNOWN)
        return AdoptAttempt(write, f"{what}: taken")


def speaker_error(body: bytes) -> str | None:
    """The error a speaker's answer names when its body is an ``<errors>`` document; ``None`` otherwise.

    Each ``<error>`` gives its ``name`` attribute, or its text when it has none, one line, clipped.
    A body that is no XML, or XML of another root, names no error.

    Examples:
        >>> speaker_error(b'<errors deviceID="F0F000000001"><error name="CLIENT_XML_ERROR">bad</error></errors>')
        'CLIENT_XML_ERROR'
        >>> speaker_error(b"<errors><error>busy</error></errors>"), speaker_error(b"<errors/>")
        ('busy', 'errors')
        >>> speaker_error(b"<presets/>"), speaker_error(b""), speaker_error(b"not xml")
        (None, None, None)
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(body, parser=parser)
    except etree.XMLSyntaxError:
        return None
    if root.tag != "errors":
        return None
    names = [error.get("name") or (error.text or "").strip() for error in root.iter("error")]
    said = ", ".join(name for name in names if name) or "errors"
    return clip(strip_control_characters(said), _ERROR_TEXT_CHARS)
