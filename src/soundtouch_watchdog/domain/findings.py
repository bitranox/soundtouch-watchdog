"""The kinds of fault a pass can find, and the fix each one names.

Every alert an owner receives says which fix applies, so the fix text lives beside the kind and
not in the notifier. The wording follows the design's table; station and service texts name the
limits of what was actually measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["SERVICE_SUBJECT", "SITE_SUBJECT", "Finding", "FindingKind", "notifier_subject", "station_subject"]

#: The subject of a finding about the AfterTouch service itself rather than a speaker.
SERVICE_SUBJECT = "service"
#: The subject of the one ``unreachable`` key a site keeps when ``unreachable_scope`` is ``site``:
#: every unreachable speaker counts towards it, so no speaker has a key of its own.
SITE_SUBJECT = "site"


def station_subject(stream: str) -> str:
    """The subject of a finding about one stream, shared by every preset that holds it.

    Examples:
        >>> station_subject("http://radio.example/live")
        'station:http://radio.example/live'
    """
    return f"station:{stream}"


def notifier_subject(name: str) -> str:
    """The subject of a finding about one of the watchdog's own notifiers.

    Examples:
        >>> notifier_subject("ntfy")
        'notifier:ntfy'
    """
    return f"notifier:{name}"


class FindingKind(StrEnum):
    """One kind of fault. The value is the name used in JSON, logs and alerts."""

    SHORT = "short"
    ACCOUNT_SHORT = "account-short"
    DISAGREES = "disagrees"
    UNREGISTERED = "unregistered"
    WEDGED = "wedged"
    UNREACHABLE = "unreachable"
    FELL_OFF = "fell-off"
    CLOCK_RESET = "clock-reset"
    STATION_DEAD = "station-dead"
    SERVICE_DOWN = "service-down"
    DEVICE_ENTRY_UNREADABLE = "device-entry-unreadable"
    NOTIFIER_FAILING = "notifier-failing"
    REGISTRY_FOREIGN = "registry-foreign"
    #: The registry the service answers with lacks an entry a speaker needs for radio
    #: (``LOCAL_INTERNET_RADIO``, ``TUNEIN``): a speaker has no address to fetch that from.
    REGISTRY_ENTRY_MISSING = "registry-entry-missing"
    #: The service answers, but its BMX registry cannot be fetched or parsed: what it tells the
    #: speakers cannot be judged at all. A down service is ``service-down``'s instead.
    REGISTRY_UNREADABLE = "registry-unreadable"
    ABSOLUTE_LOCATION = "absolute-location"
    #: The service is up and lists no speaker, and no last-known-good names one: there is nothing
    #: to watch. ``serve``'s counted form of what ``check`` calls UNKNOWN (one reading cannot count a
    #: streak, so ``check`` keeps its exit 2). Raised by the watched pass, which knows the expected
    #: set, never by :func:`~.classify.classify_site`. A site with a last-known-good that loses its
    #: whole list raises ``fell-off`` for each known speaker instead, so one fault never runs two
    #: streaks.
    NO_SPEAKERS = "no-speakers"
    #: Too many Wi-Fi samples of the last hour were lost (:mod:`.wifi_link`). Raised only while Wi-Fi
    #: sampling is on, by the watched pass, from the stored samples.
    WIFI_LINK = "wifi-link"

    @property
    def fix(self) -> str:
        """The action this kind of fault needs, as the alert states it."""
        return _FIXES[self]

    @property
    def alerts(self) -> bool:
        """Does this kind reach an owner at all?

        ``unregistered`` is expected and never does. ``absolute-location`` is informational: the
        preset still plays, AfterTouch's own Health tab lists it, so it is reported in a check
        but neither alerts nor changes the exit code.
        """
        return self not in _SILENT

    @property
    def repairable(self) -> bool:
        """May an opt-in repair act on this kind? Only ``account-short``, ``clock-reset``, ``short`` and ``wedged``.

        ``clock-reset`` is set right over ssh by its own planner (``clock_repair``). ``wedged`` is
        cleared by one POWER press, sent only after two reads both read wedged (``wedge_repair``).

        ``account-short`` (a slot the account's stored preset copy lost while the speaker still
        holds it) is accepted for a repair that puts it back service-side from the speaker's own
        preset, with no speaker write; :mod:`.repair` plans that, and a pass's account step runs it.
        ``short`` (a speaker lost a button) is accepted for a repair that stores the button on the
        speaker itself, from the speaker's own row in the account's copy or, lost on both sides,
        from its peers' rows (:mod:`.short_repair`); the account step plans it after
        ``account-short``. ``disagrees`` is never repairable: the account holding another station
        is a person's choice, and a wrong write there spreads to every speaker of the account. No
        write fixes the other kinds.
        """
        return self in _REPAIRABLE

    @property
    def counted_in_passes(self) -> bool:
        """Is this kind's threshold a number of passes that found it?

        ``notifier-failing``'s is a number of failed deliveries in a row instead, counted by the
        notifier health: a pass with nothing due sends nothing, so it learns nothing about a
        notifier, and counting passes would turn one failed send into an alert over quiet passes.
        Its finding exists only once the threshold is met, so it is due on the first pass that
        finds it.

        ``wifi-link``'s is a number of lost samples in the last hour, counted where the finding is made
        (:meth:`~.wifi_link.LinkWindow.bad`), so it is due on the first pass that finds it too.
        """
        return self not in _COUNTED_ELSEWHERE

    @property
    def names_a_speaker(self) -> bool:
        """Is this kind's subject a speaker (its device id, or the address it was listed by)?

        ``unreachable`` is, except for its site-wide key (``SITE_SUBJECT``); ask the key
        (:attr:`~.watch.AlertKey.names_a_speaker`) where that one may turn up.
        """
        return self not in _SITE_KINDS


_FIXES: dict[FindingKind, str] = {
    FindingKind.SHORT: "Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
    FindingKind.ACCOUNT_SHORT: (
        "The speaker still plays; the service's own copy is thin. Restore it before the next "
        "account sync empties the speaker: 'Take the speaker's' in the player, per button."
    ),
    FindingKind.DISAGREES: "Settle each button in the AfterTouch player: 'Keep ours' or 'Take the speaker's'.",
    FindingKind.UNREGISTERED: "Nothing: expected where the speaker reports no account (firmware 20).",
    FindingKind.WEDGED: "Press POWER on the speaker once; its state machine is stuck in setup.",
    FindingKind.UNREACHABLE: (
        "Look at the speaker's power and network. If it answers but its radio source stays not "
        "READY, re-run the soundtouch-decloud migration step for that source."
    ),
    FindingKind.FELL_OFF: "Re-run the soundtouch-decloud migration step named in the detail.",
    FindingKind.CLOCK_RESET: (
        "The watchdog sets the clock over ssh while [watchdog.repair] is enabled, lists clock-reset in kinds "
        "and no dry_run holds it; by hand: the soundtouch-decloud clock step. HTTPS stations fail until then."
    ),
    FindingKind.STATION_DEAD: (
        "Find the station's current stream (soundtouch-decloud validate). Probed from the watchdog's "
        "host, not the speaker: a stream that passes here can still fail on the speaker's older TLS."
    ),
    FindingKind.SERVICE_DOWN: "Look at the AfterTouch container.",
    FindingKind.DEVICE_ENTRY_UNREADABLE: (
        "Check this entry in the AfterTouch device list; it is not a usable IP address."
    ),
    FindingKind.NOTIFIER_FAILING: (
        "Check this notifier's settings and its server (the SMTP host, or the ntfy server, topic "
        "and token); the watchdog's log names each failed delivery."
    ),
    FindingKind.REGISTRY_FOREIGN: (
        "Set AfterTouch's server_url to the address the speakers reach it at. A server_url persisted in "
        "its data/settings.json overrides the SERVER_URL environment variable, and a cloned container "
        "keeps the one of the container it was cloned from. Then reboot every speaker: a speaker reads "
        "the registry when it starts and keeps the old address until it restarts."
    ),
    FindingKind.REGISTRY_ENTRY_MISSING: (
        "Look at the AfterTouch container and its release: its BMX registry no longer lists every "
        "service a speaker needs for internet radio and TuneIn. Once it does again, reboot every "
        "speaker: a speaker reads the registry when it starts."
    ),
    FindingKind.REGISTRY_UNREADABLE: (
        "Look at the AfterTouch container and its log: it answers, but its BMX registry (where it "
        "tells the speakers to fetch radio and TuneIn from) cannot be read, so whether it still "
        "names the right host is not known."
    ),
    FindingKind.ABSOLUTE_LOCATION: (
        "Nothing is broken: the absolute form still plays. The quick fix on AfterTouch's Health tab "
        "rewrites these presets into the relative form it writes now."
    ),
    FindingKind.NO_SPEAKERS: (
        "The service lists no speakers: check that service_url names the right AfterTouch instance "
        "and that the speakers are redirected to it."
    ),
    FindingKind.WIFI_LINK: (
        "Look at the speaker's Wi-Fi: the access point it uses (the daily Wi-Fi report names it), the "
        "distance, interference. A speaker that is switched off or unplugged reads the same as a lost link."
    ),
}

_REPAIRABLE = frozenset({FindingKind.ACCOUNT_SHORT, FindingKind.CLOCK_RESET, FindingKind.SHORT, FindingKind.WEDGED})
_SITE_KINDS = frozenset(
    {
        FindingKind.STATION_DEAD,
        FindingKind.SERVICE_DOWN,
        FindingKind.DEVICE_ENTRY_UNREADABLE,
        FindingKind.NOTIFIER_FAILING,
        FindingKind.REGISTRY_FOREIGN,
        FindingKind.REGISTRY_ENTRY_MISSING,
        FindingKind.REGISTRY_UNREADABLE,
        FindingKind.NO_SPEAKERS,
    }
)
_COUNTED_ELSEWHERE = frozenset({FindingKind.NOTIFIER_FAILING, FindingKind.WIFI_LINK})
_SILENT = frozenset({FindingKind.UNREGISTERED, FindingKind.ABSOLUTE_LOCATION})


@dataclass(frozen=True, slots=True)
class Finding:
    """One fault found in one pass.

    Attributes:
        kind: What is wrong.
        subject: The speaker's device id, ``SERVICE_SUBJECT``, ``station:<stream url>``,
            ``device-entry:<raw device-list key>``, ``notifier:<name>``, or ``SITE_SUBJECT`` for
            the site-wide ``unreachable`` key.
        subject_name: What a person calls the subject (the speaker's name, the station's name).
        detail: What was measured, in one line.
        accept_may_fix: The fault is a difference against last-known-good, so an owner's own
            change in the player may have caused it and ``accept`` settles it. Decided by the
            cause, not the kind: a speaker ``short`` against the service's copy, or ``fell-off``
            to the Bose cloud, is not settled by a new last-known-good.
    """

    kind: FindingKind
    subject: str
    subject_name: str
    detail: str
    accept_may_fix: bool = False
