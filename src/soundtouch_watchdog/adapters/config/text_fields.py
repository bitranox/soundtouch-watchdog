"""Credential and name fields that must stay exactly the text they were written as.

lib_layered_config's dotenv and environment layers convert an unquoted value that looks like a
number into a number, ``true``/``false`` into a bool, a JSON list or object into one, and (for a
key that is not a secret) ``null``/``none`` into ``None``. Only the number is lossless, and only in
those two layers: the library converts a number there only when ``str(number)`` reads back as the
text written, so the digits can be restored exactly. A TOML file and ``--set`` hand over a real
number with no such guarantee (``1e3``, ``0x1F``, ``1_000`` and ``1.50`` do not read back).

So the restore is decided where provenance is known, once, as the configuration is loaded
(:func:`restore_written_text`): an integer whose winning layer is ``.env`` or the environment goes
back to its digits. The fields' own validators then accept only text (:func:`text_only`), so a
float, a number from any other layer, a boolean, a list, a table and an unquoted ``null``/``none``
are refused by the section that holds the field - never rewritten, and never stopping a command
that does not read that section.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from .provenance import with_data

if TYPE_CHECKING:
    from lib_layered_config import Config

__all__ = ["QUOTE_HINT", "TEXT_FIELD_KEYS", "restore_written_text", "text_only"]

#: Layers whose conversion of an unquoted number is lossless (lib_layered_config's layer names).
_REVERSIBLE_LAYERS = frozenset({"dotenv", "env"})

#: Where quoting keeps a value text. A bare environment variable has no quoting of its own, so the
#: hint names the three places that do instead of telling that user to quote it in .env.
QUOTE_HINT = """write it quoted: "..." in .env or a TOML file, --set 'key="..."' on a command line"""

#: Every field that is free text but would be converted if it looked like something else.
TEXT_FIELD_KEYS: tuple[str, ...] = (
    "watchdog.admin.username",
    "watchdog.admin.password",
    "watchdog.ntfy.token",
    "watchdog.ntfy.topic",
    "watchdog.alerts.site",
    "email.smtp_username",
    "email.smtp_password",
)


def restore_written_text(config: Config) -> Config:
    """``config`` with every text field's losslessly converted integer back to its digits.

    Only a plain ``int`` from ``.env`` or the environment is restored. The library turns a scalar
    into an ``int`` only when its digits read back exactly, and a JSON integer inside a list or
    object is written as its ``str`` too (``-0`` aside). A float never is: ``1e3``, ``1.50`` and
    ``1E2`` do not read back, and a JSON member carries the same provenance as a scalar, so a
    float is left for :func:`text_only` to refuse.

    Args:
        config: The loaded configuration, ``--set`` already applied, so each key's provenance
            names the layer whose value won.

    Returns:
        The configuration: the same object when nothing changed, a rebuilt one with every key's
        provenance kept otherwise.

    Examples:
        >>> from lib_layered_config import Config
        >>> meta = {"watchdog.admin.password": {"layer": "dotenv", "path": "/x/.env", "key": "watchdog.admin.password"}}
        >>> restore_written_text(Config({"watchdog": {"admin": {"password": 4711}}}, meta))["watchdog"]["admin"]
        {'password': '4711'}
        >>> toml = {"watchdog.admin.password": {"layer": "app", "path": "/x.toml", "key": "watchdog.admin.password"}}
        >>> restore_written_text(Config({"watchdog": {"admin": {"password": 1000}}}, toml))["watchdog"]["admin"]
        {'password': 1000}
    """
    data = config.as_dict()
    changed = False
    for dotted in TEXT_FIELD_KEYS:
        table, leaf = _table_of(data, dotted)
        if table is None or type(table.get(leaf)) is not int or not _from_reversible_layer(config, dotted):
            continue
        table[leaf] = str(table[leaf])
        changed = True
    return with_data(config, data) if changed else config


def text_only(value: object) -> object:
    """``value`` unchanged when it is text or unset; a refusal for anything a converter produced.

    For a field validator in ``mode="before"``: a number, boolean, list or table reaching a text
    field is something written unquoted (or a number from a layer whose text cannot be restored),
    and turning it into text would silently change the credential or name.

    Args:
        value: The field's input before validation.

    Returns:
        ``value`` unchanged: a ``str``, a ``SecretStr``, or anything else the field's type will
        judge. A field left unset keeps its default, which is never validated.

    Raises:
        ValueError: ``value`` is ``None`` (an unquoted ``null``/``none``), a bool, an
            ``int``/``float``, a list or a dict.

    Examples:
        >>> text_only("4711")
        '4711'
        >>> text_only(4711)  # doctest: +ELLIPSIS
        Traceback (most recent call last):
        ...
        ValueError: an unquoted number is read as a number, not as the text written; write it quoted...
    """
    if value is None:
        raise ValueError(f"an unquoted null/none is read as empty, not as text; {QUOTE_HINT}")
    if isinstance(value, bool):
        raise ValueError(f"an unquoted true/false is read as a boolean, not as text; {QUOTE_HINT}")
    if isinstance(value, (int, float)):
        raise ValueError(f"an unquoted number is read as a number, not as the text written; {QUOTE_HINT}")
    if isinstance(value, (list, dict)):
        raise ValueError(f"an unquoted list or table is read as one, not as text; {QUOTE_HINT}")
    return value


def _from_reversible_layer(config: Config, dotted: str) -> bool:
    origin = config.origin(dotted)
    return origin is not None and origin["layer"] in _REVERSIBLE_LAYERS


def _table_of(data: dict[str, Any], dotted: str) -> tuple[dict[str, Any] | None, str]:
    """The (mutable) table holding ``dotted``'s leaf in ``data``, and the leaf's name."""
    *path, leaf = dotted.split(".")
    table: dict[str, Any] = data
    for part in path:
        child = table.get(part)
        if not isinstance(child, dict):
            return None, leaf
        table = cast("dict[str, Any]", child)
    return table, leaf
