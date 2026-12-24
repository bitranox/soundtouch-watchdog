"""Access points named from the neighbour table and the name service."""

from __future__ import annotations

import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any, NoReturn

import pytest

from soundtouch_watchdog.adapters.access_points import NetworkNames, knock, own_subnet, read_neighbours
from soundtouch_watchdog.domain.access_point import Neighbour, first_label, owner_of

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

RADIO = "00:00:5e:00:53:1f"
ARP_HEAD = "IP address       HW type     Flags       HW address            Mask     Device\n"
ROUTE_HEAD = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
#: 192.0.2.0/24 on eth0 and the default route, as a little-endian host prints them.
ROUTES = f"{ROUTE_HEAD}eth0\t00000000\t010200C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n" + (
    "eth0\t000200C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
)


def _arp(*rows: tuple[str, str], flags: str = "0x2") -> str:
    return ARP_HEAD + "".join(f"{ip} 0x1 {flags} {mac} * eth0\n" for ip, mac in rows)


# --- the owner of a radio -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lan", "owned"),
    [
        ("00:00:5e:00:53:1f", True),
        ("00:00:5e:00:53:1d", True),
        ("00:00:5e:00:53:1c", False),
        ("00:00:5e:00:53:60", False),
        ("02:00:5e:00:53:1e", True),
        ("04:00:5e:00:53:1e", False),
        ("00:00:5e:00:54:1e", False),
        ("not an address", False),
        ("00:00:5e:00:53", False),
    ],
    ids=["same", "two-below", "three-below", "above", "local-bit", "other-bit", "other-stem", "no-address", "short"],
)
def test_an_access_point_s_lan_address_ends_at_most_two_below_its_radio_s(lan: str, *, owned: bool) -> None:
    neighbour = Neighbour("192.0.2.3", lan)
    assert owner_of(RADIO, [neighbour]) == (neighbour if owned else None)


def test_the_nearest_device_owns_the_radio() -> None:
    near, far = Neighbour("192.0.2.4", "00:00:5e:00:53:1e"), Neighbour("192.0.2.3", "00:00:5e:00:53:1d")
    assert owner_of(RADIO, [far, near]) == near
    assert owner_of(RADIO, [near, far]) == near


def test_two_devices_equally_near_leave_the_radio_without_an_owner() -> None:
    twice = [Neighbour(f"192.0.2.{last}", "00:00:5e:00:53:1d") for last in (3, 4)]
    assert owner_of(RADIO, twice) is None
    # The nearer one is still certain.
    assert owner_of(RADIO, [*twice, Neighbour("192.0.2.5", "00:00:5e:00:53:1e")]) == Neighbour(
        "192.0.2.5", "00:00:5e:00:53:1e"
    )


@pytest.mark.parametrize(
    "host",
    ["", ".example", "ap\x1b[31m.example", "ap\u202e.example", "<b>.example", "a" * 33, "1234", "192.0.2.3", "ap\n"],
)
def test_a_name_that_could_not_be_shown_is_refused(host: str) -> None:
    assert first_label(host) is None


# --- the kernel's tables ------------------------------------------------------------------------


def test_only_devices_whose_address_is_known_are_read() -> None:
    table = _arp(("192.0.2.3", "00:00:5E:00:53:1A")) + "192.0.2.4 0x1 0x0 00:00:5e:00:53:1b * eth0\nshort line\n"
    table += "192.0.2.5 0x1 0x2 00:00:00:00:00:00 * eth0\n192.0.2.6 0x1 zz 00:00:5e:00:53:1b * eth0\n"
    assert list(read_neighbours(table)) == [Neighbour("192.0.2.3", "00:00:5e:00:53:1a")]


@pytest.mark.os_linux
def test_the_subnet_shared_with_a_speaker_is_asked_and_no_other() -> None:
    hosts = own_subnet(ROUTES, ["203.0.113.9", "192.0.2.21"])
    assert (len(hosts), hosts[0], hosts[-1]) == (254, "192.0.2.1", "192.0.2.254")
    assert own_subnet(ROUTES, ["203.0.113.9", "speaker.example", ""]) == ()


def test_a_default_route_without_a_gateway_is_no_network_of_this_host() -> None:
    # As a tunnel or a dial-up line has it: without a gateway, but its empty mask holds every address.
    on_link = f"{ROUTE_HEAD}ppp0\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
    assert own_subnet(on_link, ["203.0.113.9"]) == ()


@pytest.mark.os_linux
def test_of_a_wide_network_only_the_speaker_s_24_is_asked() -> None:
    # 198.18.0.0/15
    wide = f"{ROUTE_HEAD}eth0\t000012C6\t00000000\t0001\t0\t0\t0\t0000FEFF\t0\t0\t0\n"
    hosts = own_subnet(wide, ["198.19.7.20"])
    assert (len(hosts), hosts[0], hosts[-1]) == (254, "198.19.7.1", "198.19.7.254")


def test_a_host_without_the_tables_names_nobody(tmp_path: Path) -> None:
    names = NetworkNames(neighbours=tmp_path / "arp", routes=tmp_path / "route", name_of=_never, knock=_never)
    assert names.look_up([RADIO], near=["192.0.2.21"]) == {}


def _never(_: object) -> NoReturn:
    raise AssertionError


# --- the lookup ---------------------------------------------------------------------------------


class _Network:
    """A network whose devices answer once they were knocked at."""

    def __init__(self, tmp_path: Path, *, silent: str = "") -> None:
        self.arp, self.route = tmp_path / "arp", tmp_path / "route"
        self.arp.write_text(_arp(("192.0.2.3", "00:00:5e:00:53:1a")), encoding="ascii")
        self.route.write_text(ROUTES, encoding="ascii")
        self.silent = silent
        self.asked: list[str] = []
        self.steps: list[str] = []

    def knock(self, addresses: Sequence[str]) -> None:
        self.steps.append(f"knock at {len(addresses)}")

    def settle(self, seconds: float) -> None:
        self.steps.append(f"wait {seconds:g}")
        self.arp.write_text(
            _arp(("192.0.2.3", "00:00:5e:00:53:1a"), ("192.0.2.4", "00:00:5e:00:53:1d")), encoding="ascii"
        )

    def name_of(self, ip: str) -> str:
        self.asked.append(ip)
        if ip == self.silent:
            raise OSError
        return {"192.0.2.3": "ap-hall.example", "192.0.2.4": "ap-attic.example"}[ip]

    def names(self, *radios: str) -> dict[str, str]:
        names = NetworkNames(
            neighbours=self.arp, routes=self.route, name_of=self.name_of, knock=self.knock, settle=self.settle
        )
        return dict(names.look_up(radios, near=["192.0.2.21"]))


@pytest.mark.os_linux
def test_a_radio_nobody_owns_yet_makes_the_host_ask_its_subnet_once(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    radios = ("00:00:5e:00:53:1c", "00:00:5e:00:53:1e", "00:00:5e:00:53:1f", "00:00:5e:00:53:99")
    assert network.names(*radios) == dict(zip(radios, ("ap-hall", "ap-attic", "ap-attic"), strict=False))
    assert network.steps == ["knock at 254", "wait 1"]
    # One question per access point, not per radio.
    assert network.asked == ["192.0.2.3", "192.0.2.4"]


def test_known_owners_are_named_without_asking_the_subnet(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    assert network.names("00:00:5e:00:53:1c") == {"00:00:5e:00:53:1c": "ap-hall"}
    assert network.steps == []


def test_an_access_point_the_name_service_does_not_know_is_left_out(tmp_path: Path) -> None:
    network = _Network(tmp_path, silent="192.0.2.3")
    assert network.names("00:00:5e:00:53:1c") == {}


def test_a_name_service_that_hangs_costs_the_budget_and_keeps_what_was_found(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    network.settle(0)
    released = Event()

    def name_of(ip: str) -> str:
        if ip == "192.0.2.4":
            released.wait()
        return "ap-hall.example"

    names = NetworkNames(budget_s=0.2, neighbours=network.arp, routes=network.route, name_of=name_of, knock=_never)
    started = time.monotonic()
    try:
        found = names.look_up(["00:00:5e:00:53:1c", "00:00:5e:00:53:1e"], near=[])
        assert 0.15 <= time.monotonic() - started < 2
    finally:
        released.set()
    assert found == {"00:00:5e:00:53:1c": "ap-hall"}


# --- what the host itself does ------------------------------------------------------------------


@contextmanager
def _refusing(event: str, refusal: Callable[[], Exception]) -> Generator[list[Any]]:
    """Every ``event`` of the interpreter fails before it happens; yields the last argument of each."""
    refused: list[Any] = []
    active = True

    def hook(name: str, args: tuple[Any, ...]) -> None:
        if active and name == event:
            refused.append(args[-1])
            raise refusal()

    # An audit hook cannot be taken out again, so it is switched off.
    sys.addaudithook(hook)
    try:
        yield refused
    finally:
        active = False


def test_a_knock_is_one_datagram_and_an_address_the_host_refuses_does_not_stop_it() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(5)
        # A host sends nothing to the broadcast address unless the socket asked for it.
        knock(["255.255.255.255", "127.0.0.1"], port=listener.getsockname()[1])
        assert listener.recv(16) == b"\0"


@pytest.mark.os_linux
def test_a_lookup_knocks_at_the_discard_port_of_every_address_of_the_subnet(tmp_path: Path) -> None:
    network = _Network(tmp_path)
    names = NetworkNames(neighbours=network.arp, routes=network.route, name_of=network.name_of, settle=network.settle)
    with _refusing("socket.sendto", lambda: OSError("not from a test")) as knocked:
        assert names.look_up([RADIO], near=["192.0.2.21"]) == {RADIO: "ap-attic"}
    assert knocked == [(f"192.0.2.{host}", 9) for host in range(1, 255)]


def test_a_lookup_asks_the_host_s_name_service(tmp_path: Path) -> None:
    table = tmp_path / "arp"
    table.write_text(_arp(("127.0.0.1", RADIO)), encoding="ascii")
    own_name = first_label(socket.gethostbyaddr("127.0.0.1")[0])
    assert own_name is not None
    assert NetworkNames(neighbours=table, knock=_never).look_up([RADIO], near=[]) == {RADIO: own_name}


def test_a_lookup_reads_the_kernel_s_own_tables() -> None:
    names = NetworkNames()
    assert (names.neighbours, names.routes) == (Path("/proc/net/arp"), Path("/proc/net/route"))


def test_a_host_that_cannot_start_a_thread_has_no_names() -> None:
    with _refusing("_thread.start_joinable_thread", lambda: RuntimeError("can't start new thread")) as refused:
        assert NetworkNames(budget_s=1.0).look_up([RADIO], near=["192.0.2.21"]) == {}
    assert len(refused) == 1
