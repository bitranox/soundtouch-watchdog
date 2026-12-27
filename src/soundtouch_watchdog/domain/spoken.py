"""One language for the messages: an English text in, the same text in that language out.

Everything the watchdog composes, stores, logs and answers is English; a message is put into the
owner's language only when it is handed to a notifier. By then many of its sentences are finished:
a fault's detail comes out of the state file, a repair's outcome out of its record. So a sentence is
recognised by the English template it was written from, and its values are put into that template's
translation. What no template fits stays English: a sentence nobody translated must never keep an
alert from its owner.

What counts as known is a judgement by the watchdog's own words only. A name can hold anything, so a
sentence nobody translated whose end fits a template that opens with a name ("... button 3") is read
as that template with a long name: it is said in part and not counted as a gap.

A template is a text with named placeholders, ``{name} does not answer: {why:s}``. The kind after the
colon says what may stand there: nothing for any text, taken as it is; ``s`` for a sentence, said in
the language itself; ``l`` for sentences listed with commas, a comma in brackets being no end of one;
``f`` for another program's words, said where they are known and no gap where not; ``n`` for a whole
number; ``d`` for a number whose decimal sign follows the language; ``t`` for a day or a point in
time, said as it is. The translation names the same placeholders, without kinds.

A speaker's name can hold anything, a template's own words included, and a text can be long. So a
text is matched by the template's fixed parts from left to right, never by one expression over the
whole of it, and a value put in is never searched again: the time grows with the text's length, and a
name is only ever a name. A number, a day and a time show by themselves where they end; one that ends
its template is looked for from the text's end, so "2 min not on Wi-Fi on 2026-12-04" reads as meant.
"""

from __future__ import annotations

import re
from copy import copy
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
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


_DECIMAL_SIGNS: Final = (".", ",")
#: What joins the sentences of a text that says several things.
_JOINED: Final = "; "
#: What stands between the parts of a list.
_LISTED: Final = ", "
#: How deep a sentence inside a sentence is followed. The texts nest two deep; without a limit a
#: name that repeats a template's words would be peeled one repetition at a time.
_DEEPEST: Final = 4
_NUMBER: Final = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
#: A day, or a time of a day with its zone, as every message writes them. One zone has a small letter: ChST.
_TIME: Final = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?: (?:[A-Z][A-Za-z]?[A-Z]{1,3}|[+-][0-9]{2,4}))?)?"
)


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


#: The kinds whose value shows by itself where it ends.
_BOUNDED: Final = MappingProxyType({"n": re.compile("[0-9]+"), "d": _NUMBER, "t": _TIME})
#: The fewest characters a point in time takes.
_A_DAY: Final = len("2026-12-04")


def _is_whole_number(text: str) -> bool:
    return text.isascii() and text.isdigit()


def _is_time(text: str) -> bool:
    return _TIME.fullmatch(text) is not None


def _parted(text: str, separator: str) -> list[str]:
    # What stands in brackets belongs to the part before it. A bracket nobody closes (in a name, or in a
    # subject cut at its limit) holds nothing together: from there on every separator parts.
    parts, held, inside = list[str](), list[str](), 0
    for part in text.split(separator):
        held.append(part)
        inside += part.count("(") - part.count(")")
        if inside <= 0:
            parts.append(separator.join(held))
            held, inside = [], 0
    return parts + held


#: The kinds whose value is said as a text of its own.
_SENTENCES: Final = frozenset({"s", "l", "f"})
#: What a placeholder can hold: any text, a sentence, sentences listed, another program's words, or a
#: value that shows its own end.
_KINDS: Final = frozenset({"", *_SENTENCES, *_BOUNDED})


def _end_of_value(text: str, kind: str, following: str, at: int, end: int) -> int:
    # Where the value that starts at ``at`` ends, or -1 where no such value stands there.
    bounded = _BOUNDED.get(kind)
    if bounded is None:
        stop = text.find(following, at, end) if following else end
        return stop if stop > at else -1
    found = bounded.match(text, at, end)
    return found.end() if found is not None and text.startswith(following, found.end(), end) else -1


@dataclass(frozen=True, slots=True)
class _Template:
    """A text cut at its placeholders: ``fixed`` has one part more than there are placeholders."""

    fixed: tuple[str, ...]
    names: tuple[str, ...]
    kinds: tuple[str, ...]

    @property
    def own_words(self) -> int:
        return sum(map(len, self.fixed))

    @property
    def weight(self) -> int:
        """How much a text must hold to fit: the template's words, and a day where it names one."""
        return self.own_words + _A_DAY * self.kinds.count("t")

    @property
    def is_frame(self) -> bool:
        """Does it open with words of its own and hold a sentence, as ``Repair: {note:s}`` does?

        One without any name counts too, or a shorter frame would take its text. One that holds names
        alone is no frame: a speaker called "site office" is not the site "office".
        """
        return bool(self.fixed[0]) and ("" not in self.kinds or not _SENTENCES.isdisjoint(self.kinds))

    @property
    def shape(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """What names the template: its words and placeholders, whatever their kinds."""
        return self.fixed, self.names

    def values(self, text: str) -> dict[str, str] | None:
        """The placeholders' values where ``text`` was written from this template, else ``None``."""
        first, last = self.fixed[0], self.fixed[-1]
        end = len(text) - len(last)
        if end < len(first) or not text.startswith(first) or not text.endswith(last):
            return None
        at, found, names, kinds = len(first), dict[str, str](), self.names, self.kinds
        if len(names) > 1 and kinds[-1] in _BOUNDED:
            # Its value cannot hold the words before it, so their last place is the right one.
            before = text.rfind(self.fixed[-2], at, end)
            start = before + len(self.fixed[-2])
            if before < 0 or _end_of_value(text, kinds[-1], "", start, end) != end:
                return None
            found[names[-1]] = text[start:end]
            end, names, kinds = before, names[:-1], kinds[:-1]
        for number, (name, kind) in enumerate(zip(names, kinds, strict=True), start=1):
            following = "" if number == len(names) else self.fixed[number]
            stop = _end_of_value(text, kind, following, at, end)
            if stop < 0:
                return None
            found[name], at = text[at:stop], stop + len(following)
        return found if at == end else None

    def filled(self, values: Mapping[str, str]) -> str:
        parts = [self.fixed[0]]
        for name, following in zip(self.names, self.fixed[1:], strict=True):
            parts += (values[name], following)
        return "".join(parts)


# The renderers name the same hundred templates thousands of times a page.
@lru_cache(maxsize=512)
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
        "a placeholder has an unknown kind": not set(source.kinds) <= _KINDS or any(target.kinds),
        "it has no words of its own": not source.own_words,
        "two placeholders stand side by side": not all(source.fixed[1:-1]),
    }
    for what, is_wrong in wrong.items():
        if is_wrong:
            raise CatalogueError(f"{english!r}: {what}")
    return source, target


def _check_forms(noun: str, forms: Mapping[str, str], *, needed: tuple[str, ...]) -> None:
    wrong = {
        "no form for": set(needed) - set(forms),
        "no language form is called": set(forms) - set(needed),
        "nothing stands for": {form for form, words in forms.items() if not words.strip()},
    }
    for what, names in wrong.items():
        if names:
            raise CatalogueError(f"{noun!r}: {what} {', '.join(sorted(names))}")


@dataclass(slots=True)
class _OneMessage:
    """What the words of one message remember, for as long as that message is held."""

    told: dict[tuple[str, int], tuple[str, bool] | None] = field(
        default_factory=dict[tuple[str, int], tuple[str, bool] | None]
    )
    unsaid: set[str] = field(default_factory=set[str])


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
    _known: Mapping[tuple[tuple[str, ...], tuple[str, ...]], tuple[_Template, _Template]] = field(
        init=False, repr=False, compare=False
    )
    _open: tuple[tuple[_Template, _Template], ...] = field(init=False, repr=False, compare=False)
    _plain: Mapping[str, str] = field(init=False, repr=False, compare=False)
    _message: _OneMessage | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        pairs = [_checked(english, said) for english, said in self.texts.items()]
        known = dict[tuple[tuple[str, ...], tuple[str, ...]], tuple[_Template, _Template]]()
        for english, pair in zip(self.texts, pairs, strict=True):
            if known.setdefault(pair[0].shape, pair) is not pair:
                # Which of the two is taken would depend on how the text is asked for.
                raise CatalogueError(f"{english!r}: another entry differs from it in its kinds only")
        if self.decimal not in _DECIMAL_SIGNS:
            raise CatalogueError(f"the decimal sign is {self.decimal!r}, not one of {' '.join(_DECIMAL_SIGNS)}")
        for noun, forms in self.nouns.items():
            _check_forms(noun, forms, needed=_COUNTING[self.language].forms)
        # A frame around a sentence first, or a name that opens the sentence would take in the frame's
        # words. Then the template with the most words of its own: it is the one that says the most. Of two
        # with as many, the one that opens with more of them.
        templates = sorted(
            (p for p in pairs if p[0].names),
            key=lambda p: (not p[0].is_frame, -p[0].weight, -len(p[0].fixed[0])),
        )
        object.__setattr__(self, "_known", known)
        object.__setattr__(self, "_open", tuple(templates))
        object.__setattr__(self, "_plain", {s.fixed[0]: t.fixed[0] for s, t in pairs if not s.names})

    def for_one_message(self) -> Words:
        """The same words for one message: they remember what was asked of them.

        A message repeats its texts, so each is recognised once. The memory holds names and errors, so it
        goes with the message; these words themselves, held as long as the program runs, remember nothing.
        """
        own = copy(self)
        object.__setattr__(own, "_message", _OneMessage())
        return own

    @property
    def unsaid(self) -> frozenset[str]:
        """The templates and nouns asked for in this one message that the language does not have."""
        return frozenset() if self._message is None else frozenset(self._message.unsaid)

    def _miss(self, english: str) -> None:
        if self._message is not None and self.language is not Language.EN:
            self._message.unsaid.add(english)

    def say(self, template: str, /, **values: object) -> str:
        """The text of a template the caller names, with its values in it.

        Args:
            template: The English template; its placeholders need no kinds.
            **values: Each placeholder's value as it is to stand there: a name, a figure, or a text in the
                language already. Only a decimal number still gets the language's sign.

        Returns:
            The text; in English where the language has no translation of it.
        """
        asked = _parsed(template)
        pair = self._known.get(asked.shape)
        source = asked if pair is None else pair[0]
        if pair is None:
            self._miss(template)
        shown = {
            name: self._figure(str(values[name])) if kind == "d" else str(values[name])
            for name, kind in zip(source.names, source.kinds, strict=True)
        }
        return (source if pair is None else pair[1]).filled(shown)

    def sentence(self, text: str) -> str:
        """A finished English text in the language.

        Args:
            text: The text, whole or several joined by ``; ``.

        Returns:
            The text in the language; each sentence that is not known stays as it is.
        """
        return self._said(text, 0)[0]

    def own_text(self, text: str) -> str:
        """As :meth:`sentence`, for a text the program itself wrote: one not known counts as :attr:`unsaid`.

        Args:
            text: The text.

        Returns:
            The text in the language; each sentence that is not known stays as it is.
        """
        said, whole = self._said(text, 0)
        if not whole:
            self._miss(text)
        return said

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
        if forms is None:
            self._miss(noun)
            return plural(count, noun)
        return f"{count} {forms[_COUNTING[self.language].form(count)]}"

    def _said(self, text: str, depth: int) -> tuple[str, bool]:
        # The text said, and whether all of it was known.
        if not text or depth > _DEEPEST:
            return text, False
        whole, parts = self._as_one(text, depth), self._sentences(text)
        if len(parts) == 1 or text in self._plain:
            return whole or (text, False)
        said = [self._as_one(part, depth) or (part, False) for part in parts]
        known = [is_known for _, is_known in said]
        # A name at a sentence's end takes in whatever follows it, so the parts win, unless only the whole
        # is known. Where neither is (a subject cut at its limit), the parts lose the least.
        if whole is not None and ((whole[1] and not all(known)) or not any(known)):
            return whole
        return _JOINED.join(words for words, _ in said), all(known)

    def _sentences(self, text: str) -> list[str]:
        # The parts of the text; two that are one fixed sentence with a semicolon of its own stay together.
        parts = list[str]()
        for part in _parted(text, _JOINED):
            if parts and (whole := f"{parts[-1]}{_JOINED}{part}") in self._plain:
                parts[-1] = whole
            else:
                parts.append(part)
        return parts

    def _as_one(self, text: str, depth: int) -> tuple[str, bool] | None:
        if self._message is None:
            return self._recognised(text, depth)
        told, asked = self._message.told, (text, depth)
        if asked not in told:
            told[asked] = self._recognised(text, depth)
        return told[asked]

    def _recognised(self, text: str, depth: int) -> tuple[str, bool] | None:
        plain = self._plain.get(text) or self._counted(text)
        if plain is not None:
            return plain, True
        if _is_time(text):
            return text, True
        for source, target in self._open:
            values = source.values(text)
            if values is not None and not self._opens_with_a_sentence(source, values, depth):
                said = {
                    n: self._valued(values[n], k, depth + 1) for n, k in zip(source.names, source.kinds, strict=True)
                }
                return target.filled({n: words for n, (words, _) in said.items()}), all(ok for _, ok in said.values())
        return None

    def _opens_with_a_sentence(self, source: _Template, values: Mapping[str, str], depth: int) -> bool:
        # "dead (HTTP 404); held by Bath, upstairs" is no name: what stands before the semicolon is known.
        if source.fixed[0] or source.kinds[0] or _JOINED not in (name := values[source.names[0]]):
            return False
        before = _parted(name, _JOINED)[:-1]
        return any((said := self._as_one(part, depth + 1)) is not None and said[1] for part in before)

    def _valued(self, value: str, kind: str, depth: int) -> tuple[str, bool]:
        if kind == "s":
            return self._said(value, depth)
        if kind == "f":
            # Another program's words: what is known of them is said, the rest is no gap in the texts.
            return self._said(value, depth)[0], True
        if kind == "l":
            parts = [self._said(part, depth) for part in _parted(value, _LISTED)]
            return _LISTED.join(words for words, _ in parts), all(known for _, known in parts)
        return (self._figure(value) if kind == "d" else value), True

    def _figure(self, number: str) -> str:
        return number.replace(".", self.decimal)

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
