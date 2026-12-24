"""Names of access points from this host's own network: its neighbour table and the name service.

No login anywhere: the kernel already knows the LAN address of every device this host has spoken to
(``/proc/net/arp``, IPv4), and the name service knows many of those devices by name. A device this
host has not spoken to lately is missing from the table, so when a radio finds no owner there, one
empty datagram goes to each address of the speaker's own subnet, at most a /24, and the table is
read once more: the kernel has to ask for each address before it can send.

Every step can fail or hang without harm: the work runs on a thread of its own that is given up
after a fixed time, and what it found by then counts.
"""

from __future__ import annotations

import contextlib
import socket
import sys
import time
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from typing import TYPE_CHECKING

from ..domain.access_point import Neighbour, first_label, owner_of

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

__all__ = ["LOOKUP_BUDGET_S", "NetworkNames", "knock", "own_subnet", "read_neighbours", "reverse_name"]

#: The longest a lookup may take, the wait for answers included.
LOOKUP_BUDGET_S = 5.0
#: How long devices get to answer before the table is read again.
_SETTLE_S = 1.0
#: The discard port: a device that takes the datagram throws it away.
_DISCARD = 9
_WIDEST_PREFIX = 24
_COMPLETE = 0x2
_NO_ADDRESS = "00:00:00:00:00:00"


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkNames:
    """Looks access points up on this host's network.

    Attributes:
        budget_s: The longest one lookup may take.
        neighbours: The kernel's neighbour table; a host without one names nobody.
        routes: The kernel's IPv4 routes.
        name_of: The name service: the host name of an address; raises ``OSError`` without one.
        knock: Makes the kernel ask for the addresses given.
        settle: Waits for the answers.
    """

    budget_s: float = LOOKUP_BUDGET_S
    neighbours: Path = Path("/proc/net/arp")
    routes: Path = Path("/proc/net/route")
    name_of: Callable[[str], str] | None = None
    knock: Callable[[Sequence[str]], None] | None = None
    settle: Callable[[float], None] = time.sleep

    def look_up(self, radios: Collection[str], *, near: Collection[str]) -> Mapping[str, str]:
        """The names of the access points these radio addresses belong to.

        Args:
            radios: The radio addresses, in lower case.
            near: Addresses of the speakers, which say which subnet to ask.

        Returns:
            A name per radio address, for those that have one; never an error.
        """
        found: SimpleQueue[tuple[str, str]] = SimpleQueue()
        worker = Thread(target=self._work, args=(tuple(radios), tuple(near), found), name="access-points", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            # A host that has no thread left to give: the report shows the radio addresses.
            return {}
        worker.join(self.budget_s)
        return dict(_taken(found))

    def _work(self, radios: Sequence[str], near: Sequence[str], found: SimpleQueue[tuple[str, str]]) -> None:
        owners = self._owners(radios)
        if len(owners) < len(set(radios)):
            subnet = own_subnet(_text(self.routes), near)
            if subnet:
                (self.knock or knock)(subnet)
                self.settle(_SETTLE_S)
                owners = self._owners(radios)
        # An access point has a radio per band: its name is asked for once.
        for ip in dict.fromkeys(owners.values()):
            name = self._name(ip)
            if name is not None:
                for radio in (radio for radio, owner in owners.items() if owner == ip):
                    found.put((radio, name))

    def _owners(self, radios: Sequence[str]) -> dict[str, str]:
        table = tuple(read_neighbours(_text(self.neighbours)))
        owned = {radio: owner_of(radio, table) for radio in radios}
        return {radio: owner.ip for radio, owner in owned.items() if owner is not None}

    def _name(self, ip: str) -> str | None:
        try:
            return first_label((self.name_of or reverse_name)(ip))
        except OSError, UnicodeError:
            return None


def _taken(found: SimpleQueue[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    # A worker given up on may still be adding: take what is there and do not wait.
    with contextlib.suppress(Empty):
        while True:
            yield found.get_nowait()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return ""


def reverse_name(ip: str) -> str:
    """The host name the name service gives an address.

    Raises:
        OSError: It has none, or could not be asked.
    """
    return socket.gethostbyaddr(ip)[0]


def read_neighbours(table: str) -> Iterator[Neighbour]:
    """The devices of ``/proc/net/arp`` whose LAN address is known.

    Examples:
        >>> table = '''IP address  HW type  Flags  HW address         Mask  Device
        ... 192.0.2.3   0x1      0x2    00:00:5E:00:53:1A  *     eth0
        ... 192.0.2.9   0x1      0x0    00:00:00:00:00:00  *     eth0'''
        >>> list(read_neighbours(table))
        [Neighbour(ip='192.0.2.3', mac='00:00:5e:00:53:1a')]
    """
    for line in table.splitlines()[1:]:
        match line.split():
            case [ip, _, flags, mac, *_] if _number(flags) & _COMPLETE and mac != _NO_ADDRESS:
                yield Neighbour(ip=ip, mac=mac.lower())
            case _:
                pass


def _number(text: str) -> int:
    try:
        return int(text, 16)
    except ValueError:
        return 0


def own_subnet(routes: str, near: Iterable[str]) -> tuple[str, ...]:
    """The addresses of the network this host shares with a speaker, at most the /24 around it.

    Args:
        routes: ``/proc/net/route``.
        near: The speakers' addresses; the first one on a network of this host decides.

    Returns:
        Every host address of it; empty when no speaker is on a network this host is part of.
    """
    networks = tuple(_connected(routes))
    for text in near:
        with contextlib.suppress(ValueError):
            address = IPv4Address(text)
            for network in networks:
                if address in network:
                    around = IPv4Network((address, max(network.prefixlen, _WIDEST_PREFIX)), strict=False)
                    return tuple(str(host) for host in around.hosts())
    return ()


def _connected(routes: str) -> Iterator[IPv4Network]:
    # Columns: Iface Destination Gateway Flags RefCnt Use Metric Mask ...; a network without a
    # gateway is one this host is part of, and one with an empty mask is the default route.
    for line in routes.splitlines()[1:]:
        match line.split():
            case [_, destination, "00000000", _, _, _, _, mask, *_] if _number(mask):
                yield IPv4Network((_address(destination), str(_address(mask))), strict=False)
            case _:
                pass


def _address(text: str) -> IPv4Address:
    # The kernel prints the four bytes as one number in the machine's own byte order.
    return IPv4Address(_number(text).to_bytes(4, sys.byteorder))


def knock(addresses: Sequence[str], *, port: int = _DISCARD) -> None:
    """Send one byte to ``port`` of each address, waiting for nothing and nobody."""
    for address in addresses:
        # A socket each: datagrams waiting for an address to answer fill one socket's buffer.
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.settimeout(0)
            sender.sendto(b"\0", (address, port))
