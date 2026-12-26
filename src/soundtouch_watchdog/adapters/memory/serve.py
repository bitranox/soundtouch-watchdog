"""Test doubles for the serve loop: notifiers, deadline timers and a stop signal on a fake clock.

Test support that lives in ``src`` by ADR 0001, so the M3 tests drive the same seams: a
:class:`RecordingTimers` stands in for the pass deadline's timer factory and never runs its action
unless a test fires it, so no test can reach the exit function by accident.

:class:`SteppedMonotonic` is the other way round: a manual monotonic clock that is also the
deadline's timer factory and fires each timer exactly when a test moves the clock past its end,
so a test sees WHERE a deadline would fire, on the clock the working time is measured on.
:class:`ClockedRunWithin` is the email notifier's bounded wait on that clock.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.notify import SendOutcome

from ..notifiers import email_configured
from .access_points import NamedAccessPoints
from .clock import RecordingClockSetter

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from soundtouch_watchdog.application.ports import Notifier
    from soundtouch_watchdog.domain.digest import Message

    from ..config.watchdog import WatchdogSettings
    from ..email.config import EmailConfig
    from ..speaker.ssh import SpeakerShell
    from .site import FakeClock

__all__ = [
    "CallerGaveUp",
    "ClockedRunWithin",
    "ClockedStop",
    "RecordedTimer",
    "RecordingTimers",
    "ServeDoubles",
    "SimulatedKill",
    "SpyHeartbeat",
    "SpyNotifier",
    "SteppedMonotonic",
    "SteppedTimer",
    "configured_notifiers_in_memory",
    "refuse_exit",
]


@dataclass
class SpyNotifier:
    """A notifier that records every message it was given and answers as scripted.

    Attributes:
        name: The notifier's name.
        fails_with: The failure reason every send answers with; ``None`` takes every message.
        sent: Every message it was given, in order.
        on_send: Called with the message before it answers, for a test that acts mid-delivery
            (an ``accept`` between the pass and the record, a signal, a lock taken elsewhere).
        budget_s: The budget it states; 0 by default, so the pass deadline is not extended.
    """

    name: str
    fails_with: str | None = None
    sent: list[Message] = field(default_factory=lambda: [])
    on_send: Callable[[Message], None] | None = None
    budget_s: float = 0.0

    def send(self, message: Message, *, within_s: float | None = None) -> SendOutcome:
        """Record ``message`` and answer as scripted, at once whatever ``within_s``."""
        del within_s
        self.sent.append(message)
        if self.on_send is not None:
            self.on_send(message)
        return SendOutcome.sent() if self.fails_with is None else SendOutcome.failed(self.fails_with)


@dataclass
class SpyHeartbeat:
    """A dead-man heartbeat that counts its pings and answers as scripted.

    Attributes:
        fails_with: The failure reason every ping answers with; ``None`` makes every ping succeed.
        beats: How many pings it was asked for.
        on_beat: Called before it answers, for a test that looks at the moment of the ping (or
            makes it raise).
        budget_s: The budget it states; 0 by default, so the pass deadline is not extended.
    """

    fails_with: str | None = None
    beats: int = 0
    on_beat: Callable[[], None] | None = None
    budget_s: float = 0.0

    def beat(self) -> SendOutcome:
        """Count the ping and answer as scripted."""
        self.beats += 1
        if self.on_beat is not None:
            self.on_beat()
        return SendOutcome.sent() if self.fails_with is None else SendOutcome.failed(self.fails_with)


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeDoubles:
    """The doubles of ``serve``'s optional ports that ``build_testing`` hands its makers.

    Attributes:
        heartbeat: Pinged when the settings name a heartbeat URL.
        clock_setter: Repairs reset clocks while the settings make the clock repair live, and
            records the state directory each maker built it for.
        sampler_shells: Each speaker shell the Wi-Fi sampler's maker was handed (only while
            sampling is on), so a test sees which shell its probes' ssh runs through.
        access_points: Names the access points of the daily Wi-Fi report and of the status socket.
        runtime_directory: Where the status socket is made, what systemd names in production; empty
            for none, so only a test that asks for one opens a socket.
    """

    heartbeat: SpyHeartbeat = field(default_factory=SpyHeartbeat)
    clock_setter: RecordingClockSetter = field(default_factory=RecordingClockSetter)
    sampler_shells: list[SpeakerShell] = field(default_factory=list["SpeakerShell"])
    access_points: NamedAccessPoints = field(default_factory=NamedAccessPoints)
    runtime_directory: str = ""


class RecordedTimer:
    """One deadline timer: records its start and cancel, runs its action only when fired."""

    def __init__(self, owner: RecordingTimers, interval: float, action: Callable[[], None]) -> None:
        """Keep the interval and the action; nothing runs yet."""
        self._owner = owner
        self.interval = interval
        self._action = action
        self.running = False

    def start(self) -> None:
        """Record the start with the interval it runs for."""
        self.running = True
        self._owner.events.append(f"timer start {self.interval:g}")

    def cancel(self) -> None:
        """Record the cancel."""
        if self.running:
            self.running = False
            self._owner.events.append("timer cancel")

    def fire(self) -> None:
        """Run the action, as the real timer would once its interval passed."""
        self._action()


class RecordingTimers:
    """The deadline's timer factory, recording into ``events`` (a list a test may share with a lock).

    Args:
        events: Where each start and cancel is appended; a fresh list when ``None``.
    """

    def __init__(self, events: list[str] | None = None) -> None:
        """Start with no timers."""
        self.events: list[str] = events if events is not None else []
        self.timers: list[RecordedTimer] = []

    def __call__(self, interval: float, action: Callable[[], None]) -> RecordedTimer:
        """Build one timer, not started."""
        timer = RecordedTimer(self, interval, action)
        self.timers.append(timer)
        return timer

    @property
    def running(self) -> int:
        """How many timers were started and not cancelled."""
        return sum(timer.running for timer in self.timers)

    def fire_all(self) -> None:
        """Fire every running timer."""
        for timer in self.timers:
            if timer.running:
                timer.fire()


class CallerGaveUp(BaseException):
    """Raised inside a call once :class:`SteppedMonotonic` reaches the moment its caller stopped waiting.

    A ``BaseException``: nothing the call runs through (btx_lib_mail's host failover catches
    ``Exception``) may take it for a failure of its own.
    """


class SimulatedKill(BaseException):
    """A kill of the process mid-pass, raised from inside a double where the kill lands.

    A ``BaseException``: no layer of the watchdog catches it, as none catches a real kill, so a
    test sees what the state file holds when the process dies there.
    """


class SteppedTimer:
    """One deadline timer on a :class:`SteppedMonotonic`: fires once the clock passes its end."""

    def __init__(self, clock: SteppedMonotonic, interval: float, action: Callable[[], None]) -> None:
        """Keep the interval and the action; not running yet."""
        self._clock = clock
        self.interval = interval
        self._action = action
        self.ends_at: float | None = None

    def start(self) -> None:
        """Run from now for the interval; recorded in the clock's ``events``."""
        self.ends_at = self._clock() + self.interval
        self._clock.events.append(f"timer start {self.interval:g}")

    def cancel(self) -> None:
        """Stop it; its action never runs."""
        if self.ends_at is not None:
            self.ends_at = None
            self._clock.events.append("timer cancel")

    def fire(self) -> None:
        """Run the action once (the clock calls this when it passes the end)."""
        self.ends_at = None
        self._action()


class SteppedMonotonic:
    """A monotonic clock a test moves, which fires each of its timers where real time would.

    It stands in for ``time.monotonic`` and, through :meth:`timer`, for the deadline's timer
    factory. Moving it past a running timer's end moves it to that end first and runs the timer's
    action there, so a deadline fires inside the very call that overran it. :meth:`capped` models
    a caller that stops waiting after some seconds: a move past that point stops at it and raises
    :class:`CallerGaveUp` into whatever was running.

    Args:
        start: The first reading.
    """

    def __init__(self, start: float = 0.0) -> None:
        """Start at ``start`` with no timers."""
        self._now = start
        self._timers: list[SteppedTimer] = []
        self._cap: float | None = None
        self.events: list[str] = []

    def __call__(self) -> float:
        """The current reading."""
        return self._now

    def timer(self, interval: float, action: Callable[[], None]) -> SteppedTimer:
        """The deadline's timer factory on this clock."""
        timer = SteppedTimer(self, interval, action)
        self._timers.append(timer)
        return timer

    def advance(self, seconds: float) -> None:
        """Move forward, firing every timer that ends on the way; stop at a cap and raise.

        Raises:
            CallerGaveUp: The move would pass the point the running call's caller gave up at.
        """
        target = self._now + seconds
        cap = self._cap
        if cap is not None and target > cap:
            self._move_to(cap)
            raise CallerGaveUp
        self._move_to(target)

    @contextmanager
    def capped(self, within_s: float) -> Generator[None]:
        """For the block, a caller that stops waiting ``within_s`` seconds from now."""
        self._cap = self._now + within_s
        try:
            yield
        finally:
            self._cap = None

    def _move_to(self, target: float) -> None:
        while (due := self._next_due(target)) is not None:
            self._now = max(self._now, due.ends_at or self._now)
            due.fire()
        self._now = target

    def _next_due(self, target: float) -> SteppedTimer | None:
        due = [timer for timer in self._timers if timer.ends_at is not None and timer.ends_at <= target]
        return min(due, key=lambda timer: timer.ends_at or 0.0) if due else None


class ClockedRunWithin:
    """The email notifier's bounded wait on a :class:`SteppedMonotonic` (its ``run_within`` seam).

    The send runs in the calling thread; once it would move the clock past ``within_s`` from its
    start, the clock stops there and the send is abandoned: its caller sees exactly ``within_s``
    pass and ``None`` come back, as with the production worker. Unlike that worker, the abandoned
    send ends at once here, so the email notifier's next send is never refused as still in flight;
    a test of that refusal drives the production worker.

    Args:
        clock: The clock the send's time passes on.
    """

    def __init__(self, clock: SteppedMonotonic) -> None:
        """Keep the clock."""
        self._clock = clock

    def __call__(self, send: Callable[[], SendOutcome], *, within_s: float) -> SendOutcome | None:
        """``send``'s outcome, or ``None`` once it ran into ``within_s``."""
        with self._clock.capped(within_s):
            try:
                return send()
            except CallerGaveUp:
                return None


class ClockedStop:
    """The serve loop's stop signal on a :class:`~.site.FakeClock`: every wait moves the clock.

    A wait advances the clock by its whole timeout and returns at once, so a loop that waits ten
    minutes between passes runs a day of passes in no time. The first ``waits`` waits resume the
    loop; the one after them sets the signal instead, so a loop that starts with a pass runs
    ``waits + 1`` passes. A test can also :meth:`set` it from a double mid-pass.

    Args:
        clock: The clock every resuming wait advances.
        waits: How many waits resume the loop before one stops it.
    """

    def __init__(self, clock: FakeClock, *, waits: int) -> None:
        """Start unset."""
        self._clock = clock
        self._waits_left = waits
        self._set = False
        self.waited: list[float] = []

    def is_set(self) -> bool:
        """The loop was asked to stop."""
        return self._set

    def set(self) -> None:
        """Ask the loop to stop."""
        self._set = True

    def wait(self, timeout: float | None = None) -> bool:
        """Record the wait; advance the clock by ``timeout`` and resume, or stop once no wait is left."""
        if self._set:
            return True
        self.waited.append(0.0 if timeout is None else timeout)
        if self._waits_left <= 0:
            self._set = True
            return True
        self._waits_left -= 1
        self._clock.advance(0.0 if timeout is None else timeout)
        return False


def configured_notifiers_in_memory(*, email: EmailConfig, settings: WatchdogSettings) -> tuple[Notifier, ...]:
    """The notifiers the configuration makes, as :class:`SpyNotifier` doubles under the real names.

    The same question the production root answers (email once ``[email]`` can send, ntfy once a
    topic is set), without a double that could reach an SMTP server or an ntfy topic.
    """
    notifiers: list[Notifier] = []
    if email_configured(email):
        notifiers.append(SpyNotifier("email"))
    if settings.ntfy.enabled:
        notifiers.append(SpyNotifier("ntfy"))
    return tuple(notifiers)


def refuse_exit(code: int) -> None:
    """The testing composition's exit function: a deadline that fires in a test fails it, loudly.

    Raises:
        AssertionError: Always; a test that means to reach the exit injects its own function.
    """
    raise AssertionError(f"a test reached the process exit ({code}) through a pass deadline")
