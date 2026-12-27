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
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.readings import StreamVerdict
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
            "floor",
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


#: The kinds a repair can be set for.
_REPAIRED = (FindingKind.CLOCK_RESET, FindingKind.ACCOUNT_SHORT, FindingKind.SHORT, FindingKind.WEDGED)
#: Entries put together from values of one word each, or another program's words, with the reason.
NOT_IN_THE_SOURCE = {
    "timed out": "the text of Python's own TimeoutError",
    **dict.fromkeys(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], "the first letters of a day's name"),
    **{
        f"{verdict.value} (HTTP {{status}})": "a verdict and its status"
        for verdict in StreamVerdict
        if not verdict.playable
    },
    **{f"{kind} {how}": "a repair and how it runs" for kind in _REPAIRED for how in ("live", "dry run")},
    "{count:n} messages held back": "the noun and what follows it",
    "{minutes:n} min without samples": "the unit and what follows it",
}


def _plain_words(text: str) -> str:
    return f" {' '.join(re.sub(r'[^\w-]', ' ', text).lower().split())} "


def _source_texts() -> str:
    # Of the whole package, with the values cut out of each: the renderers have words of their own.
    found: list[str] = []
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant | ast.JoinedStr) and id(node) not in docs:
                found += map(_plain_words, (_template(node) or "").split("{}"))
    return "\n".join(found)


def _is_written(entry: str, source: str) -> bool:
    # A sentence is put together from pieces, so its words are looked for in the longest runs one text of
    # the source has. Runs of a single word prove nothing: any word is in the source somewhere.
    for part in _PLACEHOLDER.split(entry):
        words, runs = _plain_words(part).split(), 0
        total = len(words)
        while words:
            run = next((n for n in range(len(words), 0, -1) if f" {' '.join(words[:n])} " in source), None)
            if run is None:
                return False
            words, runs = words[run:], runs + 1
        if runs > 1 and total < 2 * runs:
            return False
    return True


def test_every_entry_is_a_text_the_watchdog_writes() -> None:
    """An entry no code writes any more is found, so nobody translates it into five languages.

    What it cannot see: an entry whose words all still stand in the source, in a log line or an error's
    text for one, or in another order of its values; and an entry of one word.
    """
    source = _source_texts()
    entries = words_of(Language.DE)
    unwritten = {text for text in entries.texts if not _is_written(text, source)}
    assert unwritten - set(NOT_IN_THE_SOURCE) == set()
    assert set(NOT_IN_THE_SOURCE) <= entries.texts.keys()
    assert [noun for noun in entries.nouns if not _is_written(noun, source)] == []


@pytest.mark.parametrize(
    "gone", ["the button plays another station now", "gone away for {days:n} days", "no answer from the router"]
)
def test_an_entry_no_code_writes_is_found(gone: str) -> None:
    assert not _is_written(gone, _source_texts())
