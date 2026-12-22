"""The values a repair is planned, recorded and judged with.

They live apart from :mod:`.repair` (which plans and judges) and :mod:`.watch` (which remembers):
the state needs ``RepairResult`` and ``AccountView`` while planning needs the state's
``Baseline``, so keeping the shared values here, importing neither module, means the two never
import each other.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
import urllib.parse
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pydantic import AnyHttpUrl, TypeAdapter, ValidationError

from .ahead_note import AheadNote, ahead_note, counted_from
from .locations import comparison_key

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from .findings import FindingKind
    from .readings import DeviceRef, Preset, StoredRow

__all__ = [
    "AccountView",
    "AdoptAttempt",
    "AdoptFailure",
    "HyphenatedEnum",
    "Refusal",
    "RefusalReason",
    "RepairAction",
    "RepairMode",
    "RepairPlanSettings",
    "RepairResult",
    "RepairWrite",
    "ServiceOrigin",
    "SpeakerView",
    "StationKey",
    "repair_modes_text",
]

_HTTP_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)
_DEFAULT_PORTS = {"http": 80, "https": 443}
#: What an authority may not hold: a parser-dependent delimiter, userinfo, or an escape.
_AUTHORITY_REFUSED = frozenset("\\@%")
#: How many dot-separated parts glibc's inet_aton reads a numeric IPv4 host in.
_INET_ATON_PARTS_MAX = 4
#: One part of a numeric IPv4 host as glibc's inet_aton reads it: hex after 0x, octal after a
#: leading 0, decimal otherwise. An empty part, or "0x" with no digit after it, is no number.
_INET_ATON_PART = re.compile(r"0[xX](?P<hex>[0-9a-fA-F]+)|0(?P<octal>[0-7]*)|(?P<decimal>[1-9][0-9]*)", re.ASCII)


class RepairAction(StrEnum):
    """What a preset repair write does, and so where it is sent.

    ``adopt`` asks the service to take a speaker's own preset into the account's copy (the
    ``account-short`` repair); ``store`` writes a preset to a speaker's own button with its
    ``storePreset`` (the ``short`` repair). The wedge repair's POWER press is a key sent to a
    speaker, not a preset write: its own record (:class:`~.wedge_repair.WedgeRecord`) names it,
    never this enum.
    """

    ADOPT = "adopt"
    STORE = "store"


@dataclass(frozen=True, slots=True, order=True)
class StationKey:
    """What a preset, a write and a stored row must share to hold the same station.

    The location is compared by :func:`.comparison_key`, never byte for byte (a relative and an
    absolute spelling of one Orion location are one station), and never by a decoded stream field
    stored beside it: an adopt writes the location, so a stream field gone stale must not vouch
    for a station the location does not hold. Every comparison of two stations builds both sides
    through the constructors here, so the rule has this one owner.

    Attributes:
        compares_as: What the location compares by (:func:`.comparison_key`).
        name: The station name the button shows.

    Examples:
        >>> StationKey.of_location("spotify:x", "Jazz")
        StationKey(compares_as='spotify:x', name='Jazz')
    """

    compares_as: str
    name: str

    @classmethod
    def of_location(cls, location: str, name: str) -> StationKey:
        """The station at ``location`` showing ``name``."""
        return cls(compares_as=comparison_key(location), name=name)

    @classmethod
    def of_preset(cls, preset: Preset) -> StationKey:
        """The station a speaker's button holds."""
        return cls.of_location(preset.location, preset.name)

    @classmethod
    def of_write(cls, write: RepairWrite) -> StationKey:
        """The station an adopt puts into the account's copy."""
        return cls.of_location(write.location, write.name)

    @classmethod
    def of_row(cls, row: StoredRow) -> StationKey:
        """The station a row of the service's stored copy holds."""
        return cls.of_location(row.location, row.name)


@dataclass(frozen=True, slots=True)
class RepairWrite:
    """One request a repair would send.

    Attributes:
        action: What the request does.
        device: For an adopt, the speaker whose own preset is adopted into the account's copy; for
            a store, the speaker whose button is written.
        slot: The button.
        location: The Orion location, relative or absolute, copied byte for byte from its source:
            the speaker's own preset for an adopt, a row of a stored copy for a store.
        name: The station name the button shows.
    """

    action: RepairAction
    device: DeviceRef
    slot: int
    location: str
    name: str


class AdoptFailure(StrEnum):
    """Why an adopt did not succeed, told apart by what the service can have done with it.

    Only ``unknown`` leaves open that the service adopted the preset anyway; the other three are
    adopts that provably changed nothing.
    """

    NOT_SENT = "not-sent"
    """No connection was made, so no byte of the request left this host."""
    REFUSED = "refused"
    """The service answered a client error (4xx): it refused the request and adopted nothing."""
    UNAUTHORIZED = "unauthorized"
    """The service answered 401 or 403: its control area asks for credentials, which no adopt sends."""
    UNKNOWN = "unknown"
    """Sent, but the answer did not say it was kept: a timeout, a cut or oversized answer, a server
    error (5xx), an answer neither 2xx nor 4xx (a 303 answers a POST already acted on), an answer
    that is not a stored copy, or one saying ``success`` false."""


@dataclass(frozen=True, slots=True)
class AdoptAttempt:
    """One preset write sent, an adopt to the service or a store to a speaker, and whether it was taken.

    A success says only that the service or the speaker took the request; whether it held is judged
    later, from what the speakers and the service read then. A store's failures are told apart by
    the same rule as an adopt's, so the one repair step sends both.

    Attributes:
        write: The write sent.
        detail: One line: what was written, or why the attempt failed.
        failure: Why it did not succeed; ``None`` when the request was taken.
    """

    write: RepairWrite
    detail: str
    failure: AdoptFailure | None = None

    @property
    def ok(self) -> bool:
        """The service answered with a stored copy."""
        return self.failure is None

    @property
    def may_have_written(self) -> bool:
        """The preset may be written now: the request was taken, or its answer left it open."""
        return self.failure is None or self.failure is AdoptFailure.UNKNOWN


class HyphenatedEnum(StrEnum):
    """A string enum whose ``auto()`` values are the member names in lower case with hyphens.

    One rule rather than values typed out per member, so a value can never drift from its name.
    """

    @staticmethod
    def _generate_next_value_(name: str, start: int, count: int, last_values: list[Any]) -> str:
        del start, count, last_values
        return name.lower().replace("_", "-")


class RefusalReason(HyphenatedEnum):
    """Why a repair was not planned or not performed. The value is the name logs and messages use.

    Each value is its member's name in lower case with hyphens (:class:`HyphenatedEnum`).

    Examples:
        >>> RefusalReason.ONE_PER_PASS.value, RefusalReason.HOST_MISMATCH.value
        ('one-per-pass', 'host-mismatch')
    """

    DISABLED = auto()
    LATCHED = auto()
    KIND_NOT_ENABLED = auto()
    NO_ACCOUNT = auto()
    RADIO_NOT_READY = auto()
    WEDGED = auto()
    NOT_ANSWERING = auto()
    SOURCES_DISAGREE = auto()
    NO_SOURCE = auto()
    HOST_MISMATCH = auto()
    FOREIGN_LOCATION = auto()
    ACCOUNT_NOT_READ = auto()
    ACCOUNT_DIVERGES = auto()
    PLAN_STALE = auto()
    NOT_CONFIRMED = auto()
    IN_COOLDOWN = auto()
    SLOT_NOT_CONFIRMED = auto()
    NOT_QUIET = auto()
    IN_WINDOW = auto()
    ONE_PER_PASS = auto()
    STATE_MOVED = auto()
    BOTH_KINDS = auto()
    NO_TIME = auto()
    # A plan that needs more than the pass's whole repair budget: no pass ever carries it until a
    # person raises the budget, unlike NO_TIME, which only ran short of what was left this pass.
    BUDGET_TOO_SMALL = auto()
    REPORT_OWED = auto()
    # An account repair whose adopts provably wrote nothing (never sent, refused, unauthorized):
    # it keeps nothing, so the account is as it was before the attempt.
    NOTHING_WRITTEN = auto()
    # A speaker whose POWER press did not clear it: no window ends this, only a person's
    # release-speaker does, because POWER is a toggle and a second press on a box one press did not
    # fix may switch it off.
    HELD_UNTIL_RELEASED = auto()
    # A short store while a speaker of the account (the target included) has a thin copy: a preset
    # edit fires an account sync, and such a sync emptied the one speaker whose copy was missing.
    # The account repair puts the copy right first.
    COPY_THIN = auto()
    # A button restored from the peers that the speaker, on the last pass it held it, held in a set
    # unlike its peers': sharing is conditional on equal sets.
    SET_DIFFERED = auto()
    # A peer that did not answer on the last pass the speaker held the button, or on a pass since:
    # a peer switched off during a delete would still hold the button.
    PEER_MISSED_PASS = auto()


@dataclass(frozen=True, slots=True)
class Refusal:
    """A repair that was not planned or not performed, and why.

    Attributes:
        reason: Which check refused.
        subject: Who the refused repair was for, as ``Finding.subject`` names it.
        detail: What the check saw, in one line.
        kind: ``short`` for a refusal of the short repair, whose step also repairs
            ``account-short``: the alert the refusal is told on. ``None`` for every other step's
            refusal, which is about the one kind that step repairs.
    """

    reason: RefusalReason
    subject: str
    detail: str
    kind: FindingKind | None = None


class RepairResult(StrEnum):
    """How a repair ended, as its record and its message name it."""

    HELD = "held"
    DID_NOT_HOLD = "did-not-hold"
    SPREAD = "spread"
    NOT_VERIFIED = "not-verified"
    IN_PROGRESS = "in-progress"
    INTERRUPTED = "interrupted"
    REFUSED = "refused"
    DRY_RUN = "dry-run"


class RepairMode(StrEnum):
    """Whether a repair kind writes: its effective dry run.

    The value is the token a ``--json`` envelope carries (``live``, ``dry-run``); :attr:`text` is
    how a line, ``serve``'s start message and ``self-check``'s text name it. Nothing reads a mode
    back from the configuration or the state, so the token was free to choose.
    """

    LIVE = "live"
    DRY_RUN = "dry-run"

    @property
    def text(self) -> str:
        """The mode as the text names it.

        Examples:
            >>> RepairMode.DRY_RUN.text, RepairMode.DRY_RUN.value
            ('dry run', 'dry-run')
        """
        return "dry run" if self is RepairMode.DRY_RUN else self.value


def repair_modes_text(modes: Iterable[tuple[FindingKind, RepairMode]]) -> str:
    """Each repair kind with its mode, as ``serve``'s start line, its start message and ``self-check`` name them.

    Args:
        modes: Each kind repair acts on, with its effective mode.

    Returns:
        ``"<kind> <mode>"`` per kind, comma-separated; empty when there is none.

    Examples:
        >>> from soundtouch_watchdog.domain.findings import FindingKind
        >>> modes = ((FindingKind.ACCOUNT_SHORT, RepairMode.DRY_RUN), (FindingKind.CLOCK_RESET, RepairMode.LIVE))
        >>> repair_modes_text(modes)
        'account-short dry run, clock-reset live'
        >>> repair_modes_text(())
        ''
    """
    return ", ".join(f"{kind.value} {mode.text}" for kind, mode in modes)


@dataclass(frozen=True, slots=True)
class SpeakerView:
    """One speaker of an account as last seen whole.

    Its presets, its rows of the service's copy and its slot times are one record, so a view can
    never hold one of them for a speaker without the others.

    Attributes:
        presets: The speaker's buttons.
        stored: The speaker's rows of the service's copy.
        slot_since: Each repairable slot and the epoch second it was first seen faulty; kept apart
            from the view's ``at``, so a slot that turns faulty on a speaker whose fault is already
            confirmed waits a confirm hold of its own.
    """

    presets: tuple[Preset, ...]
    stored: tuple[StoredRow, ...]
    slot_since: Mapping[int, int]

    def __post_init__(self) -> None:
        """Keep a read-only copy of the slot times, so a caller's dict edited later cannot change the view."""
        object.__setattr__(self, "slot_since", MappingProxyType(dict(sorted(self.slot_since.items()))))


@dataclass(frozen=True, slots=True)
class AccountView:
    """Every speaker of one account as last seen whole, which the quiet period is measured from.

    Attributes:
        at: Epoch seconds since which no speaker of the account changed, as the pass that saw it took it.
        speakers: Each speaker of the account, by device id.
        ahead: What the passes noted that saw a time of the view, ``at`` or a slot time, lie after
            this host's time: one note for all of them, since only the clock moves them there;
            ``None`` while none lies ahead (:meth:`noted`).
    """

    at: int
    speakers: Mapping[str, SpeakerView]
    ahead: AheadNote | None = None

    def __post_init__(self) -> None:
        """Keep a read-only copy, so a caller's dict edited later cannot change a view the state saves."""
        object.__setattr__(self, "speakers", MappingProxyType(dict(sorted(self.speakers.items()))))

    def noted(self, *, now: int) -> AccountView:
        """The view with the note that holds at ``now`` (:mod:`.ahead_note`).

        A time that lies after ``now`` is kept, and counts from the note. One the clock has reached
        since the last look is set to what the note's rule counts it from, so it starts no second wait.

        Args:
            now: Epoch seconds of this pass.

        Returns:
            The view to store; noted twice at one ``now``, it stays as it is.

        Examples:
            >>> behind = AccountView(at=900, speakers={}).noted(now=600)
            >>> behind.at, behind.quiet_since
            (900, 600)
            >>> right = behind.noted(now=1000)
            >>> right.at, right.quiet_since, right.ahead is None
            (900, 900, True)
        """
        speakers = {
            device_id: replace(
                speaker, slot_since={slot: self._reached(t, now=now) for slot, t in speaker.slot_since.items()}
            )
            for device_id, speaker in self.speakers.items()
        }
        at = self._reached(self.at, now=now)
        latest = max((at, *(t for speaker in speakers.values() for t in speaker.slot_since.values())))
        return AccountView(at, speakers, ahead_note(latest, self.ahead, now=now) if latest > now else None)

    def _reached(self, taken: int, *, now: int) -> int:
        if taken > now or not self._lay_ahead(taken):
            return taken
        return counted_from(taken, ahead_note(taken, self.ahead, now=now))

    def _lay_ahead(self, taken: int) -> bool:
        return self.ahead is not None and taken > self.ahead.seen_at

    def _counts_from(self, taken: int) -> int:
        return counted_from(taken, self.ahead if self._lay_ahead(taken) else None)

    @property
    def quiet_since(self) -> int:
        """The time the quiet period is counted from: ``at``, or the note's while ``at`` lies ahead."""
        return self._counts_from(self.at)

    def slot_since(self, device_id: str) -> Mapping[int, int]:
        """The time each slot's confirm hold is counted from; none for a speaker the view does not hold.

        Each slot's own time, or the note's while that lies ahead.

        Examples:
            >>> AccountView(at=0, speakers={}).slot_since("F0F000000001")
            {}
        """
        speaker = self.speakers.get(device_id)
        return {} if speaker is None else {slot: self._counts_from(t) for slot, t in speaker.slot_since.items()}


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceOrigin:
    """The scheme, host and port a URL makes a client contact.

    Attributes:
        scheme: ``http`` or ``https``, lower case. Compared too: a speaker told ``https`` tries
            TLS, which a plain-http service on the same port never answers.
        host: Lower case ASCII, without IPv6 brackets or a trailing dot; a numeric IPv4
            spelling is already the dotted quad.
        port: Stated, or the scheme's default (80 or 443), so a stated default port and an
            omitted one compare equal.
    """

    scheme: str
    host: str
    port: int

    def __str__(self) -> str:
        """``scheme://host:port``, an IPv6 host in brackets."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @classmethod
    def of_url(cls, url: str) -> ServiceOrigin | None:
        """The origin an http(s) URL names, or ``None`` when it names none unambiguously.

        The one host normalisation of the watchdog: the settings validator reads
        ``speaker_service_url`` through it, planning judges every location and registry entry
        through it, and the registry alert does too, so no two of them judge one spelling apart.
        pydantic's parser reads a host the way a resolver does: ``2130706433`` and ``0x7f.1`` are
        ``127.0.0.1``.

        It fails closed. URL parsers disagree on where an authority ends: a WHATWG parser
        (pydantic) ends it at a backslash, an RFC 3986 one (``urllib``, libcurl) sees no
        delimiter there and splits userinfo at the last ``@``. So
        ``http://192.0.2.10:8000\\@evil.example/`` is ``192.0.2.10:8000`` to one and
        ``evil.example:80`` to the other. ``None`` comes back, and every caller refuses, when
        the URL holds whitespace or a control character anywhere (parsers drop some of them
        silently); when the authority holds a character outside ASCII (IDNA folds fullwidth
        digits, ideographic full stops and a KELVIN SIGN to ASCII, a client without IDN support
        sends them as written), a backslash, ``@`` (userinfo) or ``%`` (an escape one parser
        decodes and the other does not; an IPv6 zone too, which no speaker-reachable service
        has); or when the host such a client reads differs from pydantic's. That client is
        modelled as ``urllib``'s host, one trailing dot dropped after a name (never after a
        number, which no resolver then reads), a number resolved the way glibc's ``inet_aton``
        resolves it and an IPv6 literal compared as an address: so ``http://192.0.2.10..:8000/``
        and ``http://192.0.2.10.:8000/``, which pydantic reads as ``192.0.2.10``, have no origin,
        while ``http://speakers.example.:8000/`` keeps ``speakers.example``.

        Args:
            url: An absolute URL, such as a registry base URL or an absolute preset location.

        Returns:
            The origin, or ``None``.

        Examples:
            >>> str(ServiceOrigin.of_url("http://Speakers.Example.:80/core02"))
            'http://speakers.example:80'
            >>> ServiceOrigin.of_url("http://2130706433:8000") == ServiceOrigin(
            ...     scheme="http", host="127.0.0.1", port=8000)
            True
            >>> ServiceOrigin.of_url("/station?data=x") is None
            True
            >>> ServiceOrigin.of_url("http://evil.example@192.0.2.10:8000/") is None
            True
        """
        if any(_is_invisible(char) for char in url):
            return None
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return None
        netloc = parts.netloc
        if not parts.hostname or not netloc.isascii() or any(char in _AUTHORITY_REFUSED for char in netloc):
            return None
        # The port needs no second reading: with no backslash in the authority both parsers end
        # it at the same character, and pydantic accepts only ASCII digits there, which urllib
        # reads as the same number.
        whole = cls.pydantic_reading(url)
        if whole is None or not _client_reads_host(parts.hostname, whole.host):
            return None
        return whole

    @classmethod
    def pydantic_reading(cls, url: str) -> ServiceOrigin | None:
        """pydantic's reading of ``url``'s origin, normalised, WITHOUT the fail-closed checks of :meth:`of_url`.

        The one place a host is normalised (IPv6 brackets, trailing dots and case dropped,
        the default port filled in): :meth:`of_url` builds on it, and the settings validator
        names the host it reads when it explains why ``of_url`` named no origin, so the two
        never drift apart. Never compare an origin from here: it is the reading a WHATWG parser
        makes, which another client may not share.

        Args:
            url: An absolute URL.

        Returns:
            The origin, or ``None`` when pydantic reads no http(s) URL with a host.

        Examples:
            >>> str(ServiceOrigin.pydantic_reading("http://evil.example@Speakers.Example.:80/"))
            'http://speakers.example:80'
            >>> ServiceOrigin.pydantic_reading("ftp://192.0.2.10/") is None
            True
        """
        try:
            parsed = _HTTP_URL.validate_python(url)
        except ValidationError:
            return None
        host = (parsed.host or "").strip("[]").rstrip(".").lower()
        if not host:
            return None
        port = parsed.port if parsed.port is not None else _DEFAULT_PORTS[parsed.scheme]
        return cls(scheme=parsed.scheme, host=host, port=port)


def _client_reads_host(hostname: str, host: str) -> bool:
    """Does a client without IDN support, given urllib's ``hostname``, contact pydantic's ``host``?

    ``hostname`` is already lower case (urllib lowers it). One trailing dot after a NAME names the
    same host to a resolver (``localhost.`` resolves); after a NUMBER it names none, since
    ``inet_aton`` does not read the dot and a resolver does not look a number up as a name
    (glibc's ``getaddrinfo``, urllib, curl and Go all refuse ``192.0.2.10.``). Otherwise a number
    is resolved as glibc's ``inet_aton`` resolves it; an IPv6 literal is compared as an address,
    since the two parsers write one address differently.
    """
    client = hostname.removesuffix(".")
    if ":" in client:
        try:
            return ipaddress.IPv6Address(client) == ipaddress.IPv6Address(host)
        except ValueError:
            return False
    address = _inet_aton(client)
    if address and client != hostname:
        return False
    return (address or client) == host


def _inet_aton(text: str) -> str:
    """The dotted quad glibc's ``inet_aton`` reads ``text`` as, or ``""`` when it reads no address.

    One to four parts; every part but the last is one byte, the last fills the remaining bytes
    (``192.0.522`` is ``192.0.2.10``).

    Examples:
        >>> _inet_aton("192.0.522"), _inet_aton("0300.0.2.0xa"), _inet_aton("3221225994")
        ('192.0.2.10', '192.0.2.10', '192.0.2.10')
        >>> _inet_aton("1.2.3.4.0"), _inet_aton("0x.0.2.10"), _inet_aton("08.0.0.1"), _inet_aton("192.0.2.256")
        ('', '', '', '')
    """
    found = [_INET_ATON_PART.fullmatch(part) for part in text.split(".")]
    if len(found) > _INET_ATON_PARTS_MAX or not all(found):
        return ""
    values = [_part_value(match) for match in found if match is not None]
    try:
        head = b"".join(value.to_bytes(1, "big") for value in values[:-1])
        packed = head + values[-1].to_bytes(_INET_ATON_PARTS_MAX + 1 - len(values), "big")
    except OverflowError:
        return ""
    return str(ipaddress.IPv4Address(packed))


def _part_value(match: re.Match[str]) -> int:
    if match["hex"] is not None:
        return int(match["hex"], 16)
    if match["decimal"] is not None:
        return int(match["decimal"])
    return int(match["octal"] or "0", 8)


def _is_invisible(char: str) -> bool:
    # Unicode categories C (control, format, unassigned) and Z (spaces, line and paragraph
    # separators): URL parsers strip or keep these differently, and no URL this watchdog judges
    # legitimately holds one.
    return unicodedata.category(char)[0] in "CZ"


@dataclass(frozen=True, slots=True)
class RepairPlanSettings:
    """What planning needs from the repair settings, and nothing else.

    The settings live in the configuration adapter, which the domain must not import, so the
    adapter builds this value from them (``repair_plan_settings``).

    Attributes:
        speaker_service: Where the speakers reach the service (``speaker_service_url``).
        kinds: The finding kinds repair is switched on for.
    """

    speaker_service: ServiceOrigin
    kinds: frozenset[FindingKind]
