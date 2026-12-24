"""The look-up of access points' names for tests: from a mapping, never from a network."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

__all__ = ["LookUp", "NamedAccessPoints"]


@dataclass(frozen=True, slots=True)
class LookUp:
    """One look-up: the radio addresses it asked for and the speakers' addresses it named."""

    radios: tuple[str, ...]
    near: tuple[str, ...]


@dataclass(slots=True)
class NamedAccessPoints:
    """Names access points from ``names`` and records what each look-up asked for.

    Attributes:
        names: The names it knows, by radio address.
        budget_s: What it says a look-up may take.
        asked: Each look-up, in order.
    """

    names: dict[str, str] = field(default_factory=dict[str, str])
    budget_s: float = 5.0
    asked: list[LookUp] = field(default_factory=list[LookUp])

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """The names known for ``radios``."""
        self.asked.append(LookUp(radios=tuple(radios), near=tuple(near)))
        return {radio: self.names[radio] for radio in radios if radio in self.names}
