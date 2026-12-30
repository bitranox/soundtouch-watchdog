"""The ``[watchdog]`` configuration section, parsed once at the boundary.

Every value the watchdog runs on lives here and in the shipped ``6*-watchdog-*.toml`` companions
(one file per group, see CONFIG.md "Where each setting lives"), which state the same defaults: the
alert policy is built from these settings (:func:`alert_policy`), never from constants of its own.
"""

from __future__ import annotations

import functools
import math
import re
import socket
import threading
from dataclasses import dataclass
from datetime import time
from ipaddress import IPv4Address, IPv6Address, ip_address
from itertools import pairwise
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import platformdirs
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    BeforeValidator,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.access_points import LOOKUP_BUDGET_S
from soundtouch_watchdog.adapters.languages import words_or_english
from soundtouch_watchdog.adapters.speaker.ssh import known_hosts_problem
from soundtouch_watchdog.adapters.speaker.ssh_clock import GATEWAY_TIMEOUT_S
from soundtouch_watchdog.application.account_repair import PRESET_BUTTONS, STORE_GAP_S, RepairWrites, repair_reserve_s
from soundtouch_watchdog.application.pass_guard import DeadlineBudget, SiteWaves, StopSizing, lock_wait_bound
from soundtouch_watchdog.application.serve import ServeConfig, stop_latency_s
from soundtouch_watchdog.application.site import (
    SERVICE_CALLS_BEFORE_SPEAKERS,
    SERVICE_CALLS_PER_ADDRESS,
    speaker_waves,
    waves,
)
from soundtouch_watchdog.application.watch_pass import AccountRepairConfig, PassConfig
from soundtouch_watchdog.application.wedge_repair import press_reserve_s
from soundtouch_watchdog.application.wifi_report import READ_BUDGET_S, WifiReportConfig
from soundtouch_watchdog.domain.account_repair import AccountRepairPolicy, latch_words
from soundtouch_watchdog.domain.baseline import ACCOUNT_ENDING_CHARS
from soundtouch_watchdog.domain.changeable import is_time_of_day
from soundtouch_watchdog.domain.clock_repair import ClockRepairPolicy
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.locations import is_cloud_host
from soundtouch_watchdog.domain.message_part import MessageLevel, MessagePart
from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
from soundtouch_watchdog.domain.repair_types import RepairMode, RepairPlanSettings, ServiceOrigin
from soundtouch_watchdog.domain.routing import MessageRouting, NotifierSwitches
from soundtouch_watchdog.domain.spoken import Language
from soundtouch_watchdog.domain.text import exception_text, is_control_character, strip_control_characters
from soundtouch_watchdog.domain.wedge_repair import WedgePolicy
from soundtouch_watchdog.domain.wedge_watch import WedgeWatchPolicy
from soundtouch_watchdog.domain.wifi import HOUR_S
from soundtouch_watchdog.domain.wifi_link import LinkPolicy
from soundtouch_watchdog.domain.wifi_report import LONG_UNKNOWN_MIN, UNKNOWN_TROUBLE_MIN, SignalLimits
from soundtouch_watchdog.domain.wifi_report_due import ReportTime

from .api_settings import ApiSettings
from .text_fields import text_only

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence
    from datetime import tzinfo
    from typing import LiteralString

    from soundtouch_watchdog.domain.readings import DeviceRef

    #: Maps a host name to its addresses; empty when it does not resolve.
    Resolve = Callable[[str], Sequence[str]]

__all__ = [
    "LOOKUP_UNAVAILABLE",
    "AccountRepairSettings",
    "AdminCredentials",
    "AlertSettings",
    "ClockRepairSettings",
    "HeartbeatSettings",
    "Intervals",
    "MessageSwitchSettings",
    "MessagesSettings",
    "NameLookupUnavailableError",
    "NtfySettings",
    "RepairSettings",
    "ServiceManagerSettings",
    "SettingsTryAgainError",
    "ShortRepairSettings",
    "SshSettings",
    "StateSettings",
    "Thresholds",
    "Timeouts",
    "WatchdogSettings",
    "WedgedRepairSettings",
    "WifiSettings",
    "account_repair_policy",
    "alert_policy",
    "budget_advice",
    "delivery_budget_s",
    "load_watchdog_settings",
    "message_routing",
    "one_live_account_repair_s",
    "one_live_short_repair_s",
    "one_press_s",
    "one_slow_pass_s",
    "pass_budget",
    "pass_config",
    "repair_plan_settings",
    "repair_warnings",
    "resolve_host",
    "serve_config",
    "serve_stop_latency_s",
    "serve_stop_sizing",
    "state_file",
    "state_lock_wait_s",
    "wedge_repair_policy",
    "wedge_watch_policy",
    "wifi_report_config",
]

#: How long serve may take to build the Wi-Fi report, on top of the notifiers' budgets.
_WIFI_REPORT_BUDGET_S = READ_BUDGET_S + LOOKUP_BUDGET_S
_STATE_FILE_NAME = "state.json"
_SITE_NAME_LIMIT = 64
_HTTP_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)
_DEFAULT_PORTS = {"http": 80, "https": 443}
# unregistered (expected) and absolute-location (informational) never alert (FindingKind.alerts),
# so they have no setting; the policy still wants a threshold for every kind.
_NEVER_ALERTS_THRESHOLD = 1
# ntfy's own rule for a topic name.
_NTFY_TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")
# A tag is an emoji short code (warning) or a word ntfy shows as text; a comma would split it, and
# the bounds keep the tags a small part of ntfy's 8192-byte request.
_NTFY_TAG = re.compile(r"[A-Za-z0-9_+-]{1,64}")
_NTFY_TAGS_MAX = 5
# A token goes into an HTTP header: printable ASCII, no blank, or it could never be sent (and the
# error saying so would quote it).
_HEADER_TOKEN = re.compile(r"[\x21-\x7e]*")
_VERIFY_ROUNDS_MAX = 5
# getaddrinfo's answers that mean "this name does not exist"; any other failure may pass.
_NO_SUCH_NAME = frozenset(
    code for code in (getattr(socket, "EAI_NONAME", None), getattr(socket, "EAI_NODATA", None)) if code is not None
)
#: The error type a settings load carries when the resolver could not answer now.
LOOKUP_UNAVAILABLE = "lookup_unavailable"
# The validation context's list a lookup the resolver could not answer is noted in, and the one
# setting whose name is resolved, where the loader reports it.
_UNANSWERED = "unanswered"
_LOOKUP_LOC = ("repair", "speaker_service_url")
# The longest pass deadline: its field's bound, and the cap on the minimum a refusal suggests.
_PASS_DEADLINE_MAX_S = 3600
_VERIFY_AFTER_MAX_S = 600
# A clock repair pastes an NTP server into a command line on the speaker, and the ssh user reaches
# this host's ssh command line as user@address, so this is the injection guard: letters, digits,
# '.' and '-' only, starting with a letter or digit (a leading '-' would be read as an option), at
# most 253 characters.
_SHELL_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", re.ASCII)
# _SHELL_SAFE_NAME in words, for every refusal that names it, so no message can state another rule.
_SHELL_SAFE_NAME_RULE = "letters, digits, '.' and '-', starting with a letter or digit, at most 253 characters"


class Timeouts(BaseModel, frozen=True, extra="forbid"):
    """Every external call is bounded; these are the bounds.

    The ``*_s`` values are httpx timeouts: each bounds ONE connect or read and restarts on every
    byte, so a peer trickling bytes just inside one is never stopped by it. The ``*_budget_s``
    values are the overall deadlines that stop such a peer: one speaker's whole read, one service
    call, one stream probe (redirects and playlist included). They bound connecting (to every
    address a name resolves to, together), sending, the response headers and the body. A name
    lookup takes no timeout and is not interrupted, but its time counts against the budget.

    ``email_budget_s`` bounds one email notification the same way: every SMTP host and every
    recipient together. The ``[email]`` section's ``timeout`` bounds one SMTP step only, so a
    relay that answers each command just inside it would otherwise hold a delivery for minutes.

    ``stream_max_redirects`` is how many redirects one stream probe follows before the station
    counts as dead: stations move their endpoints once or twice, a longer chain is a loop or a trap,
    and every hop spends the same ``stream_budget_s``. ``service_max_bytes`` is the largest body one
    AfterTouch service call may return (the device list is about 7 KB per speaker); a larger body
    fails the call, so the service counts as down.
    """

    speaker_s: float = Field(default=8.0, gt=0, le=120)
    service_s: float = Field(default=15.0, gt=0, le=300)
    stream_s: float = Field(default=10.0, gt=0, le=120)
    speaker_budget_s: float = Field(default=30.0, gt=0, le=600)
    service_call_budget_s: float = Field(default=30.0, gt=0, le=600)
    stream_budget_s: float = Field(default=15.0, gt=0, le=120)
    email_budget_s: float = Field(default=60.0, gt=0, le=600)
    stream_max_bytes: int = Field(default=4096, ge=512, le=1_048_576)
    max_parallel: int = Field(default=8, ge=1, le=64)
    stream_max_redirects: int = Field(default=5, ge=0, le=20)
    service_max_bytes: int = Field(default=4_194_304, ge=65_536, le=67_108_864)


class AdminCredentials(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=True):
    """Management API credentials, only needed to read the service version when the admin area
    is gated. Set the password through the environment or a 0600 file, never on a command line."""

    username: str = ""
    password: SecretStr = SecretStr("")

    @field_validator("username", mode="before")
    @classmethod
    def _username_text(cls, value: object) -> object:
        return text_only(value)

    @field_validator("password", mode="before")
    @classmethod
    def _password_text(cls, value: object) -> object:
        return text_only(value)

    def basic_auth(self) -> tuple[str, str] | None:
        """The pair to send, or None when no username is configured."""
        return (self.username, self.password.get_secret_value()) if self.username else None


class Intervals(BaseModel, frozen=True, extra="forbid"):
    """How often the watchdog looks, and how long one look may take.

    A pass that outlives ``pass_deadline_s`` ends the process (plan decision 8), so the deadline
    must end inside the pass interval, and so must the deadline plus the notifiers' budgets that
    a pass with a message gets on top, and the heartbeat's timeout a pass that pings gets on top
    of those (checked by :class:`WatchdogSettings`, which sees them); stations are probed no more
    often than the site is read.

    ``stale_after_site_intervals``: ``self-check`` reports the last completed pass as stale once it
    is older than this many site intervals; at least 2, since a pass starts one interval after the
    last one started and a pass that starts on time and runs a second must not count as late.
    ``lock_wait_margin_s``: added to a holder's pass deadline to bound a wait for the state lock; a
    holder bounded by the same deadline has let go by then unless it is stuck past it, and the
    least, 5 s, is the bound of a spent deadline's traceback dump before it exits.
    """

    site_pass_s: int = Field(default=600, ge=60, le=86_400)
    station_pass_s: int = Field(default=86_400, ge=60, le=7 * 86_400)
    pass_deadline_s: int = Field(default=300, ge=30, le=_PASS_DEADLINE_MAX_S)
    stale_after_site_intervals: int = Field(default=2, ge=2, le=1000)
    lock_wait_margin_s: int = Field(default=30, ge=5, le=600)

    @field_validator("station_pass_s")
    @classmethod
    def _not_more_often_than_the_site(cls, value: int, info: ValidationInfo) -> int:
        site = info.data.get("site_pass_s")
        if site is not None and value < site:
            raise ValueError(f"must not be shorter than site_pass_s ({site})")
        return value

    @field_validator("pass_deadline_s")
    @classmethod
    def _inside_the_pass(cls, value: int, info: ValidationInfo) -> int:
        site = info.data.get("site_pass_s")
        if site is not None and value >= site:
            raise ValueError(f"must be shorter than site_pass_s ({site}), or passes would overlap")
        return value


class Thresholds(BaseModel, frozen=True, extra="forbid"):
    """Consecutive finding passes that make each kind's alert due; one setting per kind.

    Plan decision 12: ``unreachable`` 18 is measured (it clears a sleeping WiFi speaker by one
    pass); the rest are provisional until checkpoint C2. Keys are the kinds' names with ``_`` for
    ``-``, so each can be set from the environment. ``notifier_failing`` counts failed deliveries in
    a row, not passes (decision 9). ``registry_foreign`` is 2, provisional like the rest: the
    registry is a stored setting, and decision 12's principle would give it 1 like ``unregistered``
    since a stored fact does not flap on its own; 2 only guards against one pass that hears fewer
    speakers than usual, and a pass that hears none judges the registry only when it names
    ``service_url`` and holds the key otherwise (:func:`~..domain.classify.registry_judged`), so the
    guard 2 buys is narrower than it looks. The owner settles the value at checkpoint C2.
    ``registry_entry_missing`` is 2 like ``registry_foreign``: both judge one registry body, so one
    odd reading does not alert either. ``registry_unreadable`` is 3 like ``service_down``: the
    service restarts nightly, and one unreadable reading after a restart must not alert.
    ``no_speakers`` is 3 like ``service_down``: the service failing at its job, where one empty list
    after an AfterTouch restart must not alert. ``wifi_link`` counts lost MINUTES of the last hour, not
    passes, and is judged only while ``[watchdog.wifi] enabled`` is on (:mod:`~..domain.wifi_link`).
    """

    short: int = Field(default=1, ge=1, le=1000)
    account_short: int = Field(default=1, ge=1, le=1000)
    disagrees: int = Field(default=2, ge=1, le=1000)
    wedged: int = Field(default=2, ge=1, le=1000)
    unreachable: int = Field(default=18, ge=1, le=1000)
    fell_off: int = Field(default=2, ge=1, le=1000)
    clock_reset: int = Field(default=2, ge=1, le=1000)
    station_dead: int = Field(default=2, ge=1, le=1000)
    service_down: int = Field(default=3, ge=1, le=1000)
    device_entry_unreadable: int = Field(default=1, ge=1, le=1000)
    notifier_failing: int = Field(default=3, ge=1, le=1000)
    registry_foreign: int = Field(default=2, ge=1, le=1000)
    registry_entry_missing: int = Field(default=2, ge=1, le=1000)
    registry_unreadable: int = Field(default=3, ge=1, le=1000)
    no_speakers: int = Field(default=3, ge=1, le=1000)
    wifi_link: int = Field(default=20, ge=1, le=59)

    def by_kind(self) -> dict[FindingKind, int]:
        """Each kind's threshold, keyed by the kind; a kind that never alerts gets a fixed one."""
        return {
            kind: getattr(self, kind.value.replace("-", "_")) if kind.alerts else _NEVER_ALERTS_THRESHOLD
            for kind in FindingKind
        }


class AlertSettings(BaseModel, frozen=True, extra="forbid"):
    """How alerts are paced, and how their messages name the site and its times.

    ``failing_passes_reported_at``: after this many passes in a row that raise (the watchdog itself
    in trouble), ONE message names the latest error. ``account_ending_chars``: the fewest last
    characters of an account id shown in a message's group labels, a changed account binding and
    ``accept``'s output; more when the accounts shown together end alike. ``unreachable_scope``:
    ``speaker`` keeps one ``unreachable`` streak, alert and cooldown per speaker; ``site`` keeps one
    for the whole site, grown by every pass with at least one speaker unreachable.
    """

    cooldown_s: int = Field(default=6 * 3600, ge=0, le=7 * 86_400)
    confirm_hold_s: int = Field(default=300, ge=0, le=3600)
    unreachable_scope: UnreachableScope = UnreachableScope.SPEAKER
    min_interval_s: int = Field(default=3600, ge=0, le=86_400)
    failing_passes_reported_at: int = Field(default=3, ge=1, le=1000)
    account_ending_chars: int = Field(default=ACCOUNT_ENDING_CHARS, ge=1, le=32)
    # An environment variable, an unquoted .env value, or --set hands over 4711 as a number.
    site: str = ""
    timezone: str = ""

    @field_validator("site", mode="before")
    @classmethod
    def _site_text(cls, value: object) -> object:
        return text_only(value)

    @field_validator("site")
    @classmethod
    def _one_line(cls, value: str) -> str:
        cleaned = value.strip()
        if strip_control_characters(cleaned) != cleaned:
            raise ValueError("must be one line without control characters or invisible formatting characters")
        if len(cleaned) > _SITE_NAME_LIMIT:
            raise ValueError(f"must be at most {_SITE_NAME_LIMIT} characters")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def _iana_zone(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned:
            _zone(cleaned)
        return cleaned

    def zone(self) -> tzinfo | None:
        """The zone message times are shown in; ``None`` for the host's own."""
        return _zone(self.timezone) if self.timezone else None

    def site_name(self) -> str:
        """The site's name in every message subject; this host's name when none is set."""
        return self.site or socket.gethostname()


def _names_start_message(data: object) -> bool:
    return isinstance(data, dict) and "start_message" in cast("dict[str, object]", data)


class HeartbeatSettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=True):
    """C1 decision 2: say on start how long the watchdog was not running, and optionally ping a
    dead-man service after every pass whose message, if it had one, was delivered (plan decisions
    8 and 9: delivered means at least one notifier took it)."""

    # Named secret_* so every config display redacts it: the URL usually carries a token.
    secret_url: SecretStr = SecretStr("")
    timeout_s: float = Field(default=10.0, gt=0, le=60)

    @model_validator(mode="before")
    @classmethod
    def _start_message_moved(cls, data: object) -> object:
        # The start message is a message like the others now; a bare "extra input" would not say where it went.
        if _names_start_message(data):
            raise ValueError(
                "start_message has moved: set start in [watchdog.messages.email] and [watchdog.messages.ntfy] instead"
            )
        return data

    @field_validator("secret_url")
    @classmethod
    def _http_url(cls, value: SecretStr) -> SecretStr:
        url = value.get_secret_value().strip()
        if url:
            _check_http_url(url)
        return SecretStr(url)

    @property
    def enabled(self) -> bool:
        """A URL is set, so every delivered pass pings it."""
        return bool(self.secret_url.get_secret_value())


_YES_OR_NO = TypeAdapter(bool)


def _level(value: object) -> object:
    # A site's file, .env line or environment variable may hold a yes or no in any spelling a bool
    # setting takes; pydantic's own parser says which those are. "on_error" is none of them.
    said = value.strip().lower() if isinstance(value, str) else value
    try:
        return MessageLevel.ALWAYS if _YES_OR_NO.validate_python(said) else MessageLevel.NEVER
    except ValidationError:
        return said


#: ``always``, ``on_error`` or ``never``; a yes or no in any spelling stands for the first or the last.
_Level = Annotated[MessageLevel, BeforeValidator(_level)]


class MessageSwitchSettings(BaseModel, frozen=True, extra="forbid"):
    """When one notifier is sent each message; only on an error by default."""

    start: _Level = MessageLevel.ON_ERROR
    corrupt_state: _Level = MessageLevel.ON_ERROR
    alerts: _Level = MessageLevel.ON_ERROR
    recoveries: _Level = MessageLevel.ON_ERROR
    first_pass_summary: _Level = MessageLevel.ON_ERROR
    failing_passes: _Level = MessageLevel.ON_ERROR
    passes_complete_again: _Level = MessageLevel.ON_ERROR
    repairs: _Level = MessageLevel.ON_ERROR
    wifi_report: _Level = MessageLevel.ON_ERROR
    muted_kinds: tuple[FindingKind, ...] = ()

    @field_validator("muted_kinds")
    @classmethod
    def _alerting_kinds_only(cls, value: tuple[FindingKind, ...]) -> tuple[FindingKind, ...]:
        # FindingKind.alerts is the one statement of which kinds ever alert.
        silent = [kind.value for kind in value if not kind.alerts]
        if silent:
            raise ValueError(f"{', '.join(silent)} never alert, so there is nothing to mute")
        return value

    def switches(self, *, repair_on: bool, wifi_on: bool) -> NotifierSwitches:
        """These settings as the domain's switches.

        Args:
            repair_on: A repair is switched on for any repairable kind (:attr:`RepairSettings.reports_clocks`,
                :attr:`RepairSettings.repairs_accounts` or :attr:`RepairSettings.repairs_wedges`), so
                the ``repairs`` switch counts toward whether this notifier is silent.
            wifi_on: The Wi-Fi speakers are sampled, so the ``wifi_report`` switch counts the same way.
        """
        levels = {
            MessagePart.START: self.start,
            MessagePart.CORRUPT_STATE: self.corrupt_state,
            MessagePart.ALERTS: self.alerts,
            MessagePart.RECOVERIES: self.recoveries,
            MessagePart.BASELINE_SUMMARY: self.first_pass_summary,
            MessagePart.FAILING_PASSES: self.failing_passes,
            MessagePart.PASSES_COMPLETE_AGAIN: self.passes_complete_again,
            MessagePart.REPAIRS: self.repairs,
            MessagePart.WIFI_REPORT: self.wifi_report,
        }
        return NotifierSwitches.at_levels(
            levels,
            muted_kinds=frozenset(self.muted_kinds),
            repair_on=repair_on,
            wifi_on=wifi_on,
        )


class NtfyMessageSwitchSettings(MessageSwitchSettings, frozen=True, extra="forbid"):
    """ntfy's switches: as email's, but without the daily Wi-Fi report, which is too long for a phone's push."""

    wifi_report: _Level = MessageLevel.NEVER


class MessagesSettings(BaseModel, frozen=True, extra="forbid"):
    """The language of every message, the message levels, one table per notifier, and what counts as an outage.

    ``updates`` is for the script that updates the watchdog at a site, if there is one: the watchdog
    sends no such message itself, and ``config`` is how the script reads the level.
    """

    language: Language = Language.EN
    start_outage_s: int = Field(default=3600, ge=60, le=604_800)
    updates: _Level = MessageLevel.ON_ERROR
    email: MessageSwitchSettings = Field(default_factory=MessageSwitchSettings)
    ntfy: NtfyMessageSwitchSettings = Field(default_factory=NtfyMessageSwitchSettings)


class NtfySettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=True):
    """The ntfy notifier: published as JSON to ``server``'s root, on ``topic``; off while the topic
    is empty. A public server's topic is readable by anyone who guesses it, so messages show an
    account only by its last characters (decision 13).

    ``urgent_priority`` and ``urgent_tags`` go with an alert or another urgent message (4 "high"
    makes a phone sound), ``default_priority`` and ``default_tags`` with every other one; an emoji
    short code as a tag shows as that emoji in front of the title.
    """

    server: str = "https://ntfy.sh"
    # An environment variable, an unquoted .env value, or --set hands over a numeric topic as a
    # number.
    topic: str = ""
    # Named token, a stem every config display redacts; sent as "Authorization: Bearer".
    token: SecretStr = SecretStr("")
    timeout_s: float = Field(default=10.0, gt=0, le=60)
    urgent_priority: int = Field(default=4, ge=1, le=5)
    default_priority: int = Field(default=3, ge=1, le=5)
    urgent_tags: tuple[str, ...] = ("warning",)
    default_tags: tuple[str, ...] = ("information_source",)

    @field_validator("urgent_tags", "default_tags")
    @classmethod
    def _ntfy_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > _NTFY_TAGS_MAX or not all(_NTFY_TAG.fullmatch(tag) for tag in value):
            raise ValueError(
                f"must be at most {_NTFY_TAGS_MAX} tags, each 1..64 characters of A-Z, a-z, 0-9, '_', '+' and '-'"
            )
        return value

    @field_validator("server")
    @classmethod
    def _http_url_without_credentials(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        # pydantic and the HTTP client read "\" as "/", urllib reads it as text, so a backslash
        # makes them place the host, the user and the path apart; a server root needs none.
        if "\\" in cleaned:
            raise ValueError("must not contain a backslash: write '/' between host and path")
        _check_http_url(cleaned)
        # Without a backslash urllib's netloc ends where the client's authority ends, so both
        # read the same userinfo; urllib also refuses an empty one ("http://@host") that pydantic
        # reads as none.
        split = urlsplit(cleaned)
        if split.username is not None or split.password is not None:
            raise ValueError("must not carry credentials: set watchdog.ntfy.token instead")
        # ntfy's ?auth= form puts the credential in the query, and a fragment has no place in a
        # server root the publish appends "/" to; either would also be shown and logged as is.
        if "?" in cleaned or "#" in cleaned:
            raise ValueError("must not carry a query or a fragment: set watchdog.ntfy.token for a credential")
        return cleaned

    @field_validator("topic", mode="before")
    @classmethod
    def _topic_text(cls, value: object) -> object:
        return text_only(value)

    @field_validator("topic")
    @classmethod
    def _ntfy_topic(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and not _NTFY_TOPIC.fullmatch(cleaned):
            raise ValueError("must be 1 to 64 characters of A-Z, a-z, 0-9, '-' and '_', as ntfy requires")
        return cleaned

    @field_validator("token", mode="before")
    @classmethod
    def _token_text(cls, value: object) -> object:
        return text_only(value)

    @field_validator("token")
    @classmethod
    def _header_value(cls, value: SecretStr) -> SecretStr:
        token = value.get_secret_value().strip()
        if not _HEADER_TOKEN.fullmatch(token):
            raise ValueError("must be printable ASCII without blanks: it is sent in an HTTP header")
        return SecretStr(token)

    @property
    def enabled(self) -> bool:
        """A topic is set, so messages are published to it."""
        return bool(self.topic)


#: The rule ``[watchdog.ssh] binary`` is refused by, word for word as its validator applies it.
_SSH_BINARY_RULE = "must name a program: not empty, and without control characters (NUL included)"
_SSH_BINARY_RELATIVE = (
    "must be a program name found on PATH or an absolute path, not a relative path: self-check and serve "
    "may start in different directories, so the two would run different programs"
)
#: The keys ``[watchdog.ssh]`` took over from ``[watchdog.repair.clock]``, with their new names.
_MOVED_TO_SSH = MappingProxyType({"ssh_user": "user", "ssh_binary": "binary"})


def _moved_to_ssh(data: object) -> list[str]:
    if not isinstance(data, dict):
        return []
    keys = cast("dict[str, object]", data)
    return [
        f"{old} has moved: set {new} in [watchdog.ssh] instead" for old, new in _MOVED_TO_SSH.items() if old in keys
    ]


class SshSettings(BaseModel, frozen=True, extra="forbid"):
    """How the watchdog logs in to a speaker over ssh: as which user, with which client program.

    Every ssh the watchdog runs reads these, so they have one home. ``user`` reaches ssh's command
    line as ``user@address``, so it must be a plain user name: letters, digits, '.' and '-',
    starting with a letter or digit (ssh would read a leading '-' as an option), at most 253
    characters. ``binary`` is a program name found on ``PATH``,
    or an absolute path; ``self-check`` looks it up while something that runs ssh is live. It is
    refused when empty or holding a control character: ``execve`` cannot take a NUL in a path, and
    a call that could not start ssh must fail as one, not raise. A relative path (a ``/`` not at
    the start) is refused too: ``self-check`` would judge it from the directory it runs in, and
    ``serve`` under systemd starts in ``/``. Only ``/`` counts as a separator, as ssh's own
    ``ssh-keygen`` is found beside it (:func:`~..speaker.ssh.keygen_beside`).
    """

    user: str = "root"
    binary: str = "ssh"

    @field_validator("user")
    @classmethod
    def _plain_user_name(cls, value: str) -> str:
        if not _SHELL_SAFE_NAME.fullmatch(value):
            raise ValueError(f"must be a user name of {_SHELL_SAFE_NAME_RULE}: it is passed to ssh")
        return value

    @field_validator("binary")
    @classmethod
    def _program_name(cls, value: str) -> str:
        if not value or any(is_control_character(character) for character in value):
            raise ValueError(_SSH_BINARY_RULE)
        if "/" in value and not value.startswith("/"):
            raise ValueError(_SSH_BINARY_RELATIVE)
        return value


_RADIO_ADDRESS = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
#: The longest access point name a report shows, and the most radios a site names.
_ACCESS_POINT_NAME_MOST = 32
_ACCESS_POINTS_MOST = 256


class WifiSettings(BaseModel, frozen=True, extra="forbid"):
    """Whether ``serve`` samples the Wi-Fi speakers' link, and how: ``[watchdog.wifi]``.

    Nothing samples while ``enabled`` is false; every value is checked all the same, so switching
    it on at a site never meets a refusal the shipped file hid. One speaker's probe is a TCP
    connect bounded by ``tcp_timeout_s`` and one ssh call bounded by ``ssh_timeout_s``, so their
    sum is its worst case: it must be shorter than ``sample_interval_s``, or a round of one speaker
    could never fit its interval. While sampling is on it must not exceed the pass deadline either
    (checked by :class:`WatchdogSettings`, which sees the deadline). ``sample_interval_s`` divides
    3600, so the grid and the hourly cells line up. ``exclude`` holds speaker names or device ids
    never sampled, each kept without surrounding blanks; a blank entry, or one holding a control
    or invisible formatting character, is refused by its position (its text may not print safely).
    The whole list is held, one string per entry, as the configuration writes it.

    ``report_at`` and ``report_days`` say when the daily report is owed and how many complete local
    days it covers. While sampling is on, ``report_days`` must be below ``retention_days``: retention
    counts back from now and the report from the last midnight, so with the two equal the oldest day
    would already have lost its first hours. ``good_dbm``, ``fair_dbm`` and ``weak_dbm`` are the
    weakest reading of each level (a weaker one is "very weak"), refused unless they fall in that
    order. ``report_unknown_minutes`` is how much of a day may be unknown before that is its trouble; it
    starts where the report begins to name those minutes and ends at half a day, past which a day is
    always in trouble. ``link_back_minutes`` is how many minutes in a row must be good before a
    ``wifi-link`` finding ends. ``access_points`` names an access point by its radio address (the BSSID, six hex pairs);
    a name written there wins over the one from the name service, which ``access_point_dns`` turns off.

    Examples:
        >>> WifiSettings().enabled, WifiSettings().sample_interval_s
        (False, 60)
        >>> WifiSettings(exclude=(" Speaker 1 ",)).exclude
        ('Speaker 1',)
        >>> WifiSettings(access_points={"00-00-5E-00-53-1C": "hall"}).access_points
        {'00:00:5e:00:53:1c': 'hall'}
    """

    enabled: bool = False
    exclude: tuple[str, ...] = ()
    sample_interval_s: int = Field(default=60, ge=30, le=HOUR_S)
    tcp_timeout_s: float = Field(default=3.0, gt=0, le=30)
    ssh_timeout_s: int = Field(default=30, ge=5, le=120)
    max_parallel: int = Field(default=8, ge=1, le=64)
    retention_days: int = Field(default=35, ge=1, le=365)
    report_at: str = "07:00"
    report_days: int = Field(default=7, ge=1, le=14)
    good_dbm: int = Field(default=-65, ge=-110, le=0)
    fair_dbm: int = Field(default=-70, ge=-110, le=0)
    weak_dbm: int = Field(default=-76, ge=-110, le=0)
    link_back_minutes: int = Field(default=10, ge=1, le=59)
    report_unknown_minutes: int = Field(default=UNKNOWN_TROUBLE_MIN, ge=LONG_UNKNOWN_MIN, le=720)
    access_point_dns: bool = True
    access_points: dict[str, str] = Field(default_factory=dict, max_length=_ACCESS_POINTS_MOST)

    @field_validator("exclude")
    @classmethod
    def _named_entries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(entry.strip() for entry in value)
        for position, entry in enumerate(cleaned, start=1):
            if not entry:
                raise ValueError(f"entry {position} is blank; remove it")
            # The position, never the text: a refused entry is what may not print safely.
            if any(is_control_character(character) for character in entry):
                raise ValueError(f"entry {position} holds a control character or an invisible formatting character")
        return cleaned

    @field_validator("report_at")
    @classmethod
    def _a_time_of_day(cls, value: str) -> str:
        if not is_time_of_day(value):
            raise ValueError('must be a time of day as "HH:MM", 00:00 to 23:59')
        return value

    @field_validator("access_points")
    @classmethod
    def _named_radios(cls, value: dict[str, str]) -> dict[str, str]:
        named: dict[str, str] = {}
        for position, (address, name) in enumerate(value.items(), start=1):
            # The position, never the text: a refused entry is what may not print safely.
            radio, shown = address.strip().lower().replace("-", ":"), name.strip()
            if _RADIO_ADDRESS.fullmatch(radio) is None:
                raise ValueError(f"entry {position}: its key must be a radio address of six hex pairs")
            if radio in named:
                raise ValueError(f"entry {position} names a radio address an entry before it names already")
            if not 1 <= len(shown) <= _ACCESS_POINT_NAME_MOST or any(is_control_character(c) for c in shown):
                raise ValueError(
                    f"entry {position}: its name must have 1 to {_ACCESS_POINT_NAME_MOST} characters, none of them "
                    "a control or invisible formatting character"
                )
            named[radio] = shown
        return named

    @field_validator("sample_interval_s")
    @classmethod
    def _divides_the_hour(cls, value: int) -> int:
        if HOUR_S % value:
            raise ValueError(f"must divide {HOUR_S}, so the sampling grid and the hourly cells line up")
        return value

    @model_validator(mode="after")
    def _one_probe_fits_one_interval(self) -> WifiSettings:
        if self.tcp_timeout_s + self.ssh_timeout_s >= self.sample_interval_s:
            raise ValueError(
                f"tcp_timeout_s ({self.tcp_timeout_s:g}) plus ssh_timeout_s ({self.ssh_timeout_s}) must be shorter "
                f"than sample_interval_s ({self.sample_interval_s}): one speaker's probe must fit in one interval"
            )
        return self

    @model_validator(mode="after")
    def _levels_fall_in_order(self) -> WifiSettings:
        if not self.good_dbm > self.fair_dbm > self.weak_dbm:
            raise ValueError(
                f"good_dbm ({self.good_dbm}), fair_dbm ({self.fair_dbm}) and weak_dbm ({self.weak_dbm}) must fall in "
                "that order: each level's limit is weaker than the one before it"
            )
        return self

    @model_validator(mode="after")
    def _report_days_are_kept(self) -> WifiSettings:
        if self.enabled and self.report_days >= self.retention_days:
            raise ValueError(
                f"report_days ({self.report_days}) must be below retention_days ({self.retention_days}): the report "
                "counts whole days back from midnight, retention from now, so the oldest day would be cut"
            )
        return self

    @property
    def probe_s(self) -> float:
        """One speaker's worst case: the TCP connect's bound plus the ssh call's.

        Examples:
            >>> WifiSettings().probe_s
            33.0
        """
        return self.tcp_timeout_s + self.ssh_timeout_s


class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
    """How a ``clock-reset`` repair reaches a speaker: ntpd over ssh, as ``[watchdog.ssh]`` logs in.

    ``ntp_servers`` and ``fallback_server`` end up in a command line on the speaker, so each must be
    an IP address (no IPv6 zone, whose text is free) or a plain host name; nothing else reaches a shell.
    The servers are tried first, in order, before this host's default gateway and
    ``fallback_server``. ``fallback_server`` is checked like them; empty means no last source, which
    needs at least one entry in ``ntp_servers``: the gateway is looked up at repair time and may be
    absent, and a repair with nothing to try would have no source at all.

    ``dry_run`` holds the clock repair dry even while ``[watchdog.repair] dry_run`` is false: a
    clock is set only when neither says dry run. It defaults to false, so the master switch alone
    still makes the clock repair live, as it did before each kind had its own switch.

    The ssh user and program are ``[watchdog.ssh]``'s (:class:`SshSettings`): a table that still
    names ``ssh_user`` or ``ssh_binary`` is refused with a message naming where each went.
    """

    dry_run: bool = False
    ntp_servers: tuple[str, ...] = ()
    # Declared after ntp_servers, which its validator reads.
    fallback_server: str = "pool.ntp.org"
    ssh_timeout_s: int = Field(default=30, ge=5, le=120)

    @model_validator(mode="before")
    @classmethod
    def _ssh_settings_moved(cls, data: object) -> object:
        # A bare "extra input" would not say where the two keys went.
        moved = _moved_to_ssh(data)
        if moved:
            raise ValueError("; ".join(moved))
        return data

    @field_validator("ntp_servers")
    @classmethod
    def _addresses_or_host_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for number, server in enumerate(value, start=1):
            if not _shell_safe_host(server):
                raise ValueError(
                    f"entry {number} must be an IP address (no IPv6 zone) or a host name of {_SHELL_SAFE_NAME_RULE}: "
                    "it is passed to a shell on the speaker"
                )
        return value

    @field_validator("fallback_server")
    @classmethod
    def _a_last_source_or_servers_before_it(cls, value: str, info: ValidationInfo) -> str:
        if value and not _shell_safe_host(value):
            raise ValueError(
                f"must be empty, an IP address (no IPv6 zone) or a host name of {_SHELL_SAFE_NAME_RULE}: it is "
                "passed to a shell on the speaker"
            )
        # A refused ntp_servers is absent here and a refusal already.
        if not value and info.data.get("ntp_servers") == ():
            raise ValueError(
                "is empty while repair.clock.ntp_servers is empty too: the default gateway is found only at repair "
                "time and may be absent, leaving no time server to try; list the gateway (or another server) in "
                "repair.clock.ntp_servers explicitly, or set a fallback_server"
            )
        return value


def _shell_safe_host(server: str) -> bool:
    try:
        address = ip_address(server)
    except ValueError:
        return _SHELL_SAFE_NAME.fullmatch(server) is not None
    # ipaddress takes any text after '%' as an IPv6 zone, ';' and blanks included.
    return not (isinstance(address, IPv6Address) and address.scope_id is not None)


def _repairs_accounts(*, enabled: bool, kinds: tuple[FindingKind, ...]) -> bool:
    """Repair is enabled with ``account-short`` in ``kinds``: the one statement of that rule.

    :attr:`RepairSettings.repairs_accounts` reads it, and so does the ``speaker_service_url``
    validator, which runs before the model exists.

    Examples:
        >>> _repairs_accounts(enabled=True, kinds=(FindingKind.CLOCK_RESET,))
        False
    """
    return enabled and FindingKind.ACCOUNT_SHORT in kinds


class ServiceManagerSettings(BaseModel, frozen=True, extra="forbid"):
    """How the service manager runs ``serve``: the unit ``install-service`` writes, and the stop
    timeout the Compose example derives the same way.

    ``restart_sec_s`` is long enough not to hammer a mail relay or an ntfy server that refused the
    start message (exit 75), short enough that a host whose network came up late is watched soon.
    ``stop_margin_s`` is added to the longest stop of ``serve`` for ``TimeoutStopSec``: a name
    lookup no budget interrupts (the glibc resolver gives up after 5 s x 2 tries x up to 3 name
    servers = 30 s), the deadline's traceback dump (5 s) and the interpreter's exit; hence at
    least 35.
    ``command_timeout_s`` bounds each ``systemctl`` and ``systemd-run`` call ``install-service``
    makes, the restart with the unit's ``TimeoutStopSec`` on top (it waits for the old ``serve``
    to stop, which systemd lets take that long); the ``self-check`` it runs in the unit's sandbox
    is given 10 s less as its ``RuntimeMaxSec=``, so no check outlives the call that started it.
    At least 90: that check resolves ``repair.speaker_service_url`` within
    ``repair.resolve_budget_s`` (up to 60 s) before it reports. The clock repair's ``ip`` and
    ``ssh`` calls keep their own bounds.
    """

    restart_sec_s: int = Field(default=60, ge=1, le=3600)
    stop_margin_s: int = Field(default=60, ge=35, le=600)
    command_timeout_s: int = Field(default=120, ge=90, le=3600)


class AccountRepairSettings(BaseModel, frozen=True, extra="forbid"):
    """How an ``account-short`` repair runs: its own dry run beside the master switch.

    ``dry_run`` defaults to true, so a config whose ``[watchdog.repair] dry_run`` is false still
    runs the account repair dry: it writes to the service account-wide, and going live is said
    for it on its own. The service is written only when neither ``dry_run`` says dry run.
    """

    dry_run: bool = True


class WedgedRepairSettings(BaseModel, frozen=True, extra="forbid"):
    """How a ``wedged`` repair runs: its own dry run beside the master switch, and its settle.

    ``dry_run`` defaults to true, so a config whose ``[watchdog.repair] dry_run`` is false still
    runs the wedge repair dry: POWER is a toggle, and going live is said for it on its own. A key
    is pressed only when neither ``dry_run`` says dry run. ``settle_s`` is waited between the two
    reads before the press and again between the press and the read after it.

    ``serve`` looks at every speaker each ``look_every_s`` between its passes, and presses one that
    read wedged for ``press_after_s`` without a break. The wait covers at least one interval, so
    no speaker is pressed on a single look.

    Raises:
        ValidationError: ``press_after_s`` is below ``look_every_s``.
    """

    dry_run: bool = True
    settle_s: int = Field(default=5, ge=1, le=60)
    look_every_s: int = Field(default=60, ge=30, le=300)
    press_after_s: int = Field(default=180, ge=60, le=3600)

    @model_validator(mode="after")
    def _waits_for_a_second_look(self) -> WedgedRepairSettings:
        if self.press_after_s < self.look_every_s:
            raise ValueError(
                f"repair.wedged.press_after_s ({self.press_after_s} s) must be at least "
                f"repair.wedged.look_every_s ({self.look_every_s} s): one look alone never presses a speaker"
            )
        return self


class ShortRepairSettings(BaseModel, frozen=True, extra="forbid"):
    """How a ``short`` repair runs: its own dry run beside the master switch.

    ``dry_run`` defaults to true, so a config whose ``[watchdog.repair] dry_run`` is false still
    runs the short repair dry: it writes to a speaker's own preset buttons, and going live is said
    for it on its own. A button is stored only when neither ``dry_run`` says dry run.
    """

    dry_run: bool = True


class RepairSettings(BaseModel, frozen=True, extra="forbid"):
    """Opt-in repair: off unless ``enabled``, and a dry run unless ``dry_run`` is false too.

    Only ``account-short``, ``clock-reset``, ``short`` and ``wedged`` are accepted in ``kinds``:
    ``disagrees`` is a person's choice that a wrong write would spread account-wide. ``short`` is
    stored to the speaker as ``short`` says, in the account step after ``account-short``, so it is
    accepted only beside ``account-short``. ``wedged`` is pressed POWER as ``wedged`` says, at most one speaker per
    pass and none on a pass that repairs an account. ``clock-reset`` is set over ssh as ``clock`` says, at most once per
    speaker per ``window_s``, inside ``repair_budget_s``; the account repair runs after it in the
    same pass, with what of ``repair_budget_s`` the clock repair left.

    Each kind has its own dry run beside ``dry_run``, and runs live only when neither holds it:
    ``clock.dry_run`` (default false, so ``dry_run = false`` alone makes the clock repair live) and
    ``account.dry_run`` (default true, so the account repair, which writes account-wide, needs its
    own ``dry_run = false`` as well). :attr:`repair_modes` names each listed kind's effective mode.

    ``account-short`` is accepted, and is the default. While it is listed with repair enabled (a
    dry run included), every pass keeps a view of each faulty account and repairs at most one
    account (re-read, adopt, record the speakers to judge; a dry run re-reads and adopts nothing),
    ``serve`` names its mode in the start line, and a state file that has to be
    replaced starts with automatic account repair latched off (``state-replaced``), since the
    file moved aside may have held a latch or a repair in progress. ``settle_s``,
    ``verify_after_s`` and ``quiet_s`` are that account repair's schedule: a confirmed fault waits
    until its account's readings stood unchanged for ``quiet_s``; after writing, the repair waits
    ``settle_s`` inside ``repair_budget_s``. Nothing is verified inside the repair's own pass: a
    later regular pass judges what it wrote once the repair is the last ``verify_after_s`` old
    (the minimum age, so the player's cache no longer serves the copy from before the write), and
    ``quiet_s`` must outlast that age. Only the last entry of ``verify_after_s`` is read; earlier
    entries are validated and change nothing. A speaker still not judged an hour after the repair, once a
    regular pass has looked at the repair at that age or later, is no longer waited for.

    ``speaker_service_url`` is the service as the SPEAKERS reach it, which can differ from
    ``service_url`` (a watchdog beside AfterTouch may reach it on loopback). It is required while
    repair is enabled for ``account-short`` (a clock-only repair writes nothing to the service),
    and it must name a host a speaker can follow: never
    loopback (the whole of 127.0.0.0/8 and ``::1``, so a Debian host's own name on 127.0.1.1 fails
    too), link-local, unspecified, ``localhost`` or a Bose host. A name is resolved once, at load, within a bound,
    only while repair is enabled for ``account-short`` (a dry run included), as written and the way this host
    resolves it (its DNS search list
    and ``/etc/hosts`` count). That proves what THIS host resolves, not what a speaker does; the
    registry check in account-short planning covers the speakers' side.

    ``resolve_budget_s``: how long the load waits for ``speaker_service_url``'s name to resolve
    before it counts the lookup as unanswered (exit 75). glibc waits 5 s for one try before it asks
    again (resolv.conf(5), "timeout:5"), so one lost UDP query, or a dead first name server while
    the second works, answers only after 5 s: the default 12 s covers that first try, a second one
    of the same length, and 2 s for the answer, so such a start is not an exit 75.
    """

    enabled: bool = False
    dry_run: bool = True
    kinds: tuple[FindingKind, ...] = (FindingKind.ACCOUNT_SHORT,)
    window_s: int = Field(default=6 * 3600, ge=3600, le=7 * 86_400)
    # Declared before speaker_service_url, whose validator reads it.
    resolve_budget_s: float = Field(default=12.0, gt=0, le=60)
    # Validated even when left empty: an enabled repair requires it.
    speaker_service_url: str = Field(default="", validate_default=True)
    settle_s: int = Field(default=5, ge=0, le=300)
    verify_after_s: tuple[int, ...] = (10, 70)
    quiet_s: int = Field(default=180, ge=30, le=3600)
    repair_budget_s: int = Field(default=150, ge=30, le=1800)
    account: AccountRepairSettings = Field(default_factory=AccountRepairSettings)
    clock: ClockRepairSettings = Field(default_factory=ClockRepairSettings)
    wedged: WedgedRepairSettings = Field(default_factory=WedgedRepairSettings)
    short: ShortRepairSettings = Field(default_factory=ShortRepairSettings)

    @field_validator("kinds")
    @classmethod
    def _repairable_only(cls, value: tuple[FindingKind, ...], info: ValidationInfo) -> tuple[FindingKind, ...]:
        # enabled is declared before kinds, so info.data holds it.
        if not value and info.data.get("enabled") is True:
            raise ValueError(
                "is empty while repair.enabled is true: a repair with no kind repairs nothing; list the kinds to "
                "repair, or set repair.enabled = false"
            )
        # FindingKind.repairable is the one statement of which kinds a repair may act on.
        refused = [kind.value for kind in value if not kind.repairable]
        if refused:
            raise ValueError(
                f"only account-short, clock-reset, short and wedged can be repaired, not {', '.join(refused)}: "
                "disagrees is a person's choice, and no write fixes the other kinds"
            )
        # The short repair runs in the account step, after the account repair: a copy that lost a
        # row is put right first, and without account-short that step never runs.
        if FindingKind.SHORT in value and FindingKind.ACCOUNT_SHORT not in value:
            raise ValueError(
                "short needs account-short listed too: the short repair runs in the account repair's step, after "
                "it, and stores only from an account copy that repair keeps whole"
            )
        return value

    @property
    def repairs_accounts(self) -> bool:
        """Repair is enabled with ``account-short`` in ``kinds``, a dry run included.

        Then every pass keeps its account views and repairs at most one account, live only when
        :attr:`writes_accounts`. It is the kind that writes to the service, so it requires
        ``speaker_service_url``, a confirm hold above 0 and its alert routed to a notifier; a
        listed ``short`` needs it listed, is planned against ``speaker_service_url`` too and needs
        its own alert routed.
        """
        return _repairs_accounts(enabled=self.enabled, kinds=self.kinds)

    @property
    def writes_accounts(self) -> bool:
        """A live repair is on for ``account-short``: neither ``dry_run`` nor ``account.dry_run`` holds it.

        Examples:
            >>> live = AccountRepairSettings(dry_run=False)
            >>> clock_only = (FindingKind.CLOCK_RESET,)
            >>> RepairSettings(enabled=True, dry_run=False, account=live, kinds=clock_only).writes_accounts
            False
        """
        return self.repairs_accounts and not (self.dry_run or self.account.dry_run)

    @property
    def repairs_shorts(self) -> bool:
        """Repair is on for ``short``, a dry run included: the account step may plan a store after an adopt.

        Examples:
            >>> both = (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)
            >>> RepairSettings(enabled=True, kinds=both, speaker_service_url="http://192.0.2.10").repairs_shorts
            True
            >>> RepairSettings(kinds=both).repairs_shorts
            False
        """
        return self.enabled and FindingKind.SHORT in self.kinds

    @property
    def stores_presets(self) -> bool:
        """A live repair is on for ``short``: neither ``dry_run`` nor ``short.dry_run`` holds it.

        The one case that stores a preset on a speaker's own button. ``account.dry_run`` does not
        hold it: each preset writer goes live on its own switch.

        Examples:
            >>> both = (FindingKind.ACCOUNT_SHORT, FindingKind.SHORT)
            >>> url = "http://192.0.2.10"
            >>> on = RepairSettings(enabled=True, dry_run=False, kinds=both, speaker_service_url=url)
            >>> on.model_copy(update={"short": ShortRepairSettings(dry_run=False)}).stores_presets
            True
            >>> on.stores_presets
            False
        """
        return self.repairs_shorts and not (self.dry_run or self.short.dry_run)

    @property
    def repair_modes(self) -> tuple[tuple[FindingKind, RepairMode], ...]:
        """Each kind repair acts on, in kind order, with its effective mode; none while repair is off.

        Examples:
            >>> clock_only = RepairSettings(enabled=True, kinds=(FindingKind.CLOCK_RESET,))
            >>> [(kind.value, mode.value) for kind, mode in clock_only.repair_modes]
            [('clock-reset', 'dry-run')]
            >>> RepairSettings().repair_modes
            ()
        """
        if not self.enabled:
            return ()
        live = {
            FindingKind.ACCOUNT_SHORT: self.writes_accounts,
            FindingKind.SHORT: self.stores_presets,
            FindingKind.CLOCK_RESET: self.sets_clocks,
            FindingKind.WEDGED: self.presses_power,
        }
        return tuple(
            (kind, RepairMode.LIVE if live[kind] else RepairMode.DRY_RUN)
            for kind in sorted(set(self.kinds), key=list(live).index)
        )

    @property
    def reports_clocks(self) -> bool:
        """Repair is on for ``clock-reset``, a dry run included: the case that makes clock repair reports.

        Examples:
            >>> RepairSettings(enabled=True, kinds=(FindingKind.CLOCK_RESET,)).reports_clocks
            True
            >>> RepairSettings(kinds=(FindingKind.CLOCK_RESET,)).reports_clocks
            False
        """
        return self.enabled and FindingKind.CLOCK_RESET in self.kinds

    @property
    def sets_clocks(self) -> bool:
        """A live repair is on for ``clock-reset``: neither ``dry_run`` nor ``clock.dry_run`` holds it.

        The one case that sets a speaker's clock over ssh.

        Examples:
            >>> RepairSettings(enabled=True, dry_run=False, kinds=(FindingKind.CLOCK_RESET,)).sets_clocks
            True
            >>> RepairSettings(enabled=True, kinds=(FindingKind.CLOCK_RESET,)).sets_clocks
            False
        """
        return self.reports_clocks and not (self.dry_run or self.clock.dry_run)

    @property
    def repairs_wedges(self) -> bool:
        """Repair is on for ``wedged``, a dry run included: every pass may read one wedged speaker for a press.

        Examples:
            >>> RepairSettings(enabled=True, kinds=(FindingKind.WEDGED,)).repairs_wedges
            True
            >>> RepairSettings(kinds=(FindingKind.WEDGED,)).repairs_wedges
            False
        """
        return self.enabled and FindingKind.WEDGED in self.kinds

    @property
    def presses_power(self) -> bool:
        """A live repair is on for ``wedged``: neither ``dry_run`` nor ``wedged.dry_run`` holds it.

        The one case that presses a speaker's POWER key.

        Examples:
            >>> live = WedgedRepairSettings(dry_run=False)
            >>> RepairSettings(enabled=True, dry_run=False, kinds=(FindingKind.WEDGED,), wedged=live).presses_power
            True
            >>> RepairSettings(enabled=True, dry_run=False, kinds=(FindingKind.WEDGED,)).presses_power
            False
        """
        return self.repairs_wedges and not (self.dry_run or self.wedged.dry_run)

    @field_validator("speaker_service_url")
    @classmethod
    def _a_host_the_speakers_can_follow(cls, value: str, info: ValidationInfo) -> str:
        cleaned = value.strip().rstrip("/")
        # kinds is declared before this field, so info.data holds it unless it was refused. That is a
        # refusal already, so no settings come out unchecked, and what it lists is not known here: a
        # URL is not called required for an account-short nobody listed.
        kinds = cast("tuple[FindingKind, ...]", info.data.get("kinds", ()))
        accounts = _repairs_accounts(enabled=info.data.get("enabled") is True, kinds=kinds)
        if not cleaned:
            if accounts:
                raise ValueError(
                    "is required while repair.enabled is true and repair.kinds lists account-short: the URL the "
                    "speakers reach the service at"
                )
            return cleaned
        host = _speaker_facing_origin(cleaned).host
        # The spelling is judged after the host, so a loopback written as one number is refused as
        # the loopback it is; and before any lookup, so only a value stored as judged is resolved.
        reason = _host_reason(host) or _respelled(cleaned)
        # A refused resolve_budget_s is a refusal already, so no settings come out unchecked. Only the
        # account repair reads the URL: a clock-only repair keeps a leftover one unresolved.
        if not reason and accounts and _literal_address(host) is None and "resolve_budget_s" in info.data:
            budget_s = cast("float", info.data["resolve_budget_s"])
            reason = _resolved_reason(
                host, _resolver(info, budget_s=budget_s), budget_s=budget_s, unanswered=_unanswered(info)
            )
        if reason:
            raise ValueError(reason)
        return cleaned

    @field_validator("verify_after_s")
    @classmethod
    def _rising_schedule(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if not 1 <= len(value) <= _VERIFY_ROUNDS_MAX:
            raise ValueError(f"must name 1 to {_VERIFY_ROUNDS_MAX} re-reads")
        rising = all(later > earlier for earlier, later in pairwise(value))
        if not rising or value[0] < 1 or value[-1] > _VERIFY_AFTER_MAX_S:
            raise ValueError(
                f"must rise from at least 1 s, each later than the one before, up to {_VERIFY_AFTER_MAX_S} s"
            )
        return value

    @field_validator("quiet_s")
    @classmethod
    def _outlasts_the_last_verify(cls, value: int, info: ValidationInfo) -> int:
        # The last verify_after_s is the age a repair needs before a reading judges it; a quiet
        # period no longer than that would let the next repair re-read an account the player's
        # cache has not settled yet.
        schedule = info.data.get("verify_after_s")
        if schedule and value <= schedule[-1]:
            raise ValueError(f"must be longer than the last verify_after_s ({schedule[-1]})")
        return value

    @field_validator("repair_budget_s")
    @classmethod
    def _covers_the_settle_and_the_verify(cls, value: int, info: ValidationInfo) -> int:
        # Wider than the repair phase needs (it waits only settle_s after its writes): the bound
        # also counts the minimum age before a judgement, and stays so that a deployed
        # configuration keeps loading, or keeps being refused, as it did.
        settle, schedule = info.data.get("settle_s"), info.data.get("verify_after_s")
        if settle is not None and schedule and value <= settle + schedule[-1]:
            raise ValueError(f"must be longer than settle_s ({settle}) plus the last verify_after_s ({schedule[-1]})")
        return value


class NameLookupUnavailableError(Exception):
    """The resolver could not answer now: it timed out or failed in a way that may pass.

    That says nothing about whether the name exists, so the settings treat it apart from a name
    that does not resolve: a resolver still down at boot asks for a later start, it does not
    refuse the configuration.
    """

    def __init__(self, host: str) -> None:
        super().__init__(f"{host} could not be resolved now")
        self.host = host


class SettingsTryAgainError(Exception):
    """Every check passed except a name lookup the resolver could not answer now: try again later.

    :func:`load_watchdog_settings` raises it only when nothing else is wrong, so a caller that
    finds nothing wrong on top (an unset ``service_url``) asks for a later start rather than a fix.

    Attributes:
        settings: The settings, every other check passed; NOT usable as checked, since the host
            the speakers reach was never judged.
        refusal: The unanswered lookup as a refusal of its own, reported like any other.
    """

    def __init__(self, settings: WatchdogSettings, refusal: ValidationError) -> None:
        super().__init__(exception_text(refusal))
        self.settings = settings
        self.refusal = refusal


def resolve_host(
    host: str,
    *,
    lookup: Callable[[str, None], Sequence[tuple[Any, ...]]] | None = None,
    budget_s: float,
) -> tuple[str, ...]:
    """The addresses ``host`` resolves to on this host; none when the name does not exist.

    A name lookup takes no timeout of its own, so it runs on a daemon thread that is abandoned
    after ``budget_s``.

    Args:
        host: A host name or a literal address.
        lookup: The resolver; ``None`` for ``socket.getaddrinfo``, looked up at call time.
        budget_s: How long to wait for it (``repair.resolve_budget_s``).

    Returns:
        Each address once, in the resolver's order; empty when the resolver says the name does
        not exist or is not a valid name.

    Raises:
        NameLookupUnavailableError: The lookup timed out or failed in a way that may pass (a
            resolver that cannot be reached, a server failure, a temporary error).

    Examples:
        >>> resolve_host("192.0.2.10", budget_s=12.0)
        ('192.0.2.10',)
    """
    chosen = socket.getaddrinfo if lookup is None else lookup
    outcome: list[tuple[str, ...] | OSError] = []
    worker = threading.Thread(target=lambda: outcome.append(_lookup(chosen, host)), name="resolve-host", daemon=True)
    worker.start()
    worker.join(budget_s)
    if not outcome:
        raise NameLookupUnavailableError(host)
    if isinstance(outcome[0], OSError):
        raise NameLookupUnavailableError(host) from outcome[0]
    return outcome[0]


def _lookup(lookup: Callable[[str, None], Sequence[tuple[Any, ...]]], host: str) -> tuple[str, ...] | OSError:
    try:
        infos = lookup(host, None)
    except socket.gaierror as exc:
        return () if exc.errno in _NO_SUCH_NAME else exc
    except UnicodeError:
        return ()
    except OSError as exc:
        return exc
    return tuple(dict.fromkeys(str(info[4][0]) for info in infos))


class StateSettings(BaseModel, frozen=True, extra="forbid"):
    """Where the state file lives; see :func:`state_file` for the default."""

    directory: str = ""

    @field_validator("directory")
    @classmethod
    def _absolute(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and not Path(cleaned).is_absolute():
            raise ValueError("must be an absolute path: serve and accept may run from different directories")
        return cleaned


# Inputs stay out of every error: a refused value may be a secret, and pydantic shows the outermost
# model's choice for nested fields too.
class WatchdogSettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=True):
    """Everything the watchdog needs to know about the site and how to watch it."""

    service_url: str = ""
    # /clockTime gives a UTC epoch, so a precise bound is possible; an hour ignores ordinary drift
    # and still catches the fault that matters, a box back in 2015 after a power cut (TLS then fails).
    clock_tolerance_s: int = Field(default=3600, ge=60)
    timeouts: Timeouts = Field(default_factory=Timeouts)
    admin: AdminCredentials = Field(default_factory=AdminCredentials)
    # Validated even when left at its default: the deadline is judged against the timeouts.
    intervals: Intervals = Field(default_factory=Intervals, validate_default=True)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    alerts: AlertSettings = Field(default_factory=AlertSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    ntfy: NtfySettings = Field(default_factory=NtfySettings)
    messages: MessagesSettings = Field(default_factory=MessagesSettings)
    state: StateSettings = Field(default_factory=StateSettings)
    repair: RepairSettings = Field(default_factory=RepairSettings)
    ssh: SshSettings = Field(default_factory=SshSettings)
    wifi: WifiSettings = Field(default_factory=WifiSettings)
    service_manager: ServiceManagerSettings = Field(default_factory=ServiceManagerSettings)
    api: ApiSettings = Field(default_factory=ApiSettings)

    @field_validator("service_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if cleaned:
            _check_http_url(cleaned)
        return cleaned

    @field_validator("intervals")
    @classmethod
    def _deadline_outlasts_one_slow_pass(cls, value: Intervals, info: ValidationInfo) -> Intervals:
        # A pass past its deadline ends the process (plan decision 8), so a peer trickling inside
        # its own budget must hit that budget first: the service calls before any speaker, one
        # speaker read and its stored presets, one stream probe. A larger site needs more:
        # serve_config's budget adds one wave's budget per wave of speakers or streams beyond the
        # first. The delivery has a budget of its own (_delivery_problem).
        timeouts = info.data.get("timeouts")
        if timeouts is None:
            return value
        slow = one_slow_pass_s(timeouts)
        if value.pass_deadline_s <= slow:
            raise ValueError(
                f"pass_deadline_s ({value.pass_deadline_s}) must be longer than one slow pass under the "
                f"timeouts budgets ({slow:.0f} s)"
            )
        return value

    @model_validator(mode="after")
    def _fits_the_pass_and_keeps_repair_layers(self) -> WatchdogSettings:
        # Every cross-section problem is named at once, and a value a problem suggests passes
        # every check here together, so following the messages loads.
        problems = [
            problem
            for problem in (
                _delivery_problem(self),
                *_repair_problems(self),
                _wifi_deadline_problem(self),
                _known_hosts_problem(self),
            )
            if problem
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _after_the_deadline_s(settings: WatchdogSettings) -> float:
    # serve extends a pass's deadline by the notifiers' budgets before it delivers, and by the
    # heartbeat's timeout before it pings, so a pass may work that much longer; it must still end
    # inside its interval. Email is counted whether or not it is configured (its own section
    # says); the heartbeat only when a URL is set, since nothing pings without one. The Wi-Fi
    # report is built in the same extension.
    pinged_s = settings.heartbeat.timeout_s if settings.heartbeat.enabled else 0.0
    return delivery_budget_s(settings) + pinged_s


def _latest_delivered_deadline_s(settings: WatchdogSettings) -> int:
    # The longest whole-second deadline whose delivery still ends inside the pass interval
    # (deadline plus delivery shorter than site_pass_s): the one bound both the delivery check and
    # the repair check's suggested minimum are judged by.
    return math.ceil(settings.intervals.site_pass_s - _after_the_deadline_s(settings)) - 1


def _delivery_problem(settings: WatchdogSettings) -> str:
    intervals = settings.intervals
    if intervals.pass_deadline_s <= _latest_delivered_deadline_s(settings):
        return ""
    whose, keys = (
        ("the notifiers' and the heartbeat's", "ntfy.timeout_s, timeouts.email_budget_s and heartbeat.timeout_s")
        if settings.heartbeat.enabled
        else ("the notifiers'", "ntfy.timeout_s and timeouts.email_budget_s")
    )
    if settings.wifi.enabled:
        keys = f"{keys}, and {_WIFI_REPORT_BUDGET_S:g} s to build the Wi-Fi report while wifi.enabled is on"
    return (
        f"intervals.pass_deadline_s ({intervals.pass_deadline_s}) plus {whose} budgets "
        f"({_after_the_deadline_s(settings):g} s: {keys}) must be shorter than intervals.site_pass_s "
        f"({intervals.site_pass_s})"
    )


def _repair_problems(settings: WatchdogSettings) -> list[str]:
    # The confirm hold is one of the layers that keep a repair from reverting a deliberate delete
    # still on its way to every speaker (M3 plan decision 3), so it binds only while account-short
    # is listed: a clock has no
    # deliberate change to revert. The repair phase runs inside the
    # pass deadline after the read phase, with delivery on top as before (decision 11, checkpoint
    # C2 row 9), whatever it repairs. A dry run plans and re-reads like a live run, so both bind
    # whenever repair is enabled.
    repair = settings.repair
    if not repair.enabled:
        return []
    problems: list[str] = []
    if repair.repairs_accounts and settings.alerts.confirm_hold_s == 0:
        problems.append(
            "repair.enabled needs alerts.confirm_hold_s above 0: the confirm hold is one of the layers that keep a "
            "repair from reverting a deliberate change"
        )
    if repair.repairs_wedges and settings.alerts.confirm_hold_s == 0:
        problems.append(
            "repair.enabled with wedged in repair.kinds needs alerts.confirm_hold_s above 0: POWER is a toggle, and "
            "the confirm hold keeps a speaker that is only passing through setup from being pressed"
        )
    slow = one_slow_pass_s(settings.timeouts)
    least = math.floor(slow + repair.repair_budget_s) + 1
    deadline = settings.intervals.pass_deadline_s
    if deadline < least:
        problems.append(
            f"repair.enabled needs intervals.pass_deadline_s ({deadline}) longer than one slow pass ({slow:g} s) "
            f"plus repair.repair_budget_s ({repair.repair_budget_s} s): at least {least}{_room_for(settings, least)}"
        )
    # Beside a live account repair the press is part of that check's sum (D-shared-budget), so a
    # budget too small for both is refused once, with the one figure that covers both.
    if repair.repairs_wedges and not (repair.writes_accounts or repair.stores_presets):
        problems.extend(_press_problem(settings, slow_s=slow))
    # Both live, the account step gets what the clock and wedge steps left: one check names the sum.
    if repair.writes_accounts or repair.stores_presets:
        problems.extend(_live_repairs_problem(settings, slow_s=slow))
    elif repair.sets_clocks:
        problems.extend(_one_live_speaker_problem(settings, slow_s=slow))
    elif repair.reports_clocks and not repair.repairs_wedges:
        # Beside a wedge step, the press check above counts the dry-run re-read already.
        problems.extend(_one_dry_read_problem(settings, slow_s=slow))
    return problems


def one_press_s(settings: WatchdogSettings) -> float:
    """Seconds the wedge step reserves of the repair budget: three reads, the press and both settles.

    The press is bounded like one read (``timeouts.speaker_budget_s``); a dry run reserves the
    same, so a dry run that plans nothing on a healthy site proves the live budget too.

    Examples:
        >>> one_press_s(WatchdogSettings())
        130.0
    """
    budget_s = settings.timeouts.speaker_budget_s
    return press_reserve_s(read_budget_s=budget_s, press_budget_s=budget_s, settle_s=settings.repair.wedged.settle_s)


def _press_problem(settings: WatchdogSettings, *, slow_s: float) -> list[str]:
    # A budget below one press would refuse the wedge step every pass: the repair would never press,
    # and say so only in a warning line. The clock step runs first and charges its share.
    repair = settings.repair
    clock = _clock_share(settings)
    needed_s = clock.seconds + one_press_s(settings)
    if repair.repair_budget_s >= needed_s:
        return []
    least = math.ceil(needed_s)
    reads_s = 4 * settings.timeouts.speaker_budget_s
    return [
        f"repair.enabled with wedged in repair.kinds needs repair.repair_budget_s ({repair.repair_budget_s} s) to "
        f"cover one press: three reads and the press (4 x timeouts.speaker_budget_s, {reads_s:g} s) and two "
        f"settles (2 x repair.wedged.settle_s, {2 * repair.wedged.settle_s} s){clock.said}: "
        f"at least {least}{_deadline_hint(settings, slow_s=slow_s, least=least)}"
    ]


#: What makes the clock repair live, as a refusal names it: the master switch, unless
#: ``repair.clock.dry_run`` holds it dry.
_LIVE_CLOCK_REPAIR = "the live clock repair (repair.dry_run and repair.clock.dry_run false)"
#: What switches Wi-Fi sampling on, as a refusal names it.
_WIFI_ON = "[watchdog.wifi] enabled"


def _one_live_speaker_s(settings: WatchdogSettings) -> float:
    # What the clock repair step reserves before it starts a speaker: the re-read, the gateway
    # lookup, one ssh call and the verify read, each at its own bound.
    reads_s = 2 * settings.timeouts.speaker_budget_s
    return reads_s + GATEWAY_TIMEOUT_S + settings.repair.clock.ssh_timeout_s


def _one_live_speaker_problem(settings: WatchdogSettings, *, slow_s: float) -> list[str]:
    # A budget below one live speaker would stop the step before every speaker, every pass: the
    # live repair would never set a clock, and say so only in a warning line.
    repair = settings.repair
    needed_s = _one_live_speaker_s(settings)
    if repair.repair_budget_s >= needed_s:
        return []
    least = math.ceil(needed_s)
    reads_s = 2 * settings.timeouts.speaker_budget_s
    return [
        f"{_LIVE_CLOCK_REPAIR} needs repair.repair_budget_s ({repair.repair_budget_s} s) to cover one live "
        f"speaker: its re-read and verify read (2 x timeouts.speaker_budget_s, {reads_s:g} s), the gateway lookup "
        f"({GATEWAY_TIMEOUT_S:g} s) and one ssh call (repair.clock.ssh_timeout_s, {repair.clock.ssh_timeout_s} s): "
        f"at least {least}{_deadline_hint(settings, slow_s=slow_s, least=least)}"
    ]


def _one_dry_read_problem(settings: WatchdogSettings, *, slow_s: float) -> list[str]:
    # The step's budget starts before its first re-read, and a read starts only while what is left
    # covers it: a budget no longer than one read never re-reads, so the dry run would record
    # nothing, every pass, and say so only in a warning line.
    repair = settings.repair
    read_s = settings.timeouts.speaker_budget_s
    if repair.repair_budget_s > read_s:
        return []
    least = math.floor(read_s) + 1
    return [
        f"repair.enabled with clock-reset in repair.kinds needs repair.repair_budget_s ({repair.repair_budget_s} s) "
        f"longer than one clock re-read (timeouts.speaker_budget_s, {read_s:g} s): a dry run re-reads each "
        f"clock-reset speaker before it records what it would do: at least {least}"
        f"{_deadline_hint(settings, slow_s=slow_s, least=least)}"
    ]


def _deadline_hint(settings: WatchdogSettings, *, slow_s: float, least: int) -> str:
    # The deadline the budget a refusal asks for needs, and the pass interval that deadline needs
    # once delivery is added after it: the owner sets all of them at once. Lowering the budget is
    # no way out of a budget refusal, so, unlike the deadline check's, this hint never offers it.
    deadline = math.floor(slow_s + least) + 1
    if settings.intervals.pass_deadline_s >= deadline:
        return ""
    if deadline > _PASS_DEADLINE_MAX_S:
        return (
            f", which needs intervals.pass_deadline_s past the {_PASS_DEADLINE_MAX_S} s it may be: lower the "
            "timeouts budgets"
        )
    hint = f", with intervals.pass_deadline_s at least {deadline}"
    if deadline <= _latest_delivered_deadline_s(settings):
        return hint
    return f"{hint} and intervals.site_pass_s at least {_site_pass_for(settings, deadline)}"


#: What makes the account repair live, as a refusal names it: both switches.
_LIVE_ACCOUNT_REPAIR = "the live account repair (repair.dry_run and repair.account.dry_run false)"
_LIVE_SHORT_REPAIR = "the live short repair (repair.dry_run and repair.short.dry_run false)"


def one_live_account_repair_s(timeouts: Timeouts, repair: RepairSettings) -> float:
    """What a live repair of every preset button, on an account read in one wave, reserves before it writes.

    The re-read (one speaker read and one service call), one adopt call per button (all
    :data:`~soundtouch_watchdog.application.account_repair.PRESET_BUTTONS` of them, as a wiped
    service copy needs) and the settle: the sum the repair itself reserves
    (:func:`~soundtouch_watchdog.application.account_repair.repair_reserve_s`). A dry run reserves
    the same. Nothing is verified in the repair's own pass: a later regular pass's reading judges
    it. The settings do not say how many speakers share an account, so one wave is counted; an
    account read in more waves is refused for want of time when it comes.

    Examples:
        >>> one_live_account_repair_s(Timeouts(), RepairSettings())
        245.0
    """
    return repair_reserve_s(
        waves=1,
        read_budget_s=timeouts.speaker_budget_s,
        service_budget_s=timeouts.service_call_budget_s,
        writes=RepairWrites(slots=PRESET_BUTTONS, call_budget_s=timeouts.service_call_budget_s),
        settle_s=repair.settle_s,
    )


def one_live_short_repair_s(timeouts: Timeouts, repair: RepairSettings) -> float:
    """What a live store of every preset button, on an account read in one wave, reserves before it stores.

    The re-read, one ``storePreset`` call per button (each bounded like one speaker read,
    ``timeouts.speaker_budget_s``), a gap of
    :data:`~soundtouch_watchdog.application.account_repair.STORE_GAP_S` between two stores and
    the settle: the sum the repair itself reserves for a store plan. A dry run reserves the same.

    Examples:
        >>> one_live_short_repair_s(Timeouts(), RepairSettings())
        252.5
    """
    return repair_reserve_s(
        waves=1,
        read_budget_s=timeouts.speaker_budget_s,
        service_budget_s=timeouts.service_call_budget_s,
        writes=RepairWrites(slots=PRESET_BUTTONS, call_budget_s=timeouts.speaker_budget_s, gap_s=STORE_GAP_S),
        settle_s=repair.settle_s,
    )


def _preset_repair_s(settings: WatchdogSettings) -> float:
    # The account step plans one preset writer per pass, an adopt or a store: the budget it needs is
    # the larger of the two that are listed, never their sum.
    adopt_s = one_live_account_repair_s(settings.timeouts, settings.repair)
    if not settings.repair.repairs_shorts:
        return adopt_s
    return max(adopt_s, one_live_short_repair_s(settings.timeouts, settings.repair))


@dataclass(frozen=True, slots=True)
class _StepShare:
    """What the steps before the account step can charge the shared budget, and their words.

    Attributes:
        seconds: The charge; 0 while no such step is on.
        said: How a message names it, each step after a semicolon; empty while no such step is on.
    """

    seconds: float
    said: str


def _clock_share(settings: WatchdogSettings) -> _StepShare:
    # The clock step runs first and charges every read it makes, a dry run's re-read included
    # (application.clock_repair), so the account step gets what one reset speaker leaves.
    repair = settings.repair
    if repair.sets_clocks:
        live_s = _one_live_speaker_s(settings)
        return _StepShare(live_s, f"; after one live clock speaker ({live_s:g} s, {_LIVE_CLOCK_REPAIR})")
    if repair.reports_clocks:
        read_s = settings.timeouts.speaker_budget_s
        return _StepShare(read_s, f"; after one dry-run clock re-read ({read_s:g} s, timeouts.speaker_budget_s)")
    return _StepShare(0.0, "")


def _before_account(settings: WatchdogSettings) -> _StepShare:
    # The clock step, then the wedge step, run before the account step on one budget. A wedge
    # step that sent no key (a read not wedged or unanswered, a press never sent, a dry run)
    # leaves the account step free on that pass with what it did not use, and its back-off is
    # shorter than a pass, so a slow one can recur every pass: the account step's due pass is
    # kept only if the budget covers both (D-shared-budget). Its share is the whole press, the
    # most such a step spends (two reads and a settle, or those and a press never sent).
    clock = _clock_share(settings)
    if not settings.repair.repairs_wedges:
        return clock
    press_s = one_press_s(settings)
    said = (
        f"; after one wedge step ({press_s:g} s: 4 x timeouts.speaker_budget_s and 2 x repair.wedged.settle_s, "
        "wedged in repair.kinds; one that sent no key leaves the account step the rest of its pass)"
    )
    return _StepShare(clock.seconds + press_s, f"{clock.said}{said}")


def _sized_by_store(settings: WatchdogSettings) -> bool:
    # Whether the short repair's store, not the adopt, sets the figure the budget is held to.
    return _preset_repair_s(settings) > one_live_account_repair_s(settings.timeouts, settings.repair)


def _every_button_said(settings: WatchdogSettings) -> str:
    # The figures of the larger of one_live_account_repair_s and one_live_short_repair_s, each
    # with the key it comes from. The store's names the short repair: it sets the figure while
    # short is listed, a dry run included, whichever preset writer is the live one.
    timeouts = settings.timeouts
    account_s = one_live_account_repair_s(timeouts, settings.repair)
    reread_s = timeouts.speaker_budget_s + timeouts.service_call_budget_s
    if _sized_by_store(settings):
        short_s = one_live_short_repair_s(timeouts, settings.repair)
        stores_s = PRESET_BUTTONS * timeouts.speaker_budget_s
        gaps = PRESET_BUTTONS - 1
        return (
            f"a store of all {PRESET_BUTTONS} preset buttons by the short repair, live or dry ({short_s:g} s: "
            f"the re-read, timeouts.speaker_budget_s "
            f"plus timeouts.service_call_budget_s, {reread_s:g} s; {PRESET_BUTTONS} storePreset calls, "
            f"{PRESET_BUTTONS} x timeouts.speaker_budget_s, {stores_s:g} s; {gaps} gaps of {STORE_GAP_S:g} s, "
            f"{gaps * STORE_GAP_S:g} s; repair.settle_s, {settings.repair.settle_s} s)"
        )
    adopts_s = PRESET_BUTTONS * timeouts.service_call_budget_s
    return (
        f"a repair of all {PRESET_BUTTONS} preset buttons ({account_s:g} s: the re-read, timeouts.speaker_budget_s "
        f"plus timeouts.service_call_budget_s, {reread_s:g} s; {PRESET_BUTTONS} adopt calls, {PRESET_BUTTONS} x "
        f"timeouts.service_call_budget_s, {adopts_s:g} s; repair.settle_s, {settings.repair.settle_s} s)"
    )


#: What the load cannot size: it does not know how many speakers share an account.
_MORE_WAVES = (
    "A repair of an account read in more than one wave of timeouts.max_parallel speakers needs more, and is "
    "refused for want of time when it comes"
)


def _all_buttons_s(settings: WatchdogSettings) -> float:
    # What the account step needs from the shared budget for a repair of every button, live or
    # dry (a dry run reserves what the live one would), after the shares of the clock and wedge steps.
    return _preset_repair_s(settings) + _before_account(settings).seconds


def _live_repairs_problem(settings: WatchdogSettings, *, slow_s: float) -> list[str]:
    # A budget below a repair of every button (after the shares of the clock and wedge steps) would refuse that
    # repair for want of time on every pass it is due: a wiped service copy would never be repaired.
    repair = settings.repair
    needed_s = _all_buttons_s(settings)
    if repair.repair_budget_s >= needed_s:
        return []
    least = math.ceil(needed_s)
    live = _LIVE_ACCOUNT_REPAIR if repair.writes_accounts else _LIVE_SHORT_REPAIR
    return [
        f"{live} needs repair.repair_budget_s ({repair.repair_budget_s} s) to cover "
        f"{_every_button_said(settings)}{_before_account(settings).said}: at least {least}"
        f"{_deadline_hint(settings, slow_s=slow_s, least=least)}. {_MORE_WAVES}"
    ]


def budget_advice(settings: WatchdogSettings) -> Callable[[float], str]:
    """What a plan the whole ``repair.repair_budget_s`` can never carry says to raise.

    The load sizes the budget for one wave of six buttons (:func:`one_live_account_repair_s`); an
    account read in more waves, or a larger plan, can need more, and is refused at run time for as
    long as the budget stays. Given the seconds the plan needs, the advice names the budget that
    carries it after the shares of the clock and wedge steps and the deadline that budget needs, by the rule the
    load refusal names them by.

    Args:
        settings: The watchdog settings.

    Returns:
        The advice for a plan needing the seconds it is given.

    Examples:
        >>> budget_advice(WatchdogSettings())(305.0)
        'raise repair.repair_budget_s to cover it: at least 305, with intervals.pass_deadline_s at least 501'
    """
    slow_s = one_slow_pass_s(settings.timeouts)
    share = _before_account(settings)

    def advice(needed_s: float) -> str:
        least = math.ceil(needed_s + share.seconds)
        hint = _deadline_hint(settings, slow_s=slow_s, least=least)
        return f"raise repair.repair_budget_s to cover it{share.said}: at least {least}{hint}"

    return advice


def repair_warnings(settings: WatchdogSettings) -> tuple[str, ...]:
    """What ``serve`` warns of at start about the repair settings it does not refuse.

    A dry-run account repair reserves what the live one would, so a budget below a repair of
    every preset button (after the shares of the clock and wedge steps, live or dry) refuses such a plan for want
    of time on every pass it is due, with a warning. It is not refused at load: it writes
    nothing, and a plan of fewer buttons may still fit. The warning at start names the figures,
    so the refusals are expected.

    Examples:
        >>> repair_warnings(WatchdogSettings())
        ()
    """
    repair = settings.repair
    if not repair.repairs_accounts or repair.writes_accounts:
        return ()
    needed_s = _all_buttons_s(settings)
    if repair.repair_budget_s >= needed_s:
        return ()
    least = math.ceil(needed_s)
    hint = _deadline_hint(settings, slow_s=one_slow_pass_s(settings.timeouts), least=least)
    kind = "short" if _sized_by_store(settings) else "account"
    return (
        f"repair.repair_budget_s ({repair.repair_budget_s} s) does not cover {_every_button_said(settings)}"
        f"{_before_account(settings).said}, which the dry-run {kind} repair reserves as the live one would: a plan "
        f"of that size is refused for want of time; at least {least} covers it{hint}",
    )


def _wifi_deadline_problem(settings: WatchdogSettings) -> str:
    # A stop of serve waits for the probes already running, at most one speaker's worst case.
    # serve's stop latency, which sizes the unit's TimeoutStopSec (serve_stop_sizing), is never
    # below the pass deadline (application/serve.py stop_latency_s adds the waves, the delivery
    # and the lock waits to it), so that wait fits inside it only while the worst case does not
    # exceed the deadline. Nothing waits while sampling is off.
    wifi, deadline = settings.wifi, settings.intervals.pass_deadline_s
    if not wifi.enabled or wifi.probe_s <= deadline:
        return ""
    return (
        f"{_WIFI_ON} needs wifi.tcp_timeout_s ({wifi.tcp_timeout_s:g}) plus wifi.ssh_timeout_s "
        f"({wifi.ssh_timeout_s}) at most intervals.pass_deadline_s ({deadline}): a stop of serve waits for the "
        "probes already running, inside the stop timeout sized from the pass deadline"
    )


def _known_hosts_problem(settings: WatchdogSettings) -> str:
    # The live clock repair and the Wi-Fi sampler keep the speakers' host keys beside the state
    # file and hand ssh that path, so a state directory ssh would read as another path is refused
    # while either runs ssh.
    users = [
        said
        for said, on in (
            (f"{_LIVE_CLOCK_REPAIR} sets clocks over ssh", settings.repair.sets_clocks),
            (f"Wi-Fi sampling ({_WIFI_ON}) logs in to the speakers over ssh", settings.wifi.enabled),
        )
        if on
    ]
    if not users:
        return ""
    problem = known_hosts_problem(state_file(settings.state).parent)
    if not problem:
        return ""
    whose = "its" if len(users) == 1 else "their"
    return f"{' and '.join(users)}, and state.directory cannot hold {whose} known_hosts: {problem}"


def _room_for(settings: WatchdogSettings, deadline: int) -> str:
    # A suggested deadline the next load refuses only moves the owner from one refusal to the
    # next: say what else must change for it to pass every check, or that none can hold it.
    if deadline > _PASS_DEADLINE_MAX_S:
        return (
            f", past the {_PASS_DEADLINE_MAX_S} s intervals.pass_deadline_s may be: lower repair.repair_budget_s "
            "or the timeouts budgets"
        )
    if deadline <= _latest_delivered_deadline_s(settings):
        return ""
    return (
        f", which with the {_after_the_deadline_s(settings):g} s of delivery after it ends past "
        f"intervals.site_pass_s ({settings.intervals.site_pass_s}): raise intervals.site_pass_s to at least "
        f"{_site_pass_for(settings, deadline)} too, or lower repair.repair_budget_s"
    )


def _site_pass_for(settings: WatchdogSettings, deadline: int) -> str:
    # The shortest pass interval a deadline and the delivery after it end inside, as a message
    # names it: the station interval may not be shorter, so it is named when it is.
    site = math.floor(deadline + _after_the_deadline_s(settings)) + 1
    station = " (and intervals.station_pass_s with it)" if settings.intervals.station_pass_s < site else ""
    return f"{site}{station}"


def one_slow_pass_s(timeouts: Timeouts) -> float:
    """How long one pass over a site read in one wave can take with every peer at its budget.

    The service calls before any speaker, one speaker read and the stored presets of its address,
    and one stream probe (:mod:`~soundtouch_watchdog.application.site` counts the calls).

    Examples:
        >>> one_slow_pass_s(Timeouts())
        195.0
    """
    service_calls = SERVICE_CALLS_BEFORE_SPEAKERS + SERVICE_CALLS_PER_ADDRESS
    return service_calls * timeouts.service_call_budget_s + timeouts.speaker_budget_s + timeouts.stream_budget_s


def delivery_budget_s(settings: WatchdogSettings) -> float:
    """The longest one delivery can take: every notifier these settings can make, and the Wi-Fi report's build.

    Both are counted whether or not they are configured (email is configured in its own
    section): a check against this sum holds for any combination of them. Each notifier states
    the same budget as its ``budget_s``. The report counts while sampling is on, and with its
    look-up of access points whether or not that is switched on.

    Examples:
        >>> delivery_budget_s(WatchdogSettings())
        70.0
        >>> delivery_budget_s(WatchdogSettings(wifi=WifiSettings(enabled=True)))
        100.0
    """
    report_s = _WIFI_REPORT_BUDGET_S if settings.wifi.enabled else 0.0
    return settings.ntfy.timeout_s + settings.timeouts.email_budget_s + report_s


def wifi_report_config(settings: WatchdogSettings) -> WifiReportConfig:
    """What the daily Wi-Fi report covers, from these settings.

    Examples:
        >>> config = wifi_report_config(WatchdogSettings())
        >>> config.due.at.isoformat(), config.days, config.interval_s
        ('07:00:00', 7, 60)
    """
    wifi = settings.wifi
    return WifiReportConfig(
        site=settings.alerts.site_name(),
        due=ReportTime(time.fromisoformat(wifi.report_at), settings.alerts.zone()),
        days=wifi.report_days,
        interval_s=wifi.sample_interval_s,
        limits=SignalLimits(good=wifi.good_dbm, fair=wifi.fair_dbm, weak=wifi.weak_dbm),
        unknown_minutes=wifi.report_unknown_minutes,
        access_points=wifi.access_points,
    )


def load_watchdog_settings(config_dict: Mapping[str, Any], *, resolve: Resolve | None = None) -> WatchdogSettings:
    """Parse the ``watchdog`` section; a missing section gives the defaults (and an empty URL).

    A name lookup the resolver could not answer now is noted rather than refused where it happens,
    so every other check still runs, the cross-section ones included; whether it was the only
    problem is then what that one validation found, never a second copy of its checks.

    Args:
        config_dict: The whole configuration; only its ``watchdog`` table is read.
        resolve: The resolver for ``repair.speaker_service_url``'s name; :func:`resolve_host`
            unless a test hands in another.

    Returns:
        The validated settings.

    Raises:
        ValidationError: A value is refused; an unanswered lookup beside it is named too.
        SettingsTryAgainError: The only problem is a lookup the resolver could not answer now.

    Examples:
        >>> load_watchdog_settings({"watchdog": {"service_url": "http://192.0.2.10:8000/"}}).service_url
        'http://192.0.2.10:8000'
    """
    section = config_dict.get("watchdog", {})
    unanswered: list[PydanticCustomError] = []
    context: dict[str, object] = {_UNANSWERED: unanswered}
    if resolve is not None:
        context["resolve"] = resolve
    try:
        settings = WatchdogSettings.model_validate(section, context=context)
    except ValidationError as exc:
        if unanswered:
            raise _refusal(exc, unanswered=unanswered) from None
        raise
    if unanswered:
        raise SettingsTryAgainError(settings, _refusal(None, unanswered=unanswered))
    return settings


def _refusal(refused: ValidationError | None, *, unanswered: Sequence[PydanticCustomError]) -> ValidationError:
    # One refusal naming every problem: what validation refused, each kept as it was reported, and
    # then each lookup it noted, at the setting whose name was looked up.
    kept = [_kept(error) for error in (refused.errors(include_url=False, include_input=False) if refused else ())]
    noted: list[InitErrorDetails] = [{"type": error, "loc": _LOOKUP_LOC, "input": None} for error in unanswered]
    return ValidationError.from_exception_data(WatchdogSettings.__name__, [*kept, *noted], hide_input=True)


def _kept(error: ErrorDetails) -> InitErrorDetails:
    # The type, the message and the context stay as reported, so a validator's own message still
    # reads without pydantic's "Value error, " in front (rejection_problems takes it from the
    # context). The message goes in through a literal template, so braces in it are never read as
    # placeholders; the type is pydantic's identifier or a validator's literal, never text from
    # the input, which is all LiteralString guards a template against.
    kind = cast("LiteralString", error["type"])
    context = {**error.get("ctx", {}), "message": error["msg"]}
    return {"type": PydanticCustomError(kind, "{message}", context), "loc": error["loc"], "input": None}


def alert_policy(
    settings: WatchdogSettings, *, unrouted: frozenset[FindingKind] = frozenset(), link_masks: bool = True
) -> AlertPolicy:
    """The alert policy these settings describe.

    Args:
        settings: The watchdog settings.
        unrouted: The alerting kinds no configured notifier carries.
        link_masks: Whether a ``wifi-link`` alert holds the same speaker's ``unreachable`` one back.

    Examples:
        >>> alert_policy(WatchdogSettings()).thresholds[FindingKind.UNREACHABLE]
        18
    """
    return AlertPolicy(
        thresholds=settings.thresholds.by_kind(),
        cooldown_s=settings.alerts.cooldown_s,
        confirm_hold_s=settings.alerts.confirm_hold_s,
        unreachable_scope=settings.alerts.unreachable_scope,
        unrouted=unrouted,
        link_masks=link_masks,
    )


def link_policy(settings: WatchdogSettings) -> LinkPolicy | None:
    """When a speaker's Wi-Fi link is bad; ``None`` while sampling is off, which judges no link.

    Examples:
        >>> link_policy(WatchdogSettings()) is None
        True
        >>> link_policy(WatchdogSettings(wifi=WifiSettings(enabled=True))).lost_minutes
        20
    """
    wifi = settings.wifi
    if not wifi.enabled:
        return None
    return LinkPolicy(
        lost_minutes=settings.thresholds.wifi_link,
        back_minutes=wifi.link_back_minutes,
        interval_s=wifi.sample_interval_s,
        exclude=frozenset(wifi.exclude),
    )


def message_routing(settings: WatchdogSettings, *, notifiers: Collection[str]) -> MessageRouting:
    """The switches of every configured notifier; a table for one not configured has no effect.

    Args:
        settings: The watchdog settings.
        notifiers: The names of the configured notifiers, in their order.

    Returns:
        The routing serve sends by.

    Raises:
        ValueError: A notifier has no messages table (a new notifier added without one).

    Examples:
        >>> sorted(message_routing(WatchdogSettings(), notifiers=("email",)).by_notifier)
        ['email']
    """
    tables: dict[str, MessageSwitchSettings] = {"email": settings.messages.email, "ntfy": settings.messages.ntfy}
    unknown = [name for name in notifiers if name not in tables]
    if unknown:
        raise ValueError(f"no [watchdog.messages] table for notifier(s) {', '.join(unknown)}")
    # "Repairs on" means any repair kind is: either makes repair reports.
    on = settings.repair.reports_clocks or settings.repair.repairs_accounts or settings.repair.repairs_wedges
    wifi_on = settings.wifi.enabled
    stale_s = settings.intervals.stale_after_site_intervals * settings.intervals.site_pass_s
    return MessageRouting(
        by_notifier={name: tables[name].switches(repair_on=on, wifi_on=wifi_on) for name in notifiers},
        # A gap self-check would not call stale is no outage, however far apart the passes are.
        start_outage_s=max(settings.messages.start_outage_s, stale_s),
    )


def pass_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> PassConfig:
    """What one watched pass runs on, from these settings.

    Args:
        settings: The watchdog settings.
        notifiers: The names of the configured notifiers; each gets its switches from the settings.
            Empty routes nothing away, so alerts are judged without regard to any notifier.

    Examples:
        >>> config = pass_config(WatchdogSettings(alerts=AlertSettings(site="home")), notifiers=())
        >>> config.site, config.max_parallel, config.policy.confirm_hold_s
        ('home', 8, 300)
        >>> config.clock_repair.enabled, config.clock_repair.window_s, config.repair_budget_s
        (False, 21600, 150)
    """
    routing = message_routing(settings, notifiers=notifiers)
    repair = settings.repair
    return PassConfig(
        policy=alert_policy(settings, unrouted=routing.unrouted_kinds(), link_masks=not routing.deaf_to_links()),
        max_parallel=settings.timeouts.max_parallel,
        clock_tolerance_s=settings.clock_tolerance_s,
        site=settings.alerts.site_name(),
        account_ending_chars=settings.alerts.account_ending_chars,
        tz=settings.alerts.zone(),
        routing=routing,
        # The per-speaker window is repair.window_s, the one setting the account-short repair is
        # also to use; a clock counts as right within the same tolerance the pass judges it by.
        clock_repair=ClockRepairPolicy(
            enabled=repair.enabled,
            dry_run=not repair.sets_clocks,
            kinds=frozenset(repair.kinds),
            window_s=repair.window_s,
            tolerance_s=settings.clock_tolerance_s,
        ),
        repair_budget_s=repair.repair_budget_s,
        clock_read_budget_s=settings.timeouts.speaker_budget_s,
        account_repair=AccountRepairConfig(
            policy=account_repair_policy(settings),
            settle_s=repair.settle_s,
            quiet_s=repair.quiet_s,
            min_age_s=repair.verify_after_s[-1],
            service_budget_s=settings.timeouts.service_call_budget_s,
            budget_advice=budget_advice(settings),
            site_pass_s=settings.intervals.site_pass_s,
        ),
        wedge_repair=wedge_repair_policy(settings),
        latch_words=latch_words(repair.kinds),
        wifi_exclude=frozenset(settings.wifi.exclude),
        link=link_policy(settings),
    )


def wedge_repair_policy(settings: WatchdogSettings) -> WedgePolicy:
    """What the owner switched on for the wedge repair, as the pass's wedge step reads it.

    Its dry run follows both switches (:attr:`RepairSettings.presses_power`); its window is
    ``repair.window_s``, the one window every repair kind keeps; a step that sent no key backs off
    one judging age, the account repair's ``min_age_s`` (the last ``verify_after_s``).

    Examples:
        >>> policy = wedge_repair_policy(WatchdogSettings())
        >>> policy.enabled, policy.dry_run, policy.window_s, policy.back_off_s, policy.settle_s
        (False, True, 21600, 70, 5)
    """
    repair = settings.repair
    return WedgePolicy(
        enabled=repair.repairs_wedges,
        dry_run=not repair.presses_power,
        window_s=repair.window_s,
        back_off_s=repair.verify_after_s[-1],
        settle_s=repair.wedged.settle_s,
    )


def account_repair_policy(settings: WatchdogSettings) -> AccountRepairPolicy:
    """What the owner switched on for the account repair, as the pass's account step reads it.

    Its dry run follows both switches (:attr:`RepairSettings.writes_accounts`), never the master
    ``dry_run`` alone: the shipped ``[watchdog.repair.account] dry_run = true`` keeps it dry
    whatever the master says, as it keeps ``serve`` from building a writer. The short repair's
    follows its own two (:attr:`RepairSettings.stores_presets`) the same way.

    Examples:
        >>> policy = account_repair_policy(WatchdogSettings())
        >>> policy.enabled, policy.dry_run, policy.window_s, policy.plan
        (False, True, 21600, None)
    """
    repair = settings.repair
    return AccountRepairPolicy(
        enabled=repair.repairs_accounts,
        dry_run=not repair.writes_accounts,
        short_dry_run=not repair.stores_presets,
        window_s=repair.window_s,
        plan=repair_plan_settings(repair),
        ending_chars=settings.alerts.account_ending_chars,
    )


def pass_budget(settings: WatchdogSettings) -> DeadlineBudget:
    """The working-time budget of one run under the state lock: a ``serve`` pass's or a command's that writes it.

    The commands are ``accept``, ``repair`` and ``repair-reset``.

    The pass deadline grows by one speaker read and its stored presets for every wave of speakers
    beyond the first, and by one stream probe for every wave of streams beyond the first.

    Examples:
        >>> budget = pass_budget(WatchdogSettings())
        >>> budget.base_s, budget.speaker_wave_s, budget.stream_wave_s
        (300, 60.0, 15.0)
    """
    intervals, timeouts = settings.intervals, settings.timeouts
    return DeadlineBudget(
        base_s=intervals.pass_deadline_s,
        speaker_wave_s=timeouts.speaker_budget_s + SERVICE_CALLS_PER_ADDRESS * timeouts.service_call_budget_s,
        stream_wave_s=timeouts.stream_budget_s,
    )


def state_lock_wait_s(settings: WatchdogSettings) -> float:
    """How long a wait for the state lock lasts on a site read in one wave, for ``serve`` and every writing command.

    The commands are ``accept``, ``repair`` and ``repair-reset``.

    Examples:
        >>> state_lock_wait_s(WatchdogSettings())
        330
    """
    intervals = settings.intervals
    return lock_wait_bound(intervals.pass_deadline_s, margin_s=intervals.lock_wait_margin_s)


def serve_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> ServeConfig:
    """What the serve loop runs on, from these settings.

    The pass deadline grows with the site (:func:`pass_budget`); every wait for the state lock is
    bounded by the pass deadline scaled to the site the waiter knows, plus ``intervals.lock_wait_margin_s``.

    Examples:
        >>> config = serve_config(WatchdogSettings(), notifiers=("email",))
        >>> config.site_pass_s, config.station_pass_s, config.lock_wait_s, config.min_interval_s
        (600, 86400, 330, 3600)
        >>> bool(config.passes.routing.carriers(MessagePart.START))
        True
        >>> config.budget.base_s, config.budget.speaker_wave_s, config.budget.stream_wave_s
        (300, 60.0, 15.0)
        >>> config.wifi_probe_s
        33.0
    """
    intervals = settings.intervals
    return ServeConfig(
        passes=pass_config(settings, notifiers=notifiers),
        site_pass_s=intervals.site_pass_s,
        station_pass_s=intervals.station_pass_s,
        budget=pass_budget(settings),
        lock_wait_s=state_lock_wait_s(settings),
        min_interval_s=settings.alerts.min_interval_s,
        failing_passes_reported_at=settings.alerts.failing_passes_reported_at,
        repair_modes=settings.repair.repair_modes,
        repair_warnings=repair_warnings(settings),
        wifi_probe_s=settings.wifi.probe_s,
        words=words_or_english(settings.messages.language),
        wedge_watch=wedge_watch_policy(settings),
    )


def wedge_watch_policy(settings: WatchdogSettings) -> WedgeWatchPolicy | None:
    """How ``serve`` looks for stuck speakers between its passes; ``None`` while the wedge repair is off.

    Args:
        settings: The checked settings.

    Returns:
        The interval and the wait, a dry run's included.

    Examples:
        >>> wedge_watch_policy(WatchdogSettings()) is None
        True
    """
    if not settings.repair.repairs_wedges:
        return None
    wedged = settings.repair.wedged
    return WedgeWatchPolicy(look_every_s=wedged.look_every_s, press_after_s=wedged.press_after_s)


def serve_stop_latency_s(settings: WatchdogSettings, *, site: SiteWaves) -> float:
    """The longest a stop of ``serve`` waits under these settings (:func:`~..application.serve.stop_latency_s`).

    The heartbeat's timeout is counted whether or not a URL is set, as :func:`delivery_budget_s`
    counts email whether or not it is configured: a service manager's stop timeout sized from
    these settings stays long enough when a heartbeat is added later.

    Args:
        settings: The ``[watchdog]`` settings.
        site: The waves of reads the site takes.

    Returns:
        Seconds from the stop to ``serve``'s exit, at worst.

    Examples:
        >>> serve_stop_latency_s(WatchdogSettings(), site=SiteWaves())
        381.0
    """
    return stop_latency_s(
        pass_budget(settings),
        site=site,
        delivery_s=delivery_budget_s(settings),
        heartbeat_s=settings.heartbeat.timeout_s,
    )


def serve_stop_sizing(
    settings: WatchdogSettings, *, speakers: int, streams: int, known_speakers: Sequence[DeviceRef] = ()
) -> StopSizing:
    """The longest stop of ``serve`` under these settings, for the larger of the site named and the one the state knows.

    ``self-check`` reports it (``install-service`` takes the figure from there, so it is computed
    with the configuration ``serve`` sees), and ``install-service --print`` computes it from the
    configuration it reads itself. A site counts at least one wave of each: the pass deadline
    covers one.

    Args:
        settings: The ``[watchdog]`` settings.
        speakers: How many speakers the caller says the site has (0: not said).
        streams: How many streams the caller says the presets hold (0: not said).
        known_speakers: The speakers the state knows (``serve`` reads at least these).

    Returns:
        The latency, the waves it was sized for, and how many speakers the state knows.

    Examples:
        >>> serve_stop_sizing(WatchdogSettings(), speakers=17, streams=0).site
        SiteWaves(speakers=3, streams=1)
    """
    parallel = settings.timeouts.max_parallel
    site = SiteWaves(
        speakers=max(1, waves(speakers, max_parallel=parallel), speaker_waves(known_speakers, max_parallel=parallel)),
        streams=max(1, waves(streams, max_parallel=parallel)),
    )
    return StopSizing(
        latency_s=serve_stop_latency_s(settings, site=site), site=site, speakers_in_state=len(known_speakers)
    )


def state_file(state: StateSettings) -> Path:
    """The state file every command uses, so ``accept`` finds the file ``serve`` writes.

    Two things in the process environment move it: ``XDG_STATE_HOME`` moves the default (this
    user's state directory, from ``platformdirs``), and
    ``SOUNDTOUCH_WATCHDOG___WATCHDOG__STATE__DIRECTORY`` sets the directory itself. ``serve`` under
    systemd and ``accept`` from a shell see different environments. So ``install-service`` writes
    the directory into the configuration, which every command reads unless it sets that
    environment variable itself (the environment layer outranks the app layer), and the compose
    example sets that environment variable for the container, which every command run in it sees
    unless it sets the variable to another value.

    Args:
        state: The ``[watchdog.state]`` settings.

    Returns:
        ``<directory>/state.json``: the configured directory, else this user's state directory.
    """
    if state.directory:
        return Path(state.directory) / _STATE_FILE_NAME
    return platformdirs.user_state_path(__init__conf__.LAYEREDCONF_SLUG, appauthor=False) / _STATE_FILE_NAME


def _check_http_url(url: str) -> None:
    try:
        _HTTP_URL.validate_python(url)
    except ValidationError:
        raise ValueError("must be an http:// or https:// URL with a host") from None


def _resolver(info: ValidationInfo, *, budget_s: float) -> Resolve:
    # A resolver handed in through the context replaces the lookup entirely, budget included.
    context = cast("Mapping[str, Any] | None", info.context)
    handed_in = (context or {}).get("resolve")
    if handed_in is not None:
        return cast("Resolve", handed_in)
    return functools.partial(resolve_host, budget_s=budget_s)


def _unanswered(info: ValidationInfo) -> list[PydanticCustomError] | None:
    # Only load_watchdog_settings hands in a list to note an unanswered lookup in, and it turns a
    # noted lookup into a refusal or a SettingsTryAgainError; validated any other way, nothing
    # would, so the field refuses it itself and such settings never come out as checked.
    context = cast("Mapping[str, Any] | None", info.context)
    return cast("list[PydanticCustomError] | None", (context or {}).get(_UNANSWERED))


def _speaker_facing_origin(url: str) -> ServiceOrigin:
    reading = ServiceOrigin.pydantic_reading(url)
    if reading is None:
        raise ValueError("must be an http:// or https:// URL with a host")
    # ServiceOrigin.of_url reads a host the way a resolver does: numeric IPv4 spellings
    # (0177.0.0.1, 2130706433, 127.1) become a dotted quad, so every check judges the host a
    # speaker would contact, not its spelling. Planning compares hosts through the same function
    # (repair_plan_settings), so the two never judge a spelling apart.
    origin = ServiceOrigin.of_url(url)
    if origin is None:
        # of_url fails closed on a spelling two parsers could read apart (userinfo, a backslash, an
        # escape, a host outside ASCII). pydantic accepted the URL above, so judge the host it reads
        # first, as the validator does (fullwidth letters spelling a Bose host are a Bose host),
        # and otherwise say which spelling to write instead (IDNA letters: the punycode form). The
        # host comes from the domain's own normalisation, so it is the one of_url would compare.
        raise ValueError(
            _host_reason(reading.host) or _respelled(url) or "must name one origin that every URL parser reads alike"
        )
    if origin.port == 0:
        raise ValueError("must not name port 0, which no service listens on")
    return origin


def repair_plan_settings(repair: RepairSettings) -> RepairPlanSettings | None:
    """What planning a repair needs from these settings, as the domain's own value.

    The domain must not import this adapter, so planning takes this value instead of
    :class:`RepairSettings`. Its origin comes from the same normalisation the validator judged the
    URL with: pydantic's host (brackets, trailing dot and case dropped) and port (80 or 443 when
    unstated). The pass's account repair step plans with it (:func:`account_repair_policy`).

    Args:
        repair: The loaded repair settings.

    Returns:
        The planning settings; ``None`` while no ``speaker_service_url`` is set, which the
        validator allows only while account-short is not listed with repair enabled, so there is
        nothing to plan against.

    Examples:
        >>> repair = RepairSettings(speaker_service_url="http://192.0.2.10")
        >>> str(repair_plan_settings(repair).speaker_service)
        'http://192.0.2.10:80'
        >>> repair_plan_settings(RepairSettings()) is None
        True
    """
    if not repair.speaker_service_url:
        return None
    origin = _speaker_facing_origin(repair.speaker_service_url)
    return RepairPlanSettings(speaker_service=origin, kinds=frozenset(repair.kinds))


def _respelled(url: str) -> str:
    """Why ``url`` is not written exactly as the origin pydantic reads it as; empty when it is.

    The value stored is the one written, and the speakers' own parser reads it, so it must be the
    origin that was judged, character for character: anything pydantic tidies away (userinfo, an
    empty or dot path, a backslash, a missing slash, a tab, a port with a leading zero, an address
    as one number) is a spelling another parser may read as a different origin. So is a dot after
    the host name: the name judged is the one without it (:func:`_speaker_facing_origin`), and a
    resolver meets ``aftertouch.`` and ``aftertouch`` differently (only the second gets this host's
    search domain), so the canonical origin is built from that name. The port may be left out only
    where it is the scheme's default; one written is kept as written. Scheme and host compare
    without regard to ASCII case, which no parser reads differently; any other letter is refused,
    as IDNA would fold it.
    """
    parsed = _HTTP_URL.validate_python(url)
    origin = f"{parsed.scheme}://{(parsed.host or '').rstrip('.')}"
    with_port = f"{origin}:{parsed.port}"
    default = parsed.port == _DEFAULT_PORTS.get(parsed.scheme)
    if url.isascii() and url.lower() in {with_port, *((origin,) if default else ())}:
        return ""
    written = origin if default else with_port
    return (
        f"must be only http(s)://host[:port], the origin the speakers reach, written as {written}: "
        "no credentials, path, query, fragment or other spelling of it"
    )


def _host_reason(host: str) -> str:
    """Why ``host`` is refused however it is spelt; empty when it is not."""
    return _local_or_cloud_name(host) or _literal_reason(host)


def _local_or_cloud_name(host: str) -> str:
    if host == "localhost" or host.endswith(".localhost"):
        return f"{host} names the host it is resolved on, not one the speakers reach"
    if is_cloud_host(f"http://{host}/"):
        return f"{host} is a Bose cloud host"
    return ""


def _literal_address(host: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(host)
    except ValueError:
        return None
    # An IPv4-mapped IPv6 address reaches the IPv4 address it maps. Current Pythons judge
    # ::ffff:127.0.0.1 loopback themselves, older patch releases did not; unwrapping states the
    # rule here instead of leaving it to the interpreter.
    return address.ipv4_mapped or address if isinstance(address, IPv6Address) else address


def _literal_reason(host: str) -> str:
    address = _literal_address(host)
    why = _unfollowable(address) if address is not None else ""
    return f"{host} is {why}" if why else ""


def _unfollowable(address: IPv4Address | IPv6Address) -> str:
    if address.is_loopback:
        return "a loopback address: a speaker would look for the service on itself"
    if address.is_link_local:
        return "a link-local address, which speakers do not reach the service at"
    if address.is_unspecified:
        return "the unspecified address, which names no host"
    if address.is_multicast:
        return "a multicast address, which names no single host"
    if address.is_reserved:
        return "a reserved address, which names no host the speakers reach"
    return ""


def _resolved_reason(
    host: str, resolve: Resolve, *, budget_s: float, unanswered: list[PydanticCustomError] | None
) -> str:
    try:
        # As written, so this host's search list and /etc/hosts decide, as they do for everything
        # else on it: not every network runs a DNS server, and a name /etc/hosts alone knows must
        # load. The price, accepted by the owner: a one-word typo whose search
        # step fails for now is an unanswered lookup (75), not a refusal.
        addresses = tuple(resolve(host))
    except NameLookupUnavailableError:
        error = PydanticCustomError(
            LOOKUP_UNAVAILABLE,
            "{host} could not be resolved now (no answer within {budget} s, or the resolver failed); the next start "
            "checks it again",
            {"host": host, "budget": f"{budget_s:g}"},
        )
        if unanswered is None:
            raise error from None
        unanswered.append(error)
        return ""
    if not addresses:
        return f"{host} does not resolve on this host"
    for text in addresses:
        address = _literal_address(text)
        if address is None:
            return f"{host} resolves to {text!r}, which is not an address"
        why = _unfollowable(address)
        if why:
            return f"{host} resolves to {text}, {why}"
    return ""


def _zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    # A name longer than a file name, or naming a directory, fails in the file system (OSError).
    except ZoneInfoNotFoundError, ValueError, OSError:
        raise ValueError(f"{name!r} is not an IANA time zone name such as Europe/Vienna") from None
