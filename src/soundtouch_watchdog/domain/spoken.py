"""One language for the messages: an English text in, the same text in that language out.

Everything the watchdog composes, stores, logs and answers is English; a message is put into the
owner's language only when it is handed to a notifier. By then many of its sentences are finished:
a fault's detail comes out of the state file, a repair's outcome out of its record. So a sentence is
recognised by the English template it was written from, and its values are put into that template's
translation. What no template fits stays English: a sentence nobody translated must never keep an
alert from its owner.

A template is a text with named placeholders, ``{name} does not answer: {why:s}``. The kind after the
colon says what may stand there: nothing for any text, taken as it is; ``s`` for a sentence, said in
the language itself; ``n`` for a whole number; ``d`` for a number whose decimal sign follows the
language. The translation names the same placeholders, without kinds.

A speaker's name can hold anything, a template's own words included, and a text can be long. So a
text is matched by the template's fixed parts from left to right, never by a regular expression, and
a value put in is never searched again: the time grows with the text's length, and a name is only
ever a name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from string import Formatter
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .text import plural

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

__all__ = ["ENGLISH", "CatalogueError", "Language", "Words"]


class Language(StrEnum):
    """The languages a message can be written in."""

    EN = "en"
    DE = "de"
    ES = "es"
    FR = "fr"
    IT = "it"
    RU = "ru"


class CatalogueError(ValueError):
    """A language's texts are damaged; the message names the entry and what is wrong with it."""


#: What joins the sentences of a text that says several things.
_JOINED: Final = "; "
#: How deep a sentence inside a sentence is followed. The texts nest two deep; without a limit a
#: name that repeats a template's words would be peeled one repetition at a time.
_DEEPEST: Final = 4
_NUMBER: Final = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def _one_or_other(count: int) -> str:
    return "one" if count == 1 else "other"


def _french(count: int) -> str:
    return "one" if count in (0, 1) else "other"


def _russian(count: int) -> str:
    # Eleven to fourteen are counted as many, whatever their last digit.
    if count % 100 in range(11, 15):
        return "many"
    return {1: "one", 2: "few", 3: "few", 4: "few"}.get(count % 10, "many")


@dataclass(frozen=True, slots=True)
class _Counting:
    form: Callable[[int], str]
    forms: tuple[str, ...] = ("one", "other")


_COUNTING: Final[Mapping[Language, _Counting]] = MappingProxyType(
    {
        Language.EN: _Counting(_one_or_other),
        Language.DE: _Counting(_one_or_other),
        Language.ES: _Counting(_one_or_other),
        Language.FR: _Counting(_french),
        Language.IT: _Counting(_one_or_other),
        Language.RU: _Counting(_russian, ("one", "few", "many")),
    }
)


def _is_whole_number(text: str) -> bool:
    return text.isascii() and text.isdigit()


#: What a value of each kind must look like for a text to fit its template.
_FITS: Final[Mapping[str, Callable[[str], bool]]] = MappingProxyType(
    {"": bool, "s": bool, "n": _is_whole_number, "d": lambda text: _NUMBER.fullmatch(text) is not None}
)


@dataclass(frozen=True, slots=True)
class _Template:
    """A text cut at its placeholders: ``fixed`` has one part more than there are placeholders."""

    fixed: tuple[str, ...]
    names: tuple[str, ...]
    kinds: tuple[str, ...]

    @property
    def weight(self) -> int:
        return sum(map(len, self.fixed))

    def values(self, text: str) -> dict[str, str] | None:
        """The placeholders' values where ``text`` was written from this template, else ``None``."""
        first, last = self.fixed[0], self.fixed[-1]
        end = len(text) - len(last)
        if end < len(first) or not text.startswith(first) or not text.endswith(last):
            return None
        at, found = len(first), dict[str, str]()
        for name, kind, following in zip(self.names, self.kinds, self.fixed[1:], strict=True):
            is_last = len(found) == len(self.names) - 1
            stop = end if is_last else text.find(following, at, end)
            value = text[at:stop] if stop >= 0 else ""
            if not _FITS[kind](value):
                return None
            found[name], at = value, stop + len(following)
        return found

    def filled(self, values: Mapping[str, str]) -> str:
        parts = [self.fixed[0]]
        for name, following in zip(self.names, self.fixed[1:], strict=True):
            parts += (values[name], following)
        return "".join(parts)


def _parsed(text: str) -> _Template:
    fixed, names, kinds = [""], list[str](), list[str]()
    try:
        for literal, name, kind, _ in Formatter().parse(text):
            fixed[-1] += literal
            if name is not None:
                names.append(name)
                kinds.append(kind or "")
                fixed.append("")
    except ValueError as exc:
        raise CatalogueError(f"unmatched braces in {text!r}") from exc
    return _Template(fixed=tuple(fixed), names=tuple(names), kinds=tuple(kinds))


def _checked(english: str, said: str) -> tuple[_Template, _Template]:
    source, target = _parsed(english), _parsed(said)
    wrong = {
        "the translation is empty": not said,
        "a placeholder stands in it twice": len(set(source.names)) != len(source.names),
        "the translation has other placeholders": set(source.names) != set(target.names),
        "a placeholder has an unknown kind": not set(source.kinds) <= set(_FITS) or any(target.kinds),
        "it has no words of its own": not source.weight,
        "two placeholders stand side by side": not all(source.fixed[1:-1]),
    }
    for what, is_wrong in wrong.items():
        if is_wrong:
            raise CatalogueError(f"{english!r}: {what}")
    return source, target


@dataclass(frozen=True, slots=True)
class Words:
    """What a message is said with: one language's texts, nouns and decimal sign.

    Attributes:
        language: The language.
        texts: Each English template and its translation.
        nouns: Each English noun in the singular and its forms, by the name of the form.
        decimal: The decimal sign.

    Raises:
        CatalogueError: An entry is damaged.

    Examples:
        >>> german = Words(language=Language.DE, texts={"{name} is off": "{name} ist aus"}, nouns={}, decimal=",")
        >>> german.sentence("Kitchen is off"), german.sentence("Kitchen burns")
        ('Kitchen ist aus', 'Kitchen burns')
    """

    language: Language
    texts: Mapping[str, str]
    nouns: Mapping[str, Mapping[str, str]]
    decimal: str
    _known: Mapping[str, tuple[_Template, _Template]] = field(init=False, repr=False, compare=False)
    _open: tuple[tuple[_Template, _Template], ...] = field(init=False, repr=False, compare=False)
    _plain: Mapping[str, str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        known = {english: _checked(english, said) for english, said in self.texts.items()}
        for noun, forms in self.nouns.items():
            missing = set(_COUNTING[self.language].forms) - set(forms)
            if missing:
                raise CatalogueError(f"{noun!r}: no form for {', '.join(sorted(missing))}")
        pairs = known.values()
        # The template with the most words of its own first: it is the one that says the most.
        templates = sorted((p for p in pairs if p[0].names), key=lambda pair: -pair[0].weight)
        object.__setattr__(self, "_known", known)
        object.__setattr__(self, "_open", tuple(templates))
        object.__setattr__(self, "_plain", {s.fixed[0]: t.fixed[0] for s, t in pairs if not s.names})

    def say(self, template: str, /, **values: object) -> str:
        """The text of a template the caller names, with its values in it.

        Args:
            template: The English template, as the language's texts hold it.
            **values: Each placeholder's value.

        Returns:
            The text; in English where the language has no translation of it.
        """
        pair = self._known.get(template)
        source = _parsed(template) if pair is None else pair[0]
        plain = {name: str(value) for name, value in values.items()}
        said = {n: self._valued(plain[n], kind, 0)[0] for n, kind in zip(source.names, source.kinds, strict=True)}
        return (source if pair is None else pair[1]).filled(said)

    def sentence(self, text: str) -> str:
        """A finished English text in the language.

        Args:
            text: The text, whole or several joined by ``; ``.

        Returns:
            The text in the language; each sentence that is not known stays as it is.
        """
        return self._said(text, 0)[0]

    def recognised(self, text: str) -> str | None:
        """As :meth:`sentence`, but ``None`` unless every sentence in the text is known.

        Args:
            text: The text.

        Returns:
            The whole text in the language, or ``None``.
        """
        said, whole = self._said(text, 0)
        return said if whole else None

    def count(self, count: int, noun: str) -> str:
        """``count`` and ``noun`` in the form that count takes.

        Args:
            count: How many there are.
            noun: The English noun in the singular.

        Returns:
            The count and the noun; in English where the language does not have the noun.
        """
        forms = self.nouns.get(noun)
        return plural(count, noun) if forms is None else f"{count} {forms[_COUNTING[self.language].form(count)]}"

    def _said(self, text: str, depth: int) -> tuple[str, bool]:
        # The text said, and whether all of it was known.
        if not text or depth > _DEEPEST:
            return text, False
        whole = self._as_one(text, depth)
        if _JOINED not in text or (whole is not None and text in self._plain):
            return (text, False) if whole is None else whole
        parts = [self._as_one(part, depth) for part in text.split(_JOINED)]
        # A name at a sentence's end takes in whatever follows it, so the parts win when all are known.
        if whole is not None and None in parts:
            return whole
        said = [(raw, False) if part is None else part for raw, part in zip(text.split(_JOINED), parts, strict=True)]
        return _JOINED.join(words for words, _ in said), all(known for _, known in said)

    def _as_one(self, text: str, depth: int) -> tuple[str, bool] | None:
        plain = self._plain.get(text) or self._counted(text)
        if plain is not None:
            return plain, True
        for source, target in self._open:
            values = source.values(text)
            if values is not None:
                said = {
                    n: self._valued(values[n], k, depth + 1) for n, k in zip(source.names, source.kinds, strict=True)
                }
                return target.filled({n: words for n, (words, _) in said.items()}), all(ok for _, ok in said.values())
        return None

    def _valued(self, value: str, kind: str, depth: int) -> tuple[str, bool]:
        if kind == "s":
            return self._said(value, depth)
        return (value.replace(".", self.decimal) if kind == "d" else value), True

    def _counted(self, text: str) -> str | None:
        number, _, noun = text.partition(" ")
        if not _is_whole_number(number) or len(number) > _LONGEST_COUNT:
            return None
        count = int(number)
        singular = noun if count == 1 else noun.removesuffix("s")
        known = singular in self.nouns and plural(count, singular) == text
        return self.count(count, singular) if known else None


#: More digits than any count here has; Python refuses to read a number of thousands of digits.
_LONGEST_COUNT: Final = 18

#: The messages as they were composed.
ENGLISH: Final = Words(language=Language.EN, texts={}, nouns={}, decimal=".")
