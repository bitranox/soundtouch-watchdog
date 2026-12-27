"""Every text the watchdog composes for a mail or a push message has its words in each shipped language.

The composers build English sentences, and the language is put on them where a message leaves. A
sentence nobody added to the language files would still be sent, in English, so this reads the
composers' source: the words of each text in it have to be found in the English side of the file.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters import languages
from soundtouch_watchdog.adapters.languages import words_of
from soundtouch_watchdog.domain.spoken import Language

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_agnostic

SOURCE = Path(languages.__file__).parent.parent.parent

COMPOSERS = (
    *(
        SOURCE / "domain" / f"{name}.py"
        for name in (
            "account_repair",
            "account_report",
            "ahead_note",
            "classify",
            "clock_repair",
            "clock_report",
            "digest",
            "findings",
            "mail_text",
            "notify",
            "registry",
            "repair",
            "repair_message",
            "self_report",
            "short_repair",
            "watch",
            "wedge_notes",
            "wedge_repair",
            "wedge_report",
            "wifi_report",
            "wifi_report_message",
            "wifi_report_text",
        )
    ),
    *(
        SOURCE / "application" / f"{name}.py"
        for name in ("account_repair", "clock_repair", "wedge_repair", "wifi_report")
    ),
)

#: Texts of the composers no reader of a message sees, with the reason.
NOT_FOR_A_READER = {
    "a clock repair judged without any attempt": "a programming error's text",
    "a budget stop judged without any attempt": "a programming error's text",
    "is about": "a programming error's text",
    "the reading about": "a programming error's text",
    "is kept without a press": "a programming error's text",
    "is missing": "a programming error's text",
    "%Y-%m-%d %H:%M:%S UTC": "a date format, the same in every language",
    "%Y-%m-%d %H:%M %Z": "a date format, the same in every language",
    "LOCAL_INTERNET_RADIO": "a name of the service's",
    "2.4 GHz": "a unit",
    "5 GHz": "a unit",
    "6 GHz": "a unit",
    "put into a message": "a log line",
    "Presence": "a name of the source's",
    "0     6     12    18   23": "the hours above a row, the same in every language",
}

_LOGS = {"debug", "info", "warning", "error", "exception", "log", "getLogger"}
_PLACEHOLDER = re.compile(r"\{[^{}]*\}")


def _template(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def _called(node: ast.Call) -> str:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def _texts(node: ast.AST) -> Iterator[str]:
    # A docstring, a raised error's text, a log line and the list of exports are no message's words.
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.Constant | ast.JoinedStr):
            yield _template(child) or ""
            for value in child.values if isinstance(child, ast.JoinedStr) else ():
                if isinstance(value, ast.FormattedValue):
                    yield from _texts(value)
        elif not _is_aside(child):
            yield from _texts(child)


def _is_aside(node: ast.AST) -> bool:
    match node:
        case ast.Raise() | ast.Expr(value=ast.Constant()) | ast.Assign(targets=[ast.Name(id="__all__")]):
            return True
        case ast.Call():
            return _called(node) in _LOGS
        case _:
            return False


def _words_of_texts(source: str) -> Iterator[str]:
    for text in _texts(ast.parse(source)):
        # One word in lower case is a value or a key of the program's; a sentence has a blank in it.
        if " " in text.strip() or text[:1].isupper():
            for part in re.split(r"\{[^{}]*\}|; ", text):
                words = part.strip(" .,;:()\n'\"`")
                # "s", "at" and the like stand in a longer entry.
                if len(words) > 2:
                    yield words


def _not_in(language: Language, source: str) -> list[str]:
    said = words_of(language)
    english = "\n".join([_PLACEHOLDER.sub("{}", text) for text in said.texts] + list(said.nouns)).lower()
    return sorted({words for words in _words_of_texts(source) if words.lower() not in english} - set(NOT_FOR_A_READER))


@pytest.mark.parametrize("path", COMPOSERS, ids=lambda path: f"{path.parent.name}-{path.stem}")
@pytest.mark.parametrize("language", [Language(p.stem) for p in sorted(Path(languages.__file__).parent.glob("*.toml"))])
def test_the_words_of_each_composed_text_are_in_the_language_file(language: Language, path: Path) -> None:
    assert _not_in(language, path.read_text(encoding="utf-8")) == []


def test_a_sentence_nobody_translated_is_found() -> None:
    source = """
__all__ = ["Exported"]
def f(n):
    'Doc words.'
    logger.info("a log line")
    if n:
        raise ValueError("a wrong number")
    return f"{n} purple mice sing; {g('Nobody said so')}"
"""
    assert _not_in(Language.DE, source) == ["Nobody said so", "purple mice sing"]


def test_every_exception_is_still_in_the_source() -> None:
    found = {words for path in COMPOSERS for words in _words_of_texts(path.read_text(encoding="utf-8"))}
    assert set(NOT_FOR_A_READER) <= found
