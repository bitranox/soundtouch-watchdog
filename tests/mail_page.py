"""An HTML mail read back as a tree, with the colours each piece of text is really shown in."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_VOID = frozenset({"br", "meta", "col"})
#: An opening tag ends these, up to but not past the table it stands in.
_ENDED_BY = {"td": ("td",), "tr": ("td", "tr")}


@dataclass
class Element:
    """One element: its tag, attributes, and children (elements and strings) in page order."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict[str, str])
    children: list[Element | str] = field(default_factory=list["Element | str"])

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    @property
    def text(self) -> str:
        parts = [child if isinstance(child, str) else child.text for child in self.children]
        return "".join(parts).replace("\xa0", " ")

    def all(self, tag: str) -> Iterator[Element]:
        """Every element of this kind below this one, in page order."""
        for child in self.children:
            if isinstance(child, Element):
                if child.tag == tag:
                    yield child
                yield from child.all(tag)

    def own(self, tag: str) -> list[Element]:
        """The direct children of this kind."""
        return [child for child in self.children if isinstance(child, Element) and child.tag == tag]

    @property
    def fill(self) -> str | None:
        """Its own background, from the attribute or the style."""
        styled = re.search(r"(?:^|;)background:(#[0-9a-f]+)", self.attrs.get("style", ""))
        return styled[1] if styled else self.attrs.get("bgcolor")


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("page")
        self._open = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        while self._open[-1].tag in _ENDED_BY.get(tag, ()):
            self._open.pop()
        element = Element(tag, {name: value or "" for name, value in attrs})
        self._open[-1].children.append(element)
        if tag not in _VOID:
            self._open.append(element)

    def handle_endtag(self, tag: str) -> None:
        while self._open.pop().tag != tag:
            pass

    def handle_data(self, data: str) -> None:
        self._open[-1].children.append(data)


def read_page(page: str) -> Element:
    """The page as a tree; an end tag that closes nothing is an error."""
    reader = _Reader()
    reader.feed(page)
    reader.close()
    return reader.root


def dark_rules(page: str) -> dict[str, dict[str, str]]:
    """What the page's dark variant sets per class: ``background`` and ``color``."""
    dark = page.split("(prefers-color-scheme:dark){", 1)[1].split("</style>", 1)[0]
    rules = re.findall(r"\.([\w-]+)\{([^}]*)\}", dark)
    return {name: dict(re.findall(r"(background|color):(#[0-9a-f]+)", body)) for name, body in rules}


def shown_colours(element: Element, *, dark: Mapping[str, Mapping[str, str]]) -> set[tuple[str, str]]:
    """Every (text, background) pair some visible text below ``element`` is shown in."""
    pairs: set[tuple[str, str]] = set()
    _walk(element, "#000000", "#ffffff", dark, pairs)
    return pairs


def _walk(
    element: Element, text: str, fill: str, dark: Mapping[str, Mapping[str, str]], pairs: set[tuple[str, str]]
) -> None:
    if element.tag in ("head", "style", "title") or "display:none" in element.attrs.get("style", ""):
        return
    styled = re.search(r"(?:^|;)color:(#[0-9a-f]+)", element.attrs.get("style", ""))
    text, fill = styled[1] if styled else text, element.fill or fill
    for name in element.classes:
        text, fill = dark.get(name, {}).get("color", text), dark.get(name, {}).get("background", fill)
    for child in element.children:
        if isinstance(child, Element):
            _walk(child, text, fill, dark, pairs)
        elif child.strip():
            pairs.add((text, fill))


def contrast(one: str, other: str) -> float:
    """The WCAG 2 contrast ratio of two colours."""
    light, dark = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _luminance(colour: str) -> float:
    digits = colour[1:] if len(colour) == 7 else "".join(digit * 2 for digit in colour[1:])
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
