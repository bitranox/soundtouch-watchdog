"""The ``[email]`` field table in CONFIG.md matches the EmailConfig model.

Operators read CONFIG.md to learn what ``[email]`` accepts, and code that builds an
``EmailConfig`` reads the same table; a type there that no longer matches the model
(``smtp_password`` documented as ``str | None`` after it became a ``SecretStr``) sends it to
write code that fails strict type checking.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from soundtouch_watchdog.adapters.email.config import EmailConfig

_CONFIG_DOC = Path(__file__).parent.parent / "CONFIG.md"
_SECTION = "## Email: the `[email]` section"
_ROW = re.compile(r"\|\s*`(\w+)`\s*\|\s*`([^`]+)`\s*\|")


def _documented_types() -> dict[str, str]:
    """Each ``| `field` | `type` |`` row of CONFIG.md, the type with ``\\|`` unescaped."""
    text = _CONFIG_DOC.read_text(encoding="utf-8")
    assert text.count(_SECTION) == 1, f"CONFIG.md must hold exactly one {_SECTION!r} section"
    # Only the [email] section: CONFIG.md has other tables whose rows share this shape.
    section = text.split(_SECTION, 1)[1].split("\n## ", 1)[0]
    rows: dict[str, str] = {}
    for line in section.splitlines():
        match = _ROW.match(line)
        if match:
            rows[match.group(1)] = match.group(2).replace("\\|", "|")
    return rows


def _spelled(annotation: object) -> str:
    """The annotation as the table spells it: bare class names, no module paths."""
    # get_args first: on Python 3.10 a parametrised builtin such as list[str] passes
    # isinstance(..., type), so its __name__ would spell it as plain "list".
    text = annotation.__name__ if isinstance(annotation, type) and not get_args(annotation) else str(annotation)
    return re.sub(r"\b(?:[a-z_]\w*\.)+(\w+)", r"\1", text)


@pytest.mark.os_agnostic
def test_every_email_config_field_is_documented_with_its_type() -> None:
    documented = _documented_types()

    mismatched = {
        name: (documented.get(name), _spelled(field.annotation))
        for name, field in EmailConfig.model_fields.items()
        if documented.get(name) != _spelled(field.annotation)
    }

    assert mismatched == {}, "field: (documented, actual)"
