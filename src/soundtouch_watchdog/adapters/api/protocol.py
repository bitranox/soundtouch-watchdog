"""What travels over the status socket: one JSON line asked, one JSON line answered.

docs/protocol.md is the contract another program is written against; these models are its fields.
Every word a program decides on is lower_snake_case and comes from a closed list; a word is never
used again with another meaning. ``name``, ``detail``, ``error``, ``fix`` and ``message`` are text
for a person and may change. Times are whole epoch seconds (UTC) in keys that end in ``_at``, and a
value nobody knows is ``null``, never 0 or an empty text.

A new field or a new word does not change :data:`VERSION`; a reader of an answer ignores what it does
not know. A request that changes a setting is the exception: a field it does not know is refused, or a
misspelt condition would be a change without one.
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, StrictStr, StringConstraints, TypeAdapter, ValidationError, field_validator

from ...domain.wifi_history import HistoryRange

__all__ = [
    "ANSWER_LIMIT",
    "REQUEST_LIMIT",
    "VERSION",
    "VERSIONS",
    "AccessPointWire",
    "BucketWire",
    "ChangeWire",
    "Command",
    "Data",
    "ErrorCode",
    "FailingWire",
    "FindingWire",
    "HistoryWire",
    "LimitsWire",
    "LinkWire",
    "MessagesWire",
    "NotifierWire",
    "PassWire",
    "PresetWire",
    "RefusedError",
    "RepairWire",
    "Request",
    "ResetSettingRequest",
    "ServiceWire",
    "SetSettingRequest",
    "SettingAnswerWire",
    "SettingWire",
    "SettingsRequest",
    "SettingsWire",
    "SpeakerWire",
    "StatusRequest",
    "StatusWire",
    "StoppedWire",
    "StretchWire",
    "VersionChangeWire",
    "WhyFixed",
    "WifiHistoryRequest",
    "WifiNowRequest",
    "WifiNowWire",
    "encoded_answer",
    "encoded_refusal",
    "parsed_request",
    "word",
]

VERSION = 1
#: The versions this program answers.
VERSIONS = (VERSION,)
#: The longest request, its line end included, and the longest answer, in bytes.
REQUEST_LIMIT = 4 * 1024
ANSWER_LIMIT = 256 * 1024


class Command(StrEnum):
    """What can be asked."""

    STATUS = "status"
    WIFI_NOW = "wifi_now"
    WIFI_HISTORY = "wifi_history"
    SETTINGS = "settings"
    SET_SETTING = "set_setting"
    RESET_SETTING = "reset_setting"


class ErrorCode(StrEnum):
    """Why there is no answer."""

    UNKNOWN_COMMAND = "unknown_command"
    #: ``field`` names the value; ``null`` when the line is no JSON object.
    BAD_VALUE = "bad_value"
    #: The request or its answer is longer than allowed.
    TOO_LARGE = "too_large"
    #: Too many callers, another history being read, or a locked database: ask again later.
    BUSY = "busy"
    #: No pass has completed since the watchdog started.
    NOT_READY = "not_ready"
    #: A Wi-Fi history was asked for and the settings switch sampling off.
    SAMPLING_OFF = "sampling_off"
    #: ``versions`` names those spoken.
    UNSUPPORTED_VERSION = "unsupported_version"
    #: Only the configuration sets this one (``field`` is ``id``), or nothing can be changed here at
    #: all (``null``), for the reason ``why_fixed`` of ``settings`` gives.
    NOT_CHANGEABLE = "not_changeable"
    #: The setting has another value than ``expected``; nothing was changed.
    CHANGED = "changed"
    #: The change could not be stored; the old value holds.
    NOT_STORED = "not_stored"
    #: The watchdog could not read its own data; its log says why.
    INTERNAL_ERROR = "internal_error"


class WhyFixed(StrEnum):
    """Why a setting cannot be changed over the socket."""

    #: Only the configuration files set it.
    FILE_ONLY = "file_only"
    #: ``[watchdog.api] change_settings`` is off.
    SWITCHED_OFF = "switched_off"
    #: A newer version of the watchdog wrote the file the changes are kept in.
    NEWER_VERSION = "newer_version"


class _Wire(BaseModel, frozen=True, extra="ignore"):
    """A part of an answer."""


class FailingWire(_Wire, frozen=True):
    """Passes that failed in a row since the last completed one."""

    count: int
    since_at: int | None


class RefusedError(Exception):
    """A request that gets an error for its answer.

    Args:
        code: Why.
        message: The same for a person.
        field: The request's field that is wrong.
        failing: The passes that failed, when no status is there because of them.
    """

    def __init__(
        self, code: ErrorCode, message: str, *, field: str | None = None, failing: FailingWire | None = None
    ) -> None:
        """Keep the parts for the answer."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.failing = failing


class StatusRequest(_Wire, frozen=True):
    """Ask for the last completed pass."""

    command: Literal[Command.STATUS]


class WifiNowRequest(_Wire, frozen=True):
    """Ask for every speaker's Wi-Fi link."""

    command: Literal[Command.WIFI_NOW]


class WifiHistoryRequest(_Wire, frozen=True):
    """Ask for one speaker's Wi-Fi history."""

    command: Literal[Command.WIFI_HISTORY]
    device_id: Annotated[StrictStr, StringConstraints(pattern=r"^[0-9A-Fa-f]{12}$")]
    range: HistoryRange


class SettingsRequest(_Wire, frozen=True):
    """Ask for every setting."""

    command: Literal[Command.SETTINGS]


#: A word, a time of day, or the words of a list.
_Asked = StrictStr | tuple[StrictStr, ...]


class _ChangeRequest(_Wire, frozen=True, extra="forbid"):
    """Change one setting, whatever it is or only while it is ``expected``."""

    id: StrictStr
    expected: _Asked | None = None

    @field_validator("expected", mode="before")
    @classmethod
    def _sent_means_something(cls, value: object) -> object:
        # Leaving it out changes the setting whatever it is. A caller that sends null has more
        # likely lost the value it meant.
        if value is None:
            raise ValueError("expected is a value, or left out")
        return value


class SetSettingRequest(_ChangeRequest, frozen=True):
    """Give one setting a new value."""

    command: Literal[Command.SET_SETTING]
    value: _Asked


class ResetSettingRequest(_ChangeRequest, frozen=True):
    """Go back to what the configuration says for one setting."""

    command: Literal[Command.RESET_SETTING]


_FIELD_NAME = re.compile(r"[A-Za-z_]{1,40}")
_OBJECT = TypeAdapter(dict[str, object])
Request = (
    StatusRequest | WifiNowRequest | WifiHistoryRequest | SettingsRequest | SetSettingRequest | ResetSettingRequest
)
_REQUESTS: dict[Command, type[Request]] = {
    Command.STATUS: StatusRequest,
    Command.WIFI_NOW: WifiNowRequest,
    Command.WIFI_HISTORY: WifiHistoryRequest,
    Command.SETTINGS: SettingsRequest,
    Command.SET_SETTING: SetSettingRequest,
    Command.RESET_SETTING: ResetSettingRequest,
}


def parsed_request(line: bytes) -> Request:
    r"""The request a line holds.

    Args:
        line: The line, with or without its end.

    Raises:
        RefusedError: The line is no request this version answers. The message never quotes it.

    Examples:
        >>> line = b'{"version": 1, "command": "wifi_history", "device_id": "00005e005301", "range": "7d"}\n'
        >>> asked = parsed_request(line)
        >>> asked.command.value, asked.device_id, asked.range.value
        ('wifi_history', '00005e005301', '7d')
    """
    if len(line) > REQUEST_LIMIT:
        raise RefusedError(ErrorCode.TOO_LARGE, f"a request is at most {REQUEST_LIMIT} bytes")
    values = _json_object(line)
    _check_version(values.get("version"))
    name = values.get("command")
    if not isinstance(name, str) or name not in Command:
        raise RefusedError(ErrorCode.UNKNOWN_COMMAND, f"the commands are {', '.join(Command)}", field="command")
    # Judged above, and no field of any one command.
    del values["version"]
    try:
        return _REQUESTS[Command(name)].model_validate(values)
    except ValidationError as error:
        refusal = _wrong_field(str(error.errors()[0]["loc"][0]))
    raise refusal


def _wrong_field(name: str) -> RefusedError:
    # The name is the caller's own text where the field is one the command does not know.
    if _FIELD_NAME.fullmatch(name) is None:
        return RefusedError(ErrorCode.BAD_VALUE, "the request has a field this command does not take")
    return RefusedError(ErrorCode.BAD_VALUE, f"{name} is missing or not allowed", field=name)


def _json_object(line: bytes) -> dict[str, object]:
    try:
        return _OBJECT.validate_json(line)
    except ValidationError:
        # Raised below, outside this block: the library's error quotes the line.
        refusal = RefusedError(ErrorCode.BAD_VALUE, "a request is one JSON object on one line")
    raise refusal


def _check_version(asked: object) -> None:
    if type(asked) is not int:
        raise RefusedError(ErrorCode.BAD_VALUE, "version is a whole number", field="version")
    if asked not in VERSIONS:
        spoken = ", ".join(map(str, VERSIONS))
        raise RefusedError(ErrorCode.UNSUPPORTED_VERSION, f"this watchdog speaks version {spoken}", field="version")


def word(value: StrEnum | str) -> str:
    """A word of the program as the protocol spells it.

    Examples:
        >>> word("fell-off"), word("very weak")
        ('fell_off', 'very_weak')
    """
    return value.replace("-", "_").replace(" ", "_")


class PassWire(_Wire, frozen=True):
    """The last completed pass."""

    kind: str
    started_at: int
    completed_at: int


class FindingWire(_Wire, frozen=True):
    """One fault that stands."""

    kind: str
    subject: str
    name: str | None
    detail: str | None
    since_at: int
    standing: str
    fix: str


class PresetWire(_Wire, frozen=True):
    """One button."""

    slot: int
    name: str | None
    source: str | None


class RepairWire(_Wire, frozen=True):
    """A repair on a speaker."""

    kind: str
    started_at: int
    result: str


class SpeakerWire(_Wire, frozen=True):
    """One speaker; ``device_id`` is its address while nobody knows the id."""

    device_id: str
    name: str | None
    ip: str
    known_by: str
    reachable: bool
    error: str | None
    read_at: int
    radio_ready: bool | None
    wedged: bool | None
    source: str | None
    presets: tuple[PresetWire, ...] | None
    presets_read: bool
    clock_offset_s: int | None
    last_good_at: int | None
    repairs: tuple[RepairWire, ...]


class VersionChangeWire(_Wire, frozen=True):
    """The service's latest version change."""

    old: str
    new: str
    changed_at: int


class ServiceWire(_Wire, frozen=True):
    """The AfterTouch service."""

    status: str
    version: str | None
    error: str | None
    changed: VersionChangeWire | None
    unreadable_entries: int | None


class NotifierWire(_Wire, frozen=True):
    """A notifier whose latest deliveries failed."""

    name: str
    failures: int


class MessagesWire(_Wire, frozen=True):
    """Whether the owner is told of anything."""

    silent: bool
    not_sent: tuple[str, ...]
    alerts_off: bool
    failing_passes_off: bool
    damaged_data_off: bool
    failing: tuple[NotifierWire, ...]


class StoppedWire(_Wire, frozen=True):
    """Why the preset and power-press repairs are stopped; the clock repair goes on."""

    reason: str
    since_at: int


class StatusWire(_Wire, frozen=True):
    """The answer to ``status``."""

    watchdog_version: str
    site: str
    last_pass: PassWire
    site_pass_s: int
    failing: FailingWire | None
    findings: tuple[FindingWire, ...]
    finding_count: int
    speakers: tuple[SpeakerWire, ...]
    service: ServiceWire
    messages: MessagesWire
    repairs_stopped: StoppedWire | None
    repairs_paused: tuple[str, ...]
    state_replaced_at: int | None
    samples_replaced_at: int | None
    settings_replaced_at: int | None


class LimitsWire(_Wire, frozen=True):
    """The weakest reading of each level in dBm; anything below ``weak`` is ``very_weak``."""

    good: int
    fair: int
    weak: int


class AccessPointWire(_Wire, frozen=True):
    """One radio of an access point."""

    bssid: str
    name: str | None
    frequency_mhz: int
    channel: int
    band: str


class LinkWire(_Wire, frozen=True):
    """One speaker's link by its last sample."""

    device_id: str
    name: str | None
    sampled_at: int | None
    state: str
    signal_dbm: int | None
    level: str | None
    access_point: AccessPointWire | None


class WifiNowWire(_Wire, frozen=True):
    """The answer to ``wifi_now``; without sampling there are no speakers in it."""

    sampling: bool
    interval_s: int | None
    limits_dbm: LimitsWire | None
    speakers: tuple[LinkWire, ...]


class BucketWire(_Wire, frozen=True):
    """One point of the graph; ``level`` is that of the median, as in the daily mail."""

    start_at: int
    samples: int
    weakest_dbm: int | None
    median_dbm: int | None
    strongest_dbm: int | None
    level: str | None
    seconds: dict[str, int]


class StretchWire(_Wire, frozen=True):
    """Unbroken time in one state other than fine."""

    state: str
    start_at: int
    end_at: int


class ChangeWire(_Wire, frozen=True):
    """The speaker moved to another access point or channel."""

    changed_at: int
    before: AccessPointWire
    after: AccessPointWire


class HistoryWire(_Wire, frozen=True):
    """The answer to ``wifi_history``."""

    device_id: str
    range: str
    start_at: int
    end_at: int
    bucket_s: int
    first_sample_at: int | None
    last_sample_at: int | None
    oldest_kept_at: int | None
    limits_dbm: LimitsWire
    buckets: tuple[BucketWire, ...]
    stretches: tuple[StretchWire, ...]
    stretch_count: int
    changes: tuple[ChangeWire, ...]
    change_count: int
    first_access_point: AccessPointWire | None
    access_point: AccessPointWire | None


_Value = bool | int | str | tuple[str, ...]


class SettingWire(_Wire, frozen=True):
    """One setting as it stands."""

    id: str
    type: str
    allowed: tuple[str, ...] | None
    value: _Value
    configured: _Value
    default: _Value
    source: Literal["changed", "configuration"]
    changeable: bool
    why_fixed: WhyFixed | None


class SettingsWire(_Wire, frozen=True):
    """The answer to ``settings``."""

    changeable: bool
    why_fixed: WhyFixed | None
    problem: str | None
    holds_from: Literal["next_pass"]
    time_zone: str | None
    notifiers: tuple[str, ...]
    settings: tuple[SettingWire, ...]


class SettingAnswerWire(_Wire, frozen=True):
    """The answer to ``set_setting`` and ``reset_setting``."""

    holds_from: Literal["next_pass"]
    setting: SettingWire


Data = StatusWire | WifiNowWire | HistoryWire | SettingsWire | SettingAnswerWire


class _Answer(_Wire, frozen=True):
    version: int
    ok: Literal[True]
    command: Command
    answered_at: int
    data: Data


class _Error(_Wire, frozen=True):
    code: ErrorCode
    message: str
    field: str | None
    versions: tuple[int, ...]
    failing: FailingWire | None


class _Refusal(_Wire, frozen=True):
    version: int
    ok: Literal[False]
    answered_at: int
    error: _Error


def encoded_answer(command: Command, data: Data, *, now: int) -> bytes:
    """An answer as its line.

    Args:
        command: What was asked.
        data: What it is answered with.
        now: Epoch seconds.

    Raises:
        RefusedError: The answer is longer than the protocol allows.
    """
    line = _line(_Answer(version=VERSION, ok=True, command=command, answered_at=now, data=data))
    if len(line) > ANSWER_LIMIT:
        raise RefusedError(ErrorCode.TOO_LARGE, f"the answer is longer than {ANSWER_LIMIT} bytes")
    return line


def encoded_refusal(refused: RefusedError, *, now: int) -> bytes:
    """An error as its line."""
    error = _Error(
        code=refused.code,
        message=refused.message,
        field=refused.field,
        versions=VERSIONS,
        failing=refused.failing,
    )
    return _line(_Refusal(version=VERSION, ok=False, answered_at=now, error=error))


def _line(answer: _Answer | _Refusal) -> bytes:
    # Not model_dump_json: a name from an environment that is not UTF-8 holds a surrogate, which it
    # refuses. A page can show the "?" that stands for it here.
    text = json.dumps(answer.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "replace") + b"\n"
