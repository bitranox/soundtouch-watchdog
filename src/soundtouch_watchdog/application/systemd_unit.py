"""The systemd unit and the configuration drop-in ``install-service`` writes, rendered as text.

The unit is a template filled with words escaped per systemd.syntax, never configparser (which
neither quotes nor escapes specifiers) or ``shlex.quote`` (shell quoting is not systemd's). The
rules, probed against ``systemd-analyze verify``:

* ``%`` starts a specifier everywhere, so it is doubled in every value written.
* ``$`` starts a variable in an ARGUMENT, so it is doubled there; the executable's path is never
  expanded, and ``$$`` in it would stay two characters and name a file that is not there.
* A word is double-quoted (a blank would split it), with ``\\`` and ``"`` C-escaped inside.
* The executable's path may not hold a quote or a backslash at all: systemd refuses such a path
  ("Executable path contains special characters") however it is escaped.
* A control character has no place in a unit line: it is refused.

Nothing secret is written: the unit is world-readable and ``systemctl show`` prints it, so it
carries no ``Environment=`` at all; the service reads its configuration like every command does.

Who the service runs as and the sandbox it runs in (:func:`service_sandbox`) are one definition:
the unit is rendered from it, and ``install-service`` runs ``self-check`` as a transient service
with exactly these properties, so the check meets what ``serve`` will meet (a ``ProtectHome=``
that hides the executable or its interpreter fails the check, not the service).
The drop-in sets one key, ``watchdog.state.directory``, because nothing in the environment moves
the state file (``serve`` under systemd and ``accept`` from a shell see different environments).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ..domain.text import strip_control_characters

if TYPE_CHECKING:
    from pathlib import PurePosixPath

    from .pass_guard import StopSizing

__all__ = [
    "DROPIN_NAME",
    "UNIT_HEADER",
    "RunIdentity",
    "UnitProperty",
    "UnitSpec",
    "UnitTimings",
    "argument_word",
    "dropin_data",
    "dropin_matches",
    "executable_word",
    "render_dropin",
    "render_unit",
    "service_sandbox",
    "site_said",
    "state_directory_name",
    "timeout_stop_s",
    "unit_settings_match",
]

#: The unit's first line: a unit file that starts with it is install-service's own, to replace.
UNIT_HEADER = "# Written by `soundtouch-watchdog install-service`; run it again to change this unit."
#: The drop-in's file name in the app layer's ``config.d``: sorts after every shipped default
#: (``60-watchdog-site.toml`` sets the directory empty), so its value is the one the layer keeps.
DROPIN_NAME = "99-install-service.toml"

# The identity and state-directory lines go before ExecStart=, the hardening after the lifecycle lines.
_BEFORE_EXEC_START = 5
# systemd's own refusal (probed with systemd-analyze verify, systemd 259): no escaping helps.
_NOT_IN_AN_EXECUTABLE_PATH = frozenset({'"', "'", "\\"})
_DESCRIPTION = "soundtouch-watchdog: watches Bose SoundTouch speakers and alerts when they break"
_DOCUMENTATION = "https://github.com/bitranox/soundtouch-watchdog"
_DROPIN_HEADER = (
    "Written by `soundtouch-watchdog install-service`: the state directory the systemd unit's",
    "StateDirectory= makes, so serve, accept and self-check all use the state file serve writes.",
    "install-service writes this file again with the same bytes; it refuses to replace other content.",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunIdentity:
    """Who the service runs as.

    Attributes:
        user: The ``User=`` of the unit.
        group: The ``Group=`` of the unit.
    """

    user: str
    group: str


@dataclass(frozen=True, slots=True)
class UnitProperty:
    """One ``Name=value`` line of the unit's ``[Service]`` section, or one ``systemd-run -p``.

    Attributes:
        name: The setting's name.
        value: Its value, already in unit syntax (every value here is a validated name, a number
            or a keyword: nothing to escape).
        why: Said in a comment above the line in the unit file, for a setting a reader would
            otherwise wonder about; ``systemd-run -p`` takes no comment.
    """

    name: str
    value: str
    why: str = ""

    def line(self) -> str:
        """``Name=value``.

        Examples:
            >>> UnitProperty("ProtectHome", "tmpfs").line()
            'ProtectHome=tmpfs'
        """
        return f"{self.name}={self.value}"

    def unit_lines(self) -> tuple[str, ...]:
        """The line as the unit file has it: after its ``# why`` comment, when it has one.

        Examples:
            >>> UnitProperty("A", "1", why="because").unit_lines()
            ('# because', 'A=1')
        """
        return (f"# {self.why}", self.line()) if self.why else (self.line(),)


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitTimings:
    """How systemd restarts and stops ``serve``, from ``[watchdog.service_manager]``.

    Attributes:
        restart_sec_s: ``RestartSec=``: how long systemd waits before it restarts a failed ``serve``.
        stop_margin_s: Added to the longest stop of ``serve`` for ``TimeoutStopSec=``: a name lookup
            no budget interrupts, the deadline's traceback dump and the interpreter's own exit.
    """

    restart_sec_s: int
    stop_margin_s: int


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitSpec:
    """What the unit says.

    Attributes:
        identity: The user and group ``serve`` runs as.
        state_directory_name: ``StateDirectory=``, a name under ``/var/lib``.
        executable: The absolute path of the ``soundtouch-watchdog`` executable.
        global_arguments: Options that go before ``serve`` (a ``--profile``).
        timeout_stop_s: ``TimeoutStopSec=``.
        stop: The longest stop of ``serve`` the timeout was sized from, and the site it assumed,
            said in a comment.
        timings: ``RestartSec=`` and the stop margin the timeout added, said in a comment.
    """

    identity: RunIdentity
    state_directory_name: str
    executable: PurePosixPath
    global_arguments: tuple[str, ...]
    timeout_stop_s: int
    stop: StopSizing
    timings: UnitTimings


def service_sandbox(identity: RunIdentity, *, state_directory_name: str) -> tuple[UnitProperty, ...]:
    """Who ``serve`` runs as and the sandbox around it: every such line of the unit, in its order.

    ``install-service`` hands the same properties to the transient service it runs ``self-check``
    in, so a setting added here reaches the check as well as the unit.

    Examples:
        >>> [p.line() for p in service_sandbox(RunIdentity(user="u", group="g"), state_directory_name="s")][:3]
        ['User=u', 'Group=g', 'StateDirectory=s']
    """
    return (
        UnitProperty("User", identity.user),
        UnitProperty("Group", identity.group),
        UnitProperty("StateDirectory", state_directory_name),
        UnitProperty("StateDirectoryMode", "0700"),
        UnitProperty("UMask", "0077"),
        UnitProperty("NoNewPrivileges", "yes"),
        UnitProperty("ProtectSystem", "strict"),
        # tmpfs, not yes: yes leaves /home impossible to enter, and lib_layered_config refuses the
        # user layer and the .env under the run user's home it cannot check, so every command of
        # the service exits 78. An empty tmpfs hides the homes just as well and reads as absent.
        UnitProperty(
            "ProtectHome",
            "tmpfs",
            why="tmpfs, not yes: lib_layered_config refuses a home it cannot enter; an empty one reads as absent.",
        ),
        UnitProperty("PrivateTmp", "yes"),
        UnitProperty("PrivateDevices", "yes"),
        UnitProperty("ProtectKernelTunables", "yes"),
        UnitProperty("ProtectControlGroups", "yes"),
        UnitProperty("RestrictSUIDSGID", "yes"),
        UnitProperty("LockPersonality", "yes"),
    )


def timeout_stop_s(stop_latency_s: float, *, margin_s: int) -> int:
    """``TimeoutStopSec`` for a ``serve`` whose longest stop is ``stop_latency_s``: plus ``margin_s``, whole seconds.

    Examples:
        >>> timeout_stop_s(381.0, margin_s=60)
        441
    """
    return math.ceil(stop_latency_s) + margin_s


def executable_word(path: PurePosixPath) -> str:
    """The executable's path as one unit word: quoted, ``%`` doubled, ``$`` kept.

    Raises:
        ValueError: The path holds a control character, a quote or a backslash, which systemd
            refuses in an executable's path.

    Examples:
        >>> from pathlib import PurePosixPath
        >>> executable_word(PurePosixPath("/opt/a b/%n"))
        '"/opt/a b/%%n"'
    """
    text = str(path)
    refused = sorted({character for character in text if character in _NOT_IN_AN_EXECUTABLE_PATH})
    if refused:
        shown = " ".join(refused)
        raise ValueError(f"{text!r} holds {shown}, which systemd refuses in an executable's path")
    return _quoted(text)


def argument_word(value: str) -> str:
    """An argument as one unit word: quoted, ``%`` and ``$`` doubled.

    Raises:
        ValueError: The value holds a control character.

    Examples:
        >>> argument_word("a$b")
        '"a$$b"'
    """
    return _quoted(value).replace("$", "$$")


def render_unit(spec: UnitSpec) -> str:
    """The unit file's text.

    Raises:
        ValueError: A path or an argument holds a control character.
    """
    command = " ".join(
        [executable_word(spec.executable), *(argument_word(word) for word in spec.global_arguments), "serve"]
    )
    sandbox = (
        *service_sandbox(spec.identity, state_directory_name=spec.state_directory_name),
        # Not part of the sandbox: install-service's check runs in it beside the running service,
        # and systemd removes a runtime directory with the unit that ends.
        UnitProperty(
            "RuntimeDirectory", spec.state_directory_name, why="holds the socket other programs ask for the status."
        ),
        UnitProperty("RuntimeDirectoryMode", "0755"),
    )
    lines = [
        UNIT_HEADER,
        "",
        "[Unit]",
        f"Description={_DESCRIPTION}",
        f"Documentation={_DOCUMENTATION}",
        "Wants=network-online.target",
        "After=network-online.target",
        "# The start message goes out at once, often through a mail server on this host: after a",
        "# boot, wait for one that is installed (ordering only; one that is not is ignored).",
        "After=postfix.service exim4.service",
        "",
        "[Service]",
        "Type=simple",
        *_unit_lines(sandbox[:_BEFORE_EXEC_START]),
        f"ExecStart={command}",
        "# A configuration error (exit 78) does not go away by restarting.",
        "Restart=on-failure",
        f"RestartSec={spec.timings.restart_sec_s}",
        "RestartPreventExitStatus=78",
        f"# The longest stop of serve under its configuration ({spec.stop.latency_s:g} s, {site_said(spec.stop)})",
        f"# plus {spec.timings.stop_margin_s} s for a name lookup no budget interrupts: "
        "a stop lets the running pass finish",
        "# and deliver. A larger site needs install-service again with --speakers / --streams.",
        f"TimeoutStopSec={spec.timeout_stop_s}",
        "KillSignal=SIGTERM",
        *_unit_lines(sandbox[_BEFORE_EXEC_START:]),
        "",
        "[Install]",
        "WantedBy=multi-user.target",
    ]
    return "\n".join(lines) + "\n"


def _unit_lines(properties: tuple[UnitProperty, ...]) -> list[str]:
    return [line for prop in properties for line in prop.unit_lines()]


def site_said(stop: StopSizing) -> str:
    """The site a stop latency was sized for, in words.

    Examples:
        >>> from soundtouch_watchdog.application.pass_guard import SiteWaves, StopSizing
        >>> site_said(StopSizing(latency_s=501.0, site=SiteWaves(speakers=3), speakers_in_state=17))
        'sized for 3 waves of speaker reads (the state knows 17 speakers) and 1 wave of stream probes'
    """
    known = f" (the state knows {stop.speakers_in_state} speakers)" if stop.speakers_in_state else ""
    speakers, streams = _waves(stop.site.speakers), _waves(stop.site.streams)
    return f"sized for {speakers} of speaker reads{known} and {streams} of stream probes"


def _waves(count: int) -> str:
    return f"{count} wave" if count == 1 else f"{count} waves"


def state_directory_name(unit_name: str) -> str:
    """The unit's ``StateDirectory=``: its name without ``.service``, never the profile (owner decision).

    Two units on one host (two sites, each its own profile) so get a state each, and the default
    unit keeps the directory every install before it used.

    Examples:
        >>> state_directory_name("soundtouch-watchdog.service"), state_directory_name("sw-haus1.service")
        ('soundtouch-watchdog', 'sw-haus1')
    """
    return unit_name.removesuffix(".service")


def dropin_data(state_directory: PurePosixPath) -> dict[str, object]:
    """What the drop-in sets, as data: a drop-in holding this is install-service's own, whatever its comments say.

    Examples:
        >>> from pathlib import PurePosixPath
        >>> dropin_data(PurePosixPath("/var/lib/x"))
        {'watchdog': {'state': {'directory': '/var/lib/x'}}}
    """
    return {"watchdog": {"state": {"directory": str(state_directory)}}}


def dropin_matches(data: bytes, state_directory: PurePosixPath) -> bool:
    """Whether ``data`` is a drop-in setting exactly what :func:`dropin_data` sets, comments aside.

    So a drop-in an earlier version wrote, with other header comments, is still recognised as
    install-service's own rather than refused as foreign.

    Examples:
        >>> from pathlib import PurePosixPath
        >>> dropin_matches(b'[watchdog.state]\\ndirectory = "/var/lib/x" # mine\\n', PurePosixPath("/var/lib/x"))
        True
        >>> dropin_matches(b"not = [toml", PurePosixPath("/var/lib/x"))
        False
    """
    try:
        parsed = tomlkit.parse(data.decode("utf-8")).unwrap()
    except UnicodeDecodeError, TOMLKitError:
        return False
    return parsed == dropin_data(state_directory)


def unit_settings_match(data: bytes, text: str) -> bool:
    """Whether the unit file ``data`` sets what the unit ``text`` sets: the same lines, comments and blank lines aside.

    systemd reads a unit line by line and skips a line starting with ``#`` or ``;``, so two
    units that differ only there give a running service nothing new to restart for.

    Examples:
        >>> earlier = b"# sized for 1 wave\\n[Service]\\nTimeoutStopSec=441\\n"
        >>> unit_settings_match(earlier, "# other words\\n\\n[Service]\\n  TimeoutStopSec=441\\n")
        True
        >>> unit_settings_match(b"[Service]\\nTimeoutStopSec=441\\n", "[Service]\\nTimeoutStopSec=561\\n")
        False
    """
    try:
        present = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return _settings(present) == _settings(text)


def _settings(text: str) -> tuple[str, ...]:
    stripped = (line.strip() for line in text.splitlines())
    return tuple(line for line in stripped if line and not line.startswith(("#", ";")))


def render_dropin(state_directory: PurePosixPath) -> str:
    """The configuration drop-in's text: ``[watchdog.state] directory``, nothing else.

    Examples:
        >>> from pathlib import PurePosixPath
        >>> print(render_dropin(PurePosixPath("/var/lib/soundtouch-watchdog")).splitlines()[-1])
        directory = "/var/lib/soundtouch-watchdog"
    """
    document = tomlkit.document()
    for line in _DROPIN_HEADER:
        document.add(tomlkit.comment(line))
    state = tomlkit.table()
    state.add("directory", str(state_directory))
    watchdog = tomlkit.table(is_super_table=True)
    watchdog.add("state", state)
    document.add("watchdog", watchdog)
    return tomlkit.dumps(document)


def _quoted(value: str) -> str:
    if strip_control_characters(value) != value:
        raise ValueError(f"{value!r} holds a control character, which a systemd unit line cannot carry")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'
