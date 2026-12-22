"""Mask every configured secret in a log record before lib_log_rich reads the record.

lib_log_rich's own scrubber masks the extra fields its patterns name, each field whole, and only
after the payload limits have cut the field: it never reads the message, and a secret lying across
the cut keeps its start. This filter replaces the secret's text itself, wherever it stands in the
message or an extra field, and leaves the text around it. The operator's ``scrub_patterns`` and
``LOG_SCRUB_PATTERNS`` keep working beside it.

Contents:
    * :data:`SECRET_SETTINGS` - the settings that hold a secret.
    * :func:`secret_forms` - the texts a configuration's secrets are shown as.
    * :class:`SecretMasker` - replaces them in one text.
    * :func:`masked_line` - replaces them in a line a command prints itself.
    * :class:`SecretFilter` - the handler filter that replaces them in a record.

The filter runs between two others on the same handler. :class:`~.control_filter.ControlCharacterFilter`
goes first, so that no invisible character hides a secret; the line breaks and tabs it leaves are
looked past here, and :class:`~.control_filter.LineBreakFilter` makes spaces of them afterwards.

Limits:
    * A form shorter than :data:`MIN_FORM_LENGTH` characters is not replaced: it would blank
      unrelated text all over the log. Neither is a blank value.
    * A secret written in base64 or cut short is not found.
    * Only a configured secret is known here. A password given as ``send-email --smtp-password`` is
      not in the configuration, and neither is a secret of a profile loaded after logging started
      (``config --profile``).
    * A secret that is an ordinary word is masked in this program's own sentences too, and the gap
      gives the word away. Only a secret that is no word prevents that.
    * What a record filter does not reach is what :mod:`.record_text` lists.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, urlsplit

import httpx2

from ...domain.text import strip_control_characters
from .control_filter import BREAK, one_line, without_breaks, without_invisible
from .record_text import UNSEARCHED, RecordTextFilter

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from lib_layered_config import Config

__all__ = [
    "MASK",
    "MIN_FORM_LENGTH",
    "SECRET_SETTINGS",
    "SecretFilter",
    "SecretMasker",
    "masked_line",
    "secret_forms",
]

_HEARTBEAT_URL: Final = "watchdog.heartbeat.secret_url"

#: Every setting whose value is a secret: each ``SecretStr`` field of the settings models.
SECRET_SETTINGS: Final = ("email.smtp_password", "watchdog.admin.password", _HEARTBEAT_URL, "watchdog.ntfy.token")

#: What stands in the log where a secret stood; the same text lib_log_rich's scrubber writes.
MASK: Final = UNSEARCHED

#: The shortest text that is replaced.
MIN_FORM_LENGTH: Final = 4

_PERCENT_ESCAPE: Final = re.compile(r"%[0-9A-F]{2}")
_GO_JSON_ESCAPES: Final = str.maketrans({character: f"\\u{ord(character):04x}" for character in "<>&"})


def secret_forms(config: Config) -> frozenset[str]:
    """Every text a secret of ``config`` can be shown as in a log record.

    A library quotes a secret as it was written, without the blanks around it, escaped inside a
    ``repr`` (of the text or of its bytes) or in JSON, or percent-encoded in either case. A heartbeat
    URL also shows up as its path and query alone, where an HTTP client names the target without the
    host, and as the client sends it, with only the characters encoded that must be. Each is given
    without its control characters and line breaks, as :meth:`SecretMasker.masked` looks for it.

    Args:
        config: The loaded configuration.

    Returns:
        The texts of at least :data:`MIN_FORM_LENGTH` characters.

    Examples:
        >>> from lib_layered_config import Config
        >>> sorted(secret_forms(Config({"watchdog": {"ntfy": {"token": "fake/token"}}}, {})))
        ['fake%2Ftoken', 'fake%2ftoken', 'fake/token']
        >>> secret_forms(Config({"watchdog": {"ntfy": {"token": "abc"}}}, {}))
        frozenset()
    """
    return frozenset(
        cleaned
        for setting in SECRET_SETTINGS
        for form in _forms_of(setting, config.get(setting))
        if len(cleaned := strip_control_characters(form)) >= MIN_FORM_LENGTH
    )


class SecretMasker:
    """Replaces every secret of a configuration in a text.

    Args:
        forms: The texts to replace, in any order, as :func:`secret_forms` gives them.

    Examples:
        >>> SecretMasker({"fake", "fake-token"}).masked("refused fake-token")
        'refused ***'
        >>> SecretMasker({"fake-token"}).masked("refused\\nfake-\\ntoken")
        'refused\\n***'
    """

    def __init__(self, forms: Iterable[str]) -> None:
        # Longest first: replacing one in turn never leaves the rest of a longer one it is part of.
        self._forms = tuple(sorted(forms, key=lambda form: (-len(form), form)))

    def masked(self, text: str) -> str:
        """``text`` with every form replaced, line breaks and tabs inside it too; the same object when it holds none."""
        joined = without_breaks(text)
        for form in self._forms:
            if form in joined:
                text = _across_breaks(form).sub(MASK, text)
                joined = without_breaks(text)
        return text


def masked_line(text: str, config: Config) -> str:
    """``text`` as one line without control characters and without any secret of ``config``.

    For what a command prints itself, past the logging handler and its filters.

    Args:
        text: A problem to print, which may quote what a server answered.
        config: The configuration the command runs with.

    Returns:
        The line; see this module's limits for what is not masked.

    Examples:
        >>> from lib_layered_config import Config
        >>> masked_line("refused fake-\\x00token", Config({"watchdog": {"ntfy": {"token": "fake-token"}}}, {}))
        'refused ***'
    """
    return one_line(SecretMasker(secret_forms(config)).masked(without_invisible(text)))


class SecretFilter(RecordTextFilter):
    """Hands the handler a copy of a record that quotes a secret, with the secret masked.

    Args:
        forms: The texts to replace, in any order, as :func:`secret_forms` gives them.

    Examples:
        >>> import logging
        >>> record = logging.makeLogRecord({"msg": "refused %s", "args": ("fake-token",)})
        >>> SecretFilter({"fake-token"}).filter(record).getMessage()
        'refused ***'
        >>> record.getMessage()
        'refused fake-token'
    """

    def __init__(self, forms: Iterable[str]) -> None:
        super().__init__()
        self._masker = SecretMasker(forms)

    def change_for(self, field: str | None) -> Callable[[str], str]:
        """The same masking for the message and every field."""
        del field
        return self._masker.masked


def _forms_of(setting: str, value: object) -> Iterator[str]:
    """The texts one secret is shown as, however short; none for a blank or a non-text value."""
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str):
        return
    secret = value.strip()
    if not secret:
        return
    yield value
    yield secret
    yield repr(secret)[1:-1]
    # surrogatepass: a byte that is not UTF-8 reaches an environment variable as a lone surrogate,
    # which the strict default refuses, and that would stop logging from starting.
    encoded = secret.encode("utf-8", "surrogatepass")
    yield repr(encoded)[2:-1]
    yield from _in_json(secret)
    percent_encoded = quote(encoded, safe="")
    yield percent_encoded
    yield _PERCENT_ESCAPE.sub(lambda escape: escape[0].lower(), percent_encoded)
    if setting == _HEARTBEAT_URL:
        yield _path_with_query(secret)
        yield from _as_sent(secret)


def _in_json(secret: str) -> Iterator[str]:
    """``secret`` as the inside of a JSON string, as each common encoder writes it."""
    yield json.dumps(secret)[1:-1]
    unicode_kept = json.dumps(secret, ensure_ascii=False)[1:-1]
    yield unicode_kept
    # Go's encoder, which the AfterTouch service and ntfy answer with, escapes these three as well.
    yield unicode_kept.translate(_GO_JSON_ESCAPES)


def _as_sent(url: str) -> Iterator[str]:
    """``url`` and its request target as the HTTP client writes them; none for one it refuses."""
    try:
        parsed = httpx2.URL(url)
    except httpx2.InvalidURL, ValueError:
        return
    yield str(parsed)
    yield parsed.raw_path.decode("ascii")


def _across_breaks(form: str) -> re.Pattern[str]:
    """``form`` with any line breaks and tabs between its characters; it holds none itself."""
    return re.compile(f"{BREAK}*".join(re.escape(character) for character in form))


def _path_with_query(url: str) -> str:
    """The request target of ``url``; ``""`` when it cannot be taken apart."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return f"{parts.path}?{parts.query}" if parts.query else parts.path
