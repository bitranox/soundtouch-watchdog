"""Which device on the network a radio address belongs to, and what to call it.

A speaker reports the radio address (BSSID) of its access point, while the network knows the access
point by the address of its LAN port. Makers number the two one after the other, so the owner is
the device whose LAN address differs only in the last byte and stands just below the radio's. How
far below is INFERRED from one site: LAN addresses ending 1a and 1d there own radios ending 1c, and
1e and 1f. Where the rule finds nobody, or two, the report shows the radio's last byte instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["Neighbour", "first_label", "owner_of"]

#: How far above its owner's LAN address a radio's may end: the widest seen at the one site known.
_FARTHEST = 2
#: The bit a maker sets in the first byte of an address it made up from its own.
_LOCAL_BIT = 0x02
_OCTETS = 6
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,32}")


@dataclass(frozen=True, slots=True)
class Neighbour:
    """A device this host has spoken to.

    Attributes:
        ip: Its address.
        mac: The address of its LAN port, six hex pairs in lower case.
    """

    ip: str
    mac: str


def owner_of(radio: str, neighbours: Iterable[Neighbour]) -> Neighbour | None:
    """The device a radio belongs to.

    Args:
        radio: The radio address, six hex pairs in lower case.
        neighbours: The devices to choose from.

    Returns:
        The one whose LAN address equals the radio's but for the last byte (and the local bit of
        the first), nearest at or below it; ``None`` when none is near or two are equally near.

    Examples:
        >>> hall = Neighbour("192.0.2.3", "00:00:5e:00:53:1a")
        >>> attic = Neighbour("192.0.2.4", "00:00:5e:00:53:1d")
        >>> [owner_of(f"00:00:5e:00:53:{last}", [hall, attic]) == attic for last in ("1c", "1e", "1f")]
        [False, True, True]
        >>> owner_of("00:00:5e:00:53:23", [hall, attic]) is None
        True
    """
    wanted = _stem_and_last(radio)
    if wanted is None:
        return None
    near: dict[int, list[Neighbour]] = {}
    for neighbour in neighbours:
        has = _stem_and_last(neighbour.mac)
        if has is not None and has[0] == wanted[0] and 0 <= wanted[1] - has[1] <= _FARTHEST:
            near.setdefault(wanted[1] - has[1], []).append(neighbour)
    nearest = near[min(near)] if near else []
    return nearest[0] if len(nearest) == 1 else None


def _stem_and_last(address: str) -> tuple[bytes, int] | None:
    """The first five bytes without the local bit, and the last one."""
    try:
        octets = bytes.fromhex(address.replace(":", ""))
    except ValueError:
        return None
    if len(octets) != _OCTETS:
        return None
    return bytes([octets[0] & ~_LOCAL_BIT, *octets[1:5]]), octets[5]


def first_label(host: str) -> str | None:
    """The first part of a host name, when it can be shown as an access point's name.

    The name comes from outside, so only letters, digits, ``-`` and ``_`` pass, at most 32 of them,
    with a letter among them: a resolver may answer an address with the address itself.

    Examples:
        >>> first_label("ap-hall.example"), first_label("192.0.2.3"), first_label("ap hall.example")
        ('ap-hall', None, None)
    """
    label = host.partition(".")[0]
    return label if _LABEL.fullmatch(label) and any(char.isalpha() for char in label) else None
