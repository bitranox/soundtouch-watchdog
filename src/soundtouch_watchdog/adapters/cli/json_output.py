"""JSON for the terminal: pure ASCII, with every other character escaped and none deleted.

Why
---
A ``--json`` envelope carries names and messages a speaker or the service reported, verbatim, so a
consumer can match them against what the service holds. A JSON encoder escapes only the C0 control
characters; DEL, the C1 controls, Unicode format characters (a soft hyphen, a zero-width joiner, a
bidi override) and the line and paragraph separators go out raw. Raw, a terminal may act on them,
and :func:`~.safe_console.echo` deletes them, which silently changes the data. And a console whose
encoding cannot hold a character (``PYTHONIOENCODING=ascii``) has ``echo`` degrade it, which changes
the data too. Escaped as ``\\uXXXX`` - every non-ASCII character as well, as Python's own
``json.dumps`` does by default - the output is ASCII, holds nothing for ``echo`` to remove or
degrade, and parses back to the same document on any console.

Contents
--------
* :func:`terminal_json` - the one way a CLI command turns a document into JSON for the terminal
"""

from __future__ import annotations

import pydantic_core

from ...domain.text import is_control_character

__all__ = ["terminal_json"]

#: The last code point written as itself; DEL (0x7F) is a control character and escaped anyway.
_LAST_ASCII = 0x7E
#: The first code point a JSON ``\\u`` escape cannot spell in one unit: above it, a surrogate pair.
_FIRST_ASTRAL = 0x10000


def terminal_json(document: object) -> str:
    """``document`` as indented ASCII JSON: every non-ASCII, control or format character escaped.

    pydantic-core writes a line break only between members (one inside a string it escapes), so every
    raw control character left in its output sits inside a string, where an escape means the same.

    Args:
        document: Anything pydantic-core serialises; NaN and Infinity are written as null.

    Returns:
        Two-space indented JSON of printable ASCII and the line breaks between members only.

    Examples:
        >>> terminal_json({"name": "Fam\\u00adily"})
        '{\\n  "name": "Fam\\\\u00adily"\\n}'
        >>> import json
        >>> json.loads(terminal_json({"name": "Fam\\u00adily"}))["name"] == "Fam\\u00adily"
        True
    """
    text = pydantic_core.to_json(document, indent=2, inf_nan_mode="null").decode()
    return "".join(_escaped(character) if _escapes(character) else character for character in text)


def _escapes(character: str) -> bool:
    return character != "\n" and (ord(character) > _LAST_ASCII or is_control_character(character))


def _escaped(character: str) -> str:
    code = ord(character)
    if code < _FIRST_ASTRAL:
        return f"\\u{code:04x}"
    # Outside the BMP (an emoji, a tag character such as U+E0001) a JSON escape is a surrogate pair.
    high, low = divmod(code - _FIRST_ASTRAL, 0x400)
    return f"\\u{0xD800 + high:04x}\\u{0xDC00 + low:04x}"
