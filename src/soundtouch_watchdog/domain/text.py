"""Text a speaker or the AfterTouch service reported, made safe to put on a line.

None of it is trusted: a name can carry a newline that forges a line of its own, an ESC byte that
starts a terminal control sequence, or a Unicode format character such as a bidi override that
makes a station name display as something it is not. Once such text is joined into a message, a
newline inside a field can no longer be told from one between lines, so every field is cleaned
before it joins.
"""

from __future__ import annotations

import re
import traceback
import unicodedata
from typing import Self
from urllib.parse import urlsplit

__all__ = [
    "Clipped",
    "clip",
    "clip_bytes",
    "cut_at_url",
    "describe_exception",
    "exception_text",
    "is_control_character",
    "plural",
    "scrubbed_traceback",
    "strip_control_characters",
    "without_url_secrets",
]

#: What ``exception_text`` and ``describe_exception`` give when ``str(exc)`` itself raises: the
#: same wording ``traceback``'s own formatter falls back to for the identical case.
_STR_FAILED = "<exception str() failed>"

#: Unicode general categories removed from reported text. ``Cc`` is exactly the C0 (0x00-0x1F,
#: includes ESC) and C1 (0x7F, 0x80-0x9F) control characters: a speaker or the AfterTouch service
#: is a network peer, so a name, version string or error detail it reports can carry a raw escape
#: sequence that, printed as-is, rewrites what the owner's terminal shows. ``Cf`` is the "format"
#: characters: bidi overrides (U+202E RIGHT-TO-LEFT OVERRIDE and kin), zero-width characters
#: (U+200B ZERO WIDTH SPACE, U+200D ZERO WIDTH JOINER) and the soft hyphen (U+00AD), with which a
#: station name can display as something other than what was reported. Decision: strip all of
#: Cf; a ZWJ emoji sequence degrading to its separate parts is an acceptable cost, a spoofed name
#: is not. ``Zl`` and ``Zp`` are U+2028 LINE SEPARATOR and U+2029 PARAGRAPH SEPARATOR, the only
#: characters outside Cc on which ``str.splitlines()`` breaks a line, so without them cleaned text
#: could still be two lines. Printable Unicode (umlauts, CJK, an ordinary emoji) is in none of these.
_STRIPPED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
#: A scheme and its ``://`` inside free text: the group ``url`` starts at its first letter, and
#: ``lead`` is what cannot start a scheme before it. A match starts only where a run of scheme
#: characters does and gives nothing of it back: tried from every character of a long run, the
#: search would take the square of its length, and a peer chooses how long a name it sends.
_SCHEME = re.compile(r"(?<![A-Za-z0-9+.-])(?P<lead>[0-9+.-]*+)(?P<url>[A-Za-z][A-Za-z0-9+.-]*+://)")
#: A URL inside free text: a scheme, then everything up to a blank or a quote.
_URL = re.compile(_SCHEME.pattern.removesuffix(")") + r"[^\s'\"<>]+)")
_REDACTED_REST = "/..."
#: What names a host at the start of a URL's address part: a name or an address, and a port.
_HOST = re.compile(r"(?:[\w.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]+)?")


def is_control_character(character: str) -> bool:
    """Whether ``character`` is one :func:`strip_control_characters` removes.

    Args:
        character: One character.

    Returns:
        True for a C0 or C1 control character, a Unicode format character, or a line or paragraph
        separator; False for anything printable.

    Examples:
        >>> is_control_character("\\x1b"), is_control_character("\\u00ad"), is_control_character("a")
        (True, True, False)
    """
    return unicodedata.category(character) in _STRIPPED_CATEGORIES


def strip_control_characters(text: str) -> str:
    """Remove C0/C1 control characters, Unicode format characters and line separators from ``text``.

    Args:
        text: The text as read from the network.

    Returns:
        ``text`` with every C0 and C1 control character (newlines and ESC included), every
        Unicode category Cf format character (bidi overrides, zero-width characters, the soft
        hyphen) and the Unicode line and paragraph separators removed, so it is one line; other
        printable Unicode such as umlauts, CJK text or an ordinary emoji is unaffected.

    Examples:
        >>> strip_control_characters("Speaker \\x1bred")
        'Speaker red'
        >>> strip_control_characters("Kitchen\\u202e")
        'Kitchen'
    """
    return "".join(character for character in text if not is_control_character(character))


def clip(text: str, limit: int) -> str:
    """Cut ``text`` to at most ``limit`` characters, marking a cut with ``...``.

    Args:
        text: The text to bound.
        limit: The most characters kept; at least 4, so a cut still shows one.

    Returns:
        ``text`` unchanged when it fits, else its start and ``...``, ``limit`` characters in all.

    Examples:
        >>> clip("Kitchen", 10), clip("Living room speaker", 10)
        ('Kitchen', 'Living ...')
    """
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Clipped(str):
    """A text cut by :func:`clip` that still knows how it went on, so it can be translated and cut then.

    Cut first, a sentence has lost its end and no language knows it any more. It is a plain ``str``
    to everything else; put into a longer text it is only its cut self.

    Attributes:
        uncut: The text before the cut, itself bounded to four times ``limit``: a peer chooses how
            long a text it sends, and a language is searched for in all of it.
        limit: The most characters shown.

    Examples:
        >>> cut = Clipped("Living room speaker", 10)
        >>> cut, cut.uncut, cut == clip("Living room speaker", 10)
        ('Living ...', 'Living room speaker', True)
    """

    uncut: str
    limit: int

    def __new__(cls, text: str, limit: int) -> Self:
        """``text`` cut to ``limit`` characters."""
        cut = super().__new__(cls, clip(text, limit))
        cut.uncut = clip(text, 4 * limit)
        cut.limit = limit
        return cut


def clip_bytes(text: str, limit: int) -> str:
    """Cut ``text`` to at most ``limit`` bytes of UTF-8, between two characters, marking a cut with ``...``.

    Args:
        text: The text to bound.
        limit: The most bytes kept; at least 7, so a cut still shows one character of any script.

    Returns:
        ``text`` unchanged when it fits, else as many whole characters as fit before the ``...``.

    Examples:
        >>> clip_bytes("K\u00fcche", 6), clip_bytes("K\u00fcche", 5)
        ('K\u00fcche', 'K...')
    """
    # surrogatepass: a path that is not UTF-8 holds lone surrogates, which the strict default refuses.
    encoded = text.encode("utf-8", "surrogatepass")
    if len(encoded) <= limit:
        return text
    # A cut inside a character leaves an incomplete sequence at the end; "ignore" drops it.
    return encoded[: limit - 3].decode("utf-8", "ignore") + "..."


def plural(count: int, word: str) -> str:
    """``count`` and ``word``, with an ``s`` unless the count is one: how a message counts things.

    Args:
        count: How many there are.
        word: The singular noun; its plural is the noun with an ``s``.

    Returns:
        The count and the noun, such as ``1 alert`` or ``3 clock repairs``.

    Examples:
        >>> plural(1, "alert"), plural(0, "speaker"), plural(3, "clock repair")
        ('1 alert', '0 speakers', '3 clock repairs')
    """
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def without_url_secrets(text: str) -> str:
    """``text`` with every URL in it cut to its scheme, host and port.

    An exception's text can quote the URL it failed on, and a URL can carry a secret anywhere
    after its host: a dead-man service's token in the path, a key in the query, credentials
    before the host. So everything but ``scheme://host[:port]`` goes, marked ``/...`` when there
    was more; the host stays, since it is what tells the owner which peer failed.

    Only a URL that starts with a scheme (``https://...``) is found: a path quoted on its own,
    such as ``404 for /ping/<token>``, passes through unchanged. It is a heuristic for text the
    watchdog does not control, not a guarantee; an adapter that holds a secret keeps its own
    exceptions from quoting it.

    Args:
        text: Text that may quote URLs, such as an exception's message.

    Returns:
        ``text`` with each URL shortened; text without a URL is returned as it is.

    Examples:
        >>> without_url_secrets("could not reach https://user:pw@hc.example:8443/ping/abc?k=1 in time")
        'could not reach https://hc.example:8443/... in time'
        >>> without_url_secrets("see https://ntfy.sh")
        'see https://ntfy.sh'
    """
    return _URL.sub(_shortened, text)


def cut_at_url(text: str) -> str:
    """``text`` up to its first URL, and that URL's scheme, host and port; nothing after it.

    For a value that is a URL or a name somebody gave: unlike :func:`without_url_secrets` it does
    not guess where the URL ends, so a blank or a quote in one lets nothing behind it through.

    Args:
        text: The value.

    Returns:
        The value without what follows its URL's host; one without a URL as it is.

    Examples:
        >>> cut_at_url('station:http://user:pw@radio.example:8000/a "b?key=1')
        'station:http://radio.example:8000/...'
        >>> cut_at_url("Radio One"), cut_at_url("http://radio.example")
        ('Radio One', 'http://radio.example')
    """
    scheme = _SCHEME.search(text)
    if scheme is None:
        return text
    address = re.split(r"[/?#\\]", text[scheme.end() :], maxsplit=1)[0]
    credentials, _, rest = address.rpartition("@")
    host = _HOST.match(rest)
    if host is None:
        return f"{text[: scheme.start('url')]}<url>"
    whole = scheme.end() + len(credentials) + bool(credentials) + host.end() == len(text)
    return f"{text[: scheme.end()]}{host.group(0)}{'' if whole else _REDACTED_REST}"


def exception_text(exc: BaseException) -> str:
    """``str(exc)``, or the stand-in text ``traceback`` itself falls back to when that raises.

    A reported exception's class is never this module's own: a speaker's reading, a notifier, a
    state store or any other collaborator can raise one whose ``__str__`` itself raises (a bad
    ``__format__``, a property that reads a resource that is gone). Every caller here that puts
    an exception's text on a line uses this instead of ``str(exc)`` directly, so that failure
    never escapes to end whatever was reporting the first one.

    Args:
        exc: The exception to describe.

    Returns:
        ``str(exc)``, or ``"<exception str() failed>"`` when that call itself raises.

    Examples:
        >>> exception_text(ValueError("bad value"))
        'bad value'
        >>> class BrokenStr(Exception):
        ...     def __str__(self) -> str:
        ...         raise RuntimeError("nope")
        >>> exception_text(BrokenStr())
        '<exception str() failed>'
    """
    try:
        return str(exc)
    except Exception:
        return _STR_FAILED


def describe_exception(exc: BaseException) -> str:
    """``"<type>: <text>"`` for ``exc``, safe even when ``str(exc)`` itself raises.

    Args:
        exc: The exception to describe.

    Returns:
        ``f"{type(exc).__name__}: {exception_text(exc)}"``.

    Examples:
        >>> describe_exception(ValueError("bad value"))
        'ValueError: bad value'
    """
    return f"{type(exc).__name__}: {exception_text(exc)}"


def scrubbed_traceback(exc: BaseException) -> str:
    """``exc``'s whole traceback as text (chained exceptions included), every URL cut to its host.

    For whoever debugs a failure, logged as a field of its own: logging's ``exc_info`` would carry
    the raw exception text, which can quote a secret (a URL's path or query, credentials before
    its host), into every handler and structured backend. A secret quoted outside a URL stays in
    this text; the logging setup's secret filter masks a configured one when the field is logged.

    Accepted exception to the domain layer's no-I/O rule: ``traceback.format_exception`` reads
    each frame's source line through the standard library's ``linecache``, which opens the
    source file on disk, to put it in the rendered log text; that read never raises and never
    changes any caller's exit code, so it is accepted here rather than hand-rolled away.

    Args:
        exc: The exception, with its traceback.

    Returns:
        The text ``traceback.format_exception`` gives, through :func:`without_url_secrets`.

    Examples:
        >>> try:
        ...     raise RuntimeError("could not reach https://hc.example/ping/abc")
        ... except RuntimeError as exc:
        ...     text = scrubbed_traceback(exc)
        >>> text.splitlines()[-1]
        'RuntimeError: could not reach https://hc.example/...'
    """
    return without_url_secrets("".join(traceback.format_exception(exc)))


def _shortened(match: re.Match[str]) -> str:
    return f"{match['lead']}{_shortened_url(match['url'])}"


def _shortened_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.netloc.rpartition("@")[2]
    except ValueError:
        # Not even a URL urlsplit can take apart: none of it is kept.
        return "<url>"
    rest = url.split("://", 1)[1][len(parts.netloc) :]
    return f"{parts.scheme}://{host}{_REDACTED_REST if rest else ''}"
