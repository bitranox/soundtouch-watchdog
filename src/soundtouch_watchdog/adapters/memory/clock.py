"""In-memory doubles for the clock repair: a clock setter and a command runner that record calls.

Contents:
    * :class:`RecordingClockSetter` - a :class:`~soundtouch_watchdog.application.ports.ClockSetter`
      that answers as scripted and runs nothing.
    * :class:`RecordingCommands` - a :class:`~soundtouch_watchdog.adapters.process.TimedCommandRunner`
      that records each command and answers per program.
    * :class:`RecordedCommand` - one call it recorded.
    * :class:`KnownPrograms` - a :class:`~soundtouch_watchdog.application.ports.Which` that finds
      only the programs it is given.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, child_environment
from soundtouch_watchdog.application.install_ports import CommandResult
from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt
from soundtouch_watchdog.domain.shell import RunEnd

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell

__all__ = ["KnownPrograms", "RecordedCommand", "RecordingClockSetter", "RecordingCommands"]


@dataclass
class RecordingClockSetter:
    """Records each ``set_from`` call and answers with the exit status scripted for its source.

    Attributes:
        source_list: What :meth:`sources` answers.
        returncodes: The exit status per source; a source not named here succeeds (0).
        ends: How the call to each source ended; a source not named here ran to its end.
        call_budget_s: What the setter says one call may take.
        sources_budget_s: What the setter says finding its sources may take.
        on_set: Called with the speaker's address and the source after each successful call; a
            test uses it to change the fake speaker's clock, as a real ntpd would.
        on_sources: Called each time :meth:`sources` is asked; a test moves its monotonic clock
            there, as a real gateway lookup spends its time.
        tick: Called at the end of each call, failed or not; a test moves its monotonic clock
            there, as a real ssh call spends its time whether ntpd answered or not.
        calls: Each call, as ``(ip, source)``, in order.
        made_for: Each state directory a maker built this setter for, in order (``build_testing``
            records the one ``serve``'s speaker shell keeps ``known_hosts`` in).
        shells: Each speaker shell a maker was handed, whether or not it built this setter.
    """

    source_list: tuple[str, ...] = ("pool.ntp.org",)
    returncodes: Mapping[str, int] = field(default_factory=dict[str, int])
    ends: Mapping[str, RunEnd] = field(default_factory=dict[str, RunEnd])
    call_budget_s: float = 30.0
    sources_budget_s: float = 0.0
    on_set: Callable[[str, str], None] | None = None
    on_sources: Callable[[], None] | None = None
    tick: Callable[[], None] | None = None
    calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    made_for: list[Path] = field(default_factory=list[Path])
    shells: list[SpeakerShell] = field(default_factory=list["SpeakerShell"])

    def sources(self) -> tuple[str, ...]:
        """The scripted sources."""
        if self.on_sources is not None:
            self.on_sources()
        return self.source_list

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Record the call and answer with the scripted exit status and end."""
        self.calls.append((ip, source))
        returncode = self.returncodes.get(source, 0)
        end = self.ends.get(source, RunEnd.EXITED)
        attempt = ClockSetAttempt(
            source=source, returncode=returncode, detail="" if returncode == 0 else "scripted failure", end=end
        )
        if attempt.ok and self.on_set is not None:
            self.on_set(ip, source)
        if self.tick is not None:
            self.tick()
        return attempt


@dataclass(frozen=True, slots=True)
class RecordedCommand:
    """One command a :class:`RecordingCommands` was asked to run.

    Attributes:
        argv: The command and its arguments.
        env_overrides: The variables it was asked to set or replace.
        drop_env_prefixes: The name prefixes it was asked to leave out.
        env: The environment the command would have run in, as
            :func:`~soundtouch_watchdog.adapters.process.child_environment` builds it from the two
            above at the time of the call.
        timeout_s: How long it was allowed.
    """

    argv: tuple[str, ...]
    env_overrides: Mapping[str, str]
    drop_env_prefixes: tuple[str, ...]
    env: Mapping[str, str]
    timeout_s: float


@dataclass
class RecordingCommands:
    """Records every command and answers per program (``argv[0]``); any other program succeeds silently.

    Attributes:
        answers: The result per program name.
        calls: Each call, in order.
    """

    answers: Mapping[str, CommandResult] = field(default_factory=dict[str, CommandResult])
    calls: list[RecordedCommand] = field(default_factory=list[RecordedCommand])

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
        drop_env_prefixes: Sequence[str] = (),
        timeout_s: float,
    ) -> CommandResult:
        """Record the call and answer as scripted for its program."""
        recorded = RecordedCommand(
            argv=tuple(argv),
            env_overrides=dict(env_overrides),
            drop_env_prefixes=tuple(drop_env_prefixes),
            env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
            timeout_s=timeout_s,
        )
        self.calls.append(recorded)
        return self.answers.get(argv[0], CommandResult(returncode=0))


@dataclass(frozen=True, slots=True)
class KnownPrograms:
    """Finds exactly the programs it is given, so no test depends on what the machine has installed.

    Attributes:
        paths: The path each findable name resolves to, keyed by the name as it is looked up.
    """

    paths: Mapping[str, str] = field(default_factory=dict[str, str])

    def __call__(self, name: str, /) -> str | None:
        """The path ``name`` resolves to, or ``None`` when it is not among :attr:`paths`."""
        return self.paths.get(name)
