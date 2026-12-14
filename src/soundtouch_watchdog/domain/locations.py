"""Preset locations: the three forms a speaker stores, and the one this watchdog writes.

An internet-radio preset does not hold its stream URL. It holds a LOCATION the speaker follows
to fetch a station document, in one of three forms found on migrated speakers:

* the relative Orion form ``/station?data=<blob>``, which AfterTouch's player writes. The speaker
  prepends the ``LOCAL_INTERNET_RADIO`` base URL its BMX registry advertises
  (``<service>/core02/svc-bmx-adapter-orion/prod/orion``);
* the absolute Orion form ``<service>/core02/svc-bmx-adapter-orion/prod/orion/station?data=<blob>``,
  which still plays and which AfterTouch's Health tab offers to rewrite into the relative form;
* the older ``<service>/custom/v1/playback/<base64url>`` form, which still plays and is still
  stored on speakers.

All three are READ by decoding the stream they wrap, because comparing location strings calls a
correct preset in another form missing. The relative Orion form is WRITTEN; the absolute one only
when a caller names the service explicitly, for a speaker that cannot resolve the relative form.
"""

from __future__ import annotations

import base64
import json
import math
import posixpath
import re
import urllib.parse
from dataclasses import dataclass
from typing import NoReturn, cast

__all__ = [
    "CLOUD_MARKERS",
    "ORION_BASE_PATH",
    "ORION_PATH",
    "PLAYBACK_PATH",
    "RELATIVE_ORION_PATH",
    "comparison_key",
    "data_parameter_count",
    "decode_stream",
    "is_absolute_orion",
    "is_cloud_host",
    "is_cloud_name",
    "orion_location",
    "relative_orion_location",
]

#: The path of the service's Orion adapter; the registry's ``LOCAL_INTERNET_RADIO`` base URL ends here.
ORION_BASE_PATH = "/core02/svc-bmx-adapter-orion/prod/orion"
#: What a relative location starts with; the speaker resolves it against the base above.
RELATIVE_ORION_PATH = "/station"
ORION_PATH = ORION_BASE_PATH + RELATIVE_ORION_PATH
PLAYBACK_PATH = "/custom/v1/playback/"
#: The path the service's playback route matches before its one ``{encodedURL}`` segment.
_PLAYBACK_ROUTE = PLAYBACK_PATH.rstrip("/")
CLOUD_MARKERS = ("bose.com", "bose.io", "bosecm.com")

_URL_SAFE_ALPHABET = "A-Za-z0-9_-"
_STANDARD_ALPHABET = "A-Za-z0-9+/"


def _padded(alphabet: str) -> re.Pattern[str]:
    return re.compile(rf"(?:[{alphabet}]{{4}})*(?:[{alphabet}]{{2}}==|[{alphabet}]{{3}}=)?", re.ASCII)


def _unpadded(alphabet: str) -> re.Pattern[str]:
    return re.compile(rf"(?:[{alphabet}]{{4}})*(?:[{alphabet}]{{2,3}})?", re.ASCII)


#: Go's four base64 decoders, each as the text it accepts in ONE alphabet plus that alphabet's
#: ``altchars``: ``URLEncoding``, ``StdEncoding``, ``RawURLEncoding``, ``RawStdEncoding``. Go also
#: skips CR and LF inside the text; these patterns do not, so such a blob reads as no stream
#: (fail-closed: the service plays it, nothing upstream writes it).
_GO_URL = (_padded(_URL_SAFE_ALPHABET), b"-_")
_GO_STD = (_padded(_STANDARD_ALPHABET), b"+/")
_GO_RAW_URL = (_unpadded(_URL_SAFE_ALPHABET), b"-_")
_GO_RAW_STD = (_unpadded(_STANDARD_ALPHABET), b"+/")

#: The fields of the struct AfterTouch's Orion handler unmarshals the blob into (``PlayCustomStream``,
#: v0.138.1). A key Go matches to one of them must hold a string or null, or the whole decode fails.
_ORION_FIELDS = ("streamUrl", "imageUrl", "name")
#: The non-ASCII characters Go's encoding/json folds onto a letter of a field name above when it
#: matches a key case-insensitively (``unicode.SimpleFold``). Enumerated over every rune in Go
#: 1.22, exactly two fold onto ASCII: LATIN SMALL LETTER LONG S onto "s" and KELVIN SIGN onto "k";
#: no field name holds a "k". Built with chr() to keep the source ASCII.
_GO_FOLDS_ONTO_ASCII = {chr(0x17F): "s"}

# What Go's json.Marshal escapes on top of JSON itself (its HTML-safe default). Upstream builds
# the blob with json.Marshal, so a byte-identical location needs the same escaping. The stdlib
# json module is used because its compact output plus these replacements is what the golden
# values were proven against, and this is not a hot path.
# The line/paragraph separator keys are built with chr() rather than as literal characters:
# ruff flags LINE SEPARATOR (U+2028) and PARAGRAPH SEPARATOR (U+2029) written inline as
# ambiguous (RUF001), and the code rules forbid suppressing a lint finding rather than
# solving it.
_GO_JSON_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    chr(0x2028): "\\u2028",
    chr(0x2029): "\\u2029",
}


def orion_location(stream_url: str, name: str, *, image_url: str = "", service: str = "") -> str:
    """Wrap a stream URL as the Orion station location AfterTouch's player writes.

    Byte for byte what upstream's ``BuildOrionLocation`` (v0.138.0) builds: Go's JSON field
    order and escaping, standard base64 with padding, ``url.QueryEscape``, in the relative form.
    With ``service`` it returns the absolute form instead, byte for byte what v0.137.1 built,
    for firmware that cannot resolve a relative location against its registry.

    Args:
        stream_url: The station's direct stream.
        name: Station name as the button shows it.
        image_url: Optional station artwork.
        service: Base URL the SPEAKER reaches the service at (its ``margeURL``); empty for the
            relative form.

    Returns:
        The location to store in a preset.

    Examples:
        >>> orion_location("https://a.example/s", "A").startswith("/station?data=")
        True
        >>> orion_location("https://a.example/s", "A", service="http://192.0.2.10:8000/").startswith(
        ...     "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=")
        True
    """
    payload = json.dumps(
        {"name": name, "imageUrl": image_url, "streamUrl": stream_url}, separators=(",", ":"), ensure_ascii=False
    )
    for char, escaped in _GO_JSON_ESCAPES.items():
        payload = payload.replace(char, escaped)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    relative = f"{RELATIVE_ORION_PATH}?data={urllib.parse.quote_plus(encoded, safe='')}"
    return f"{service.rstrip('/')}{ORION_BASE_PATH}{relative}" if service else relative


def relative_orion_location(location: str) -> str:
    """Reduce an Orion location to its relative form, or return ``""`` for anything else.

    Mirrors upstream's ``models.RelativeOrionLocation`` (v0.138.0): a relative location comes
    back unchanged; an absolute one on ANY host reduces when its path is exactly the Orion
    station path, keeping its raw query. Every other location, the legacy playback form
    included, is not an Orion location.

    Args:
        location: A preset location as the speaker or the service reports it.

    Returns:
        ``/station`` plus the raw query, or ``""``.

    Examples:
        >>> relative_orion_location("http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=x")
        '/station?data=x'
        >>> relative_orion_location("http://192.0.2.10:8000/custom/v1/playback/abc")
        ''
    """
    rest = location.removeprefix(RELATIVE_ORION_PATH)
    if rest != location and (not rest or rest.startswith("?")):
        return location
    try:
        parts = urllib.parse.urlsplit(location)
    except ValueError:
        return ""
    if not (parts.scheme and parts.netloc) or parts.path != ORION_PATH:
        return ""
    return RELATIVE_ORION_PATH + (f"?{parts.query}" if parts.query else "")


def is_absolute_orion(location: str) -> bool:
    """Is this an Orion location spelled with a host (the form the relative one replaces)?

    Examples:
        >>> is_absolute_orion("/station?data=x"), is_absolute_orion(
        ...     "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=x")
        (False, True)
    """
    relative = relative_orion_location(location)
    return bool(relative) and relative != location


def comparison_key(location: str) -> str:
    """What two locations must share to hold the same station.

    The wrapped stream when it decodes; otherwise the relative form of an Orion location (as
    upstream's ``CanonicalContentLocation`` compares radio presets); otherwise the location as is.

    Examples:
        >>> comparison_key("spotify:album:x")
        'spotify:album:x'
    """
    return decode_stream(location) or relative_orion_location(location) or location


def decode_stream(location: str) -> str:
    """Return the stream URL a stored location wraps, in any of the three forms, or ``""``.

    Read as the service reads it, since the speaker fetches what the service serves: the form is
    decided by the location's path, never by text elsewhere in it, and an Orion location's stream
    is its FIRST ``data`` parameter, a blank one included, decoded as the service decodes it (see
    :func:`_decode_orion`). The legacy form is the path the service routes to its playback handler
    once it has cleaned the path (``//custom/...`` and ``/a/../custom/...`` reach it,
    ``/prefix/custom/...`` does not), and its blob is read as a stream only when it is padded base64
    in one alphabet. The handler also plays any other blob as its percent-unescaped literal text
    (``http%3A%2F%2F...`` plays); that reads as no stream here on purpose (fail-closed): no upstream
    builder writes that form, and repair refuses the legacy form whatever it wraps.

    Args:
        location: A preset location as the speaker or the service reports it.

    Returns:
        The wrapped stream URL, or ``""`` for anything that is not one of the three forms.

    Examples:
        >>> decode_stream("spotify:album:x")
        ''
        >>> decode_stream("/station?data=&data=eyJzdHJlYW1VcmwiOiJodHRwOi8vYS5leGFtcGxlL3MifQ==")
        ''
        >>> decode_stream("http://h.example//custom/v1/playback/aHR0cDovL2EuZXhhbXBsZS9z")
        'http://a.example/s'
        >>> decode_stream("/custom/v1/playback/aHR0cDovL2E")
        ''
    """
    try:
        path = urllib.parse.urlsplit(location).path
    except ValueError:
        return ""
    blob = _routed_playback_blob(path)
    if blob is not None:
        return _decode_playback(blob)
    relative = relative_orion_location(location)
    data = _data_values(relative)
    return _decode_orion(data[0]) if data else ""


def data_parameter_count(location: str) -> int:
    """How many ``data`` parameters an Orion location carries, named as the service reads names.

    More than one is a location a check and the service could read apart: the service serves the
    first, so a location is shareable only with exactly one.

    Args:
        location: A preset location as the speaker or the service reports it.

    Returns:
        The count; ``0`` for anything that is not an Orion location.

    Examples:
        >>> data_parameter_count("/station?data=a&data=b"), data_parameter_count("/station?x=1")
        (2, 0)
    """
    return len(_data_values(relative_orion_location(location)))


def is_cloud_host(url: str) -> bool:
    """Does this URL's host belong to Bose's shut-down cloud?

    Whole domains only: ``bose.io`` and ``x.bose.io`` match, ``notbose.io`` and ``evil-bose.com``
    do not, so a look-alike host is not mistaken for the cloud (or the other way round).

    Examples:
        >>> is_cloud_host("http://content.api.bose.io/x"), is_cloud_host("http://192.0.2.10:8000")
        (True, False)
    """
    return is_cloud_name(urllib.parse.urlsplit(url).hostname or "")


def is_cloud_name(host: str) -> bool:
    """Is this host name one of Bose's shut-down cloud, by the whole-domain rule of :func:`is_cloud_host`?

    For a host already read out of a URL, so a caller that judged the URL's host one way does not
    have a second parser read it again.

    Examples:
        >>> is_cloud_name("Content.API.Bose.io"), is_cloud_name("notbose.io")
        (True, False)
    """
    host = host.lower()
    return any(host == marker or host.endswith("." + marker) for marker in CLOUD_MARKERS)


def _routed_playback_blob(path: str) -> str | None:
    """The blob the service's playback route takes from ``path``, or ``None`` when it routes elsewhere.

    The service cleans a path before routing it (chi's ``CleanPath``, which is Go's
    ``path.Clean``), routes ``/custom/v1/playback/{encodedURL}`` at its root only, and takes the
    blob as ONE path segment. ``posixpath.normpath`` cleans as Go does except that POSIX keeps
    exactly two leading slashes, which Go collapses to one.
    """
    cleaned = posixpath.normpath(path)
    if cleaned.startswith("//"):
        cleaned = cleaned[1:]
    route, _, blob = cleaned.rpartition("/")
    return blob if route == _PLAYBACK_ROUTE else None


def _decode_playback(encoded: str) -> str:
    # AfterTouch's playback handler decodes with Go's URLEncoding, then StdEncoding: padded text
    # in one alphabet. Any other blob it plays as its percent-unescaped literal text, which reads
    # as no stream here on purpose (see decode_stream). Upstream builds the blob padded, so a
    # preset it wrote decodes.
    for decoder in (_GO_URL, _GO_STD):
        decoded = _go_base64(decoder, encoded)
        if decoded is not None:
            try:
                return decoded.decode("utf-8")
            except UnicodeDecodeError:
                return ""
    return ""


def _go_base64(decoder: tuple[re.Pattern[str], bytes], text: str) -> bytes | None:
    """``text`` decoded as one of Go's base64 decoders decodes it, or ``None`` where Go refuses it."""
    pattern, altchars = decoder
    if not pattern.fullmatch(text):
        return None
    # The pattern admits only text in the one alphabet with no padding or valid padding, which
    # b64decode (padded up for the unpadded decoders) cannot refuse.
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=altchars, validate=True)


def _go_decode_base64_uri(text: str) -> bytes | None:
    """``text`` decoded as AfterTouch's ``decodeBase64URI`` (v0.138.1) decodes it, or ``None``.

    The same attempts in the same order, each in ONE alphabet: URL-safe as is, then padded up to a
    multiple of four, then standard likewise, then the two unpadded decoders. A text mixing the
    alphabets fails every attempt and the handler answers 500. Go trims surrounding whitespace
    first; this does not, so such a blob reads as no stream (fail-closed).
    """
    padded = text + "=" * (-len(text) % 4)
    attempts = ((_GO_URL, text), (_GO_URL, padded), (_GO_STD, text), (_GO_STD, padded))
    attempts += ((_GO_RAW_URL, text), (_GO_RAW_STD, text))
    for decoder, candidate in attempts:
        decoded = _go_base64(decoder, candidate)
        if decoded is not None:
            return decoded
    return None


def _data_values(relative: str) -> list[str]:
    # parse_qs applies form decoding (+ becomes space) to names and values alike, to match
    # upstream's Go r.URL.Query() in AfterTouch v0.137.1 (pkg/service/handlers/handlers_bmx_orion.go),
    # and keep_blank_values=True keeps "data=" and a bare "data" as the blank values Go keeps, so
    # the first value here is the one Go's Get("data") returns. A location with an unescaped + in
    # its data parameter thus reads as having no stream here too.
    if not relative:
        return []
    return urllib.parse.parse_qs(urllib.parse.urlsplit(relative).query, keep_blank_values=True).get("data", [])


@dataclass(frozen=True)
class _JsonObject:
    """A JSON object as its members in document order, duplicate keys kept, as Go walks them."""

    members: tuple[tuple[str, object], ...]


def _json_object(pairs: list[tuple[str, object]]) -> _JsonObject:
    return _JsonObject(tuple(pairs))


def _decode_orion(blob: str) -> str:
    """The stream AfterTouch's Orion handler serves for this ``data`` value, or ``""``.

    Bose's own adapter wrote base64url and the player writes the standard alphabet; the service
    reads either, one at a time (:func:`_go_decode_base64_uri`), then unmarshals the JSON into
    its struct (:func:`_served_stream`).
    """
    raw = _go_decode_base64_uri(blob)
    if raw is None:
        return ""
    try:
        # Strict JSON in valid UTF-8, read by the stdlib parser, which hands over every member in
        # order, duplicates included, where a dict would collapse them. NaN and Infinity refuse,
        # as Go refuses them, and so does a number too large to be finite. The parser recurses on
        # the C stack and raises RecursionError for nesting deeper than that stack holds.
        decoded: object = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_json_object,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
        )
    except ValueError, RecursionError:
        return ""
    # A lone surrogate escape refuses too, which Go would play as U+FFFD (fail-closed: nothing
    # upstream writes one).
    if not isinstance(decoded, _JsonObject) or _holds_lone_surrogate(decoded):
        return ""
    return _served_stream(decoded)


def _refuse_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not JSON")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is too large to be finite")
    return value


def _holds_lone_surrogate(document: _JsonObject) -> bool:
    pending: list[object] = [document]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, _JsonObject):
            for key, member in item.members:
                pending.extend((key, member))
        elif isinstance(item, list):
            pending.extend(cast("list[object]", item))
    return False


def _served_stream(document: _JsonObject) -> str:
    """The ``streamUrl`` Go's json.Unmarshal leaves in AfterTouch's struct, or ``""``.

    Go matches each key to a field exactly or case-insensitively, the last match winning, and
    decodes null as no change. Any key other than an exact ``streamUrl`` that Go matches to it
    refuses (fail-closed): which key wins then depends on the order and the fold rules of the Go
    the service was built with, and no upstream builder writes such a key. A field key holding
    anything but a string or null fails the whole decode, and the handler answers 500.
    """
    stream = ""
    for key, value in document.members:
        field = _go_field(key)
        if field is None:
            continue
        if field == "streamUrl" and key != field:
            return ""
        if value is None:
            continue
        if not isinstance(value, str):
            return ""
        if field == "streamUrl":
            stream = value
    return stream


def _go_field(key: str) -> str | None:
    """The field of the Orion struct Go's encoding/json decodes ``key`` into, or ``None``."""
    folded = "".join(_GO_FOLDS_ONTO_ASCII.get(char, char.lower() if char.isascii() else char) for char in key)
    return next((field for field in _ORION_FIELDS if folded == field.lower()), None)
