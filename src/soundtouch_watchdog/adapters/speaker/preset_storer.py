"""Write a preset to a speaker's own button over its local HTTP API: ``POST :8090/storePreset``.

The body is one ``<preset>`` holding a ``ContentItem`` of the radio source with the location byte
for byte as its source row holds it and the station's name, the request the guard's restore sends.
The speaker takes the preset and hands it to its account, which carries it to the stored copy and
to every speaker of the account. Built only for a live short repair; no read path holds one.

A failed store says whether the speaker can have taken it, by the rule an adopt's failure follows
(:class:`~soundtouch_watchdog.domain.repair_types.AdoptFailure`): a connect that failed sent
nothing and a client error is the speaker refusing the preset; anything else may have written.
A 2xx answer whose body is an ``<errors>`` document is not a store taken: the speaker answered
with an error, and since ``storePreset`` has no published failure shape it may have written
anyway, as an adopt answered ``success`` false may have.
"""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2
from lxml import etree

from soundtouch_watchdog.adapters.deadline_transport import DeadlineTransport, bounded_by
from soundtouch_watchdog.adapters.http_body import UNENCODED, BodyRefusedError, Deadline, read_capped
from soundtouch_watchdog.domain.readings import RADIO_SOURCE
from soundtouch_watchdog.domain.repair_types import AdoptAttempt, AdoptFailure
from soundtouch_watchdog.domain.text import clip, exception_text, strip_control_characters

from .parse import MAX_BODY_BYTES
from .reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.repair_types import RepairWrite

__all__ = ["HttpPresetStorer", "preset_body", "speaker_error"]

#: The most of a speaker's error names a store's detail line carries: it goes into logs and mail.
_ERROR_TEXT_CHARS = 120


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


class HttpPresetStorer:
    """Stores presets on speakers at their own addresses, each store under one deadline."""

    def __init__(
        self,
        *,
        timeout_s: float,
        budget_s: float,
        port: int = SPEAKER_PORT,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep what bounds each store.

        Args:
            timeout_s: The client's per-read timeout (``timeouts.speaker_s``).
            budget_s: The deadline over one store (``timeouts.speaker_budget_s``).
            port: The speakers' API port.
            transport: The HTTP transport; the deadline-bounded one when ``None`` (a test passes
                ``FakeSite.transport()``).
            clock: The monotonic clock the deadline is measured on.
        """
        self._timeout_s = timeout_s
        self._budget_s = budget_s
        self._port = port
        self._transport = transport
        self._monotonic = clock

    @property
    def call_budget_s(self) -> float:
        """The longest one :meth:`store` takes."""
        return self._budget_s

    def store(self, write: RepairWrite) -> AdoptAttempt:
        """Send ``write`` to the speaker it names once; never raises for a failure.

        Args:
            write: The store, naming the speaker at the address it answered on.

        Returns:
            The attempt: a success when the speaker answered 2xx with anything but an ``<errors>``
            document, else why not.
        """
        deadline = Deadline.after(self._budget_s, clock=self._monotonic)
        transport = self._transport if self._transport is not None else DeadlineTransport()
        url = httpx2.URL(scheme="http", host=write.device.ip, port=self._port, path="/storePreset")
        what = f"POST /storePreset button {write.slot}"
        headers = {**UNENCODED, "Content-Type": "application/xml"}
        try:
            with (
                httpx2.Client(timeout=self._timeout_s, transport=transport) as client,
                bounded_by(deadline),
                client.stream("POST", url, content=preset_body(write), headers=headers) as response,
            ):
                body = read_capped(response, limit=MAX_BODY_BYTES, deadline=deadline)
                status = response.status_code
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            return AdoptAttempt(write, f"{what}: {exception_text(exc)}", AdoptFailure.NOT_SENT)
        except (BodyRefusedError, httpx2.HTTPError) as exc:
            return AdoptAttempt(write, f"{what}: {exception_text(exc)}", AdoptFailure.UNKNOWN)
        if HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
            return AdoptAttempt(write, f"{what}: HTTP {status}", AdoptFailure.REFUSED)
        if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return AdoptAttempt(write, f"{what}: HTTP {status}", AdoptFailure.UNKNOWN)
        error = speaker_error(body)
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
