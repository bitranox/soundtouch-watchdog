"""Display configuration - human output through lib_layered_config, JSON through the CLI's own writer.

Thin wrapper around lib_layered_config's Rich-styled display_config,
adding log flush before output to prevent mixing log messages with
configuration display.

A configuration value can hold a character a terminal acts on - a bidi override that reverses the
rest of the line, an ESC sequence, a C1 control. lib_layered_config quotes every string it shows
and escapes its C0, C1 and DEL controls, but passes a format character such as a bidi override
through. So the human display renders through a writer that spells each remaining one as its TOML
escape (``\\u202e``, in the library's lower-case hex), which is what the character means inside
the quoted strings it appears in, and the JSON display goes through
:func:`~soundtouch_watchdog.adapters.cli.json_output.terminal_json`, as every other ``--json`` here
does: ASCII that parses back to the same document.

lib_layered_config redacts a value by its key's name (``password``, ``token``, ``secret_*``),
except the keys the configuration was loaded with as not secret (:mod:`.not_sensitive`). A
URL under an ordinary key can still carry a credential in its login, its query (ntfy's
``?auth=``) or its fragment, so those parts of every URL value are shown as the same placeholder.
The watchdog refuses such a URL where it would use one; ``config`` shows the configuration as
written, including a value the watchdog refuses.
"""

from __future__ import annotations

from typing import Any, TextIO, cast
from urllib.parse import urlsplit, urlunsplit

import lib_log_rich.runtime
from lib_layered_config import REDACTED_PLACEHOLDER, Config
from lib_layered_config import OutputFormat as LibOutputFormat
from lib_layered_config import display_config as _lib_display
from rich.console import Console

from soundtouch_watchdog.adapters.cli import safe_console
from soundtouch_watchdog.adapters.cli.json_output import terminal_json
from soundtouch_watchdog.domain.enums import OutputFormat
from soundtouch_watchdog.domain.text import is_control_character

from .provenance import with_data

#: The first code point a TOML ``\u`` escape cannot spell: above it, ``\U`` and eight digits.
_FIRST_ASTRAL = 0x10000


def display_config(
    config: Config,
    *,
    output_format: OutputFormat = OutputFormat.HUMAN,
    section: str | None = None,
    profile: str | None = None,
) -> None:
    """Display configuration: human through lib_layered_config's Rich display, JSON as ASCII.

    Flushes any pending log output before displaying to prevent
    mixing log messages with configuration output.

    Args:
        config: Already-loaded layered configuration object to display.
        output_format: Output format: OutputFormat.HUMAN for TOML-like display or
            OutputFormat.JSON for JSON. Defaults to OutputFormat.HUMAN.
        section: Optional section name to display only that section. When None,
            displays all configuration.
        profile: Optional profile name to include in provenance comments.

    Side Effects:
        Flushes pending log messages before display.
        Writes formatted configuration to stdout, every control and format character escaped.

    Raises:
        ValueError: If a section was requested that doesn't exist.
    """
    if lib_log_rich.runtime.is_initialised():
        lib_log_rich.runtime.flush()

    shown = _without_url_credentials(config)
    if output_format is OutputFormat.JSON:
        safe_console.echo(terminal_json(_json_document(shown, section)))
        return
    _lib_display(
        shown,
        output_format=LibOutputFormat.HUMAN,
        section=section,
        profile=profile,
        console=_escaping_console(),
    )


def _json_document(config: Config, section: str | None) -> dict[str, Any]:
    """What ``config --format json`` shows: the redacted configuration, or one section of it.

    Raises:
        ValueError: ``section`` names nothing in ``config``.

    Examples:
        >>> _json_document(Config({"m": {"smtp_password": "x", "host": "h"}}, {}), "m")
        {'m': {'smtp_password': '***REDACTED***', 'host': 'h'}}
    """
    if section is None:
        return config.as_dict(redact=True)
    if config.get(section, default=None) is None:
        raise ValueError(f"Section '{section}' not found")
    # The config's own redaction, so the keys it was told are not secret stay visible here too.
    return {section: config.get_redacted(section)}


def _toml_escape(character: str) -> str:
    """``character`` as a TOML basic string spells it by its code point.

    Examples:
        >>> print(_toml_escape(chr(0x202E)), _toml_escape(chr(0xE0001)))
        \\u202e \\U000e0001
    """
    # Lower-case hex, as lib_layered_config writes the controls it escapes in the same output.
    code = ord(character)
    return f"\\u{code:04x}" if code < _FIRST_ASTRAL else f"\\U{code:08x}"


def _escaping_console() -> Console:
    """A console for lib_layered_config's human display that writes no control character raw.

    Built per call, as the library builds its own, so ``FORCE_COLOR`` and ``NO_COLOR`` at call
    time decide the colours. ESC passes only while the console colours its output, where Rich
    writes its own style sequences; a configuration value's ESC never arrives raw then, because
    the library escapes the controls in every string it shows.
    """
    writer = _EscapingWriter(safe_console.safe_stream())
    # Rich declares IO[str] and calls only write, flush, isatty and encoding, which the writer has.
    console = Console(highlight=False, file=cast("TextIO", writer))
    writer.keeps_escape = console.color_system is not None
    return console


class _EscapingWriter:
    """A text stream that spells each control or format character as its TOML escape.

    Line breaks pass, and ESC while :attr:`keeps_escape` is set: Rich's own colouring.
    """

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.keeps_escape = False

    def write(self, text: str) -> int:
        """Write ``text`` with every control and format character escaped."""
        return self._stream.write("".join(self._shown(character) for character in text))

    def _shown(self, character: str) -> str:
        if character == "\n" or (character == "\x1b" and self.keeps_escape):
            return character
        return _toml_escape(character) if is_control_character(character) else character

    def flush(self) -> None:
        """Flush the wrapped stream."""
        self._stream.flush()

    def isatty(self) -> bool:
        """Report the wrapped stream's tty-ness, so Rich decides its colours as it would."""
        return self._stream.isatty()

    @property
    def encoding(self) -> str | None:
        """The wrapped stream's encoding; Rich inspects it."""
        encoding = getattr(self._stream, "encoding", None)
        return encoding if isinstance(encoding, str) else None


def _without_url_credentials(config: Config) -> Config:
    """``config`` with the login, query and fragment of every URL value hidden, provenance kept.

    Examples:
        >>> config = Config({"n": {"server": "https://h.example/?auth=x"}}, {})
        >>> _without_url_credentials(config)["n"]["server"]
        'https://h.example/?***REDACTED***'
        >>> plain = Config({"n": {"server": "https://h.example", "hosts": ["smtp.example.com:587"]}}, {})
        >>> _without_url_credentials(plain) is plain
        True
    """
    data = config.as_dict()
    shown = cast("dict[str, object]", _hide_in(data))
    if shown == data:
        return config
    return with_data(config, shown)


def _hide_in(value: object) -> object:
    if isinstance(value, dict):
        return {key: _hide_in(item) for key, item in cast("dict[str, object]", value).items()}
    if isinstance(value, list):
        return [_hide_in(item) for item in cast("list[object]", value)]
    if isinstance(value, str):
        return _hidden_url(value)
    return value


def _hidden_url(value: str) -> str:
    """``value`` with a URL's login, query and fragment hidden; any other text as it is.

    Examples:
        >>> _hidden_url("https://user:pw@h.example/p?auth=x#f")
        'https://***REDACTED***@h.example/p?***REDACTED***#***REDACTED***'
        >>> _hidden_url("smtp.example.com:587"), _hidden_url("https://h.example/p")
        ('smtp.example.com:587', 'https://h.example/p')
    """
    try:
        split = urlsplit(value)
    except ValueError:
        return value
    if not (split.scheme and split.netloc) or not ("@" in split.netloc or split.query or split.fragment):
        return value
    netloc = split.netloc
    if "@" in netloc:
        netloc = f"{REDACTED_PLACEHOLDER}@{netloc.rpartition('@')[2]}"
    query = REDACTED_PLACEHOLDER if split.query else ""
    fragment = REDACTED_PLACEHOLDER if split.fragment else ""
    return urlunsplit((split.scheme, netloc, split.path, query, fragment))


__all__ = ["display_config"]
