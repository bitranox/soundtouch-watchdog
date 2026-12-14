# Message Switches Per Notifier Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development
> (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every message the watchdog sends can be switched on or off per notifier (email, ntfy)
in the TOML config, and single alert kinds can be muted per notifier (OPEN-WORK rank 33).

**Architecture:** A pure domain module `domain/routing.py` decides which notifier carries which
message part and composes each notifier's own message from the existing composers
(`compose_digest`, `with_self_notes`, `compose_start`, `compose_failing`). Settings build a
`MessageRouting` for the configured notifiers; the alert policy learns which kinds no notifier
carries, so those never become due; `serve` sends each notifier its own message and records each
part as delivered when one notifier that carried it took it.

**Tech Stack:** Python 3.10+, pydantic 2 (settings models), rtoml, pytest, ruff, pyright strict,
import-linter, bmk (`make test`).

Design: `docs/plans/2026-10-12-message-switches-design.md` (cb7de08). Owner decisions:
`EXECUTION-USER-REVIEW.md` 2026-10-12 16:25, 16:35, 16:45.

## Global Constraints

- `requires-python >= 3.10`: no `enum.StrEnum`, no `tomllib`; enums are `class X(str, Enum)` like
  `FindingKind` (`domain/findings.py:39`).
- pyright strict, 0 errors; ruff check and ruff format clean; `lint-imports` clean (the domain
  layer imports nothing from application or adapters).
- Every switch defaults to `true`: with no config change, every notifier gets exactly what it
  gets today.
- Notifier names are the strings `"email"` and `"ntfy"` (`adapters/notifiers/email.py:186-188`,
  `adapters/notifiers/ntfy.py:88-90`).
- Finding kinds in `muted_kinds` are spelt as `FindingKind` values (`"unreachable"`,
  `"clock-reset"`), as `[watchdog.repair] kinds` spells them.
- Text is ASCII only: no em-dashes, no curly quotes.
- Functions about 20 lines, cyclomatic <= 10; beyond one positional argument, keyword-only.
- Google docstrings; every module states `__all__`.
- Tests drive real seams: `SpyNotifier` (`adapters/memory/serve.py:48`) and the real state store,
  never a monkeypatch of this package's own code (`bitranox:process-test-design`).
- Every test is RED before its code exists; prove each switch matters with a mutation arm
  (`bitranox:compuse-toolbox` `mutation_arm.py`, launched with the worktree's
  `.venv/bin/python`).
- Commits: message in a file under `.bitranox/sdd/` (git-ignored) and `git commit -F <file>
  <paths>`; no AI attribution line of any kind.
- `make test` runs only in the main checkout, never in two sessions at once: the template-sync
  session (`bitranox-template-py-cli-ec`) has its own worktree here; send it a line before and
  after every `make test` until it reports its branch merged or abandoned.

## Worktree and gates

Work happens in one worktree, made with `bitranox:git-worktrees`:

```bash
cd soundtouch-watchdog
git worktree add .claude/worktrees/rank33-message-switches -b rank33-message-switches main
cd .claude/worktrees/rank33-message-switches
uv venv .venv --python 3.14
uv pip install -e ".[dev]" --python .venv/bin/python
```

The worktree gates, run after every task (all from the worktree root, with `env -u VIRTUAL_ENV`):

```bash
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/pyright --pythonpath .venv/bin/python    # the "Loading configuration file at" line must name THIS worktree
.venv/bin/lint-imports
.venv/bin/pytest -m "not integration" -q -p no:cacheprovider
```

Expected: ruff "All checks passed!", pyright "0 errors", lint-imports "Contracts: N kept, 0
broken", pytest all passed. A pyright run whose config path is the main checkout's analysed the
wrong files: fix that first.

## File structure

| File                                                                                      | Responsibility                                                                      |
|-------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------|
| `src/soundtouch_watchdog/domain/routing.py` (new)                                         | parts, per-notifier switches, routing, per-notifier composition, settling           |
| `src/soundtouch_watchdog/domain/self_report.py`                                           | `compose_start` learns `report_corrupt`                                             |
| `src/soundtouch_watchdog/domain/policy.py`                                                | `AlertPolicy.unrouted`: kinds no notifier carries never become due                  |
| `src/soundtouch_watchdog/adapters/config/watchdog.py`                                     | `MessageSwitchSettings`, `MessagesSettings`, the old-key refusal, `message_routing` |
| `src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml` (new) | the shipped switches, all on                                                        |
| `src/soundtouch_watchdog/adapters/config/defaultconfig.d/60-watchdog.toml`                | loses `start_message`                                                               |
| `src/soundtouch_watchdog/application/delivery.py`                                         | `deliver_each`: one message per notifier                                            |
| `src/soundtouch_watchdog/application/watch_pass.py`                                       | `PassConfig.routing`, `PassOutcome.routed`                                          |
| `src/soundtouch_watchdog/application/serve.py`                                            | per-notifier delivery and per-part record; start and failing report routed          |
| `src/soundtouch_watchdog/application/self_check.py`                                       | `ProblemKind.SENDS_NOTHING`                                                         |
| `src/soundtouch_watchdog/composition/__init__.py`                                         | passes the notifier names to `serve_config`                                         |
| `tests/test_routing.py` (new)                                                             | the domain module                                                                   |
| `tests/test_message_settings.py` (new)                                                    | the settings and their refusals                                                     |
| `CONFIG.md`, `INSTALL.md`, `CHANGELOG.md`                                                 | docs                                                                                |

---

### Task 1: Domain routing types and per-notifier digest

**Files:**
- Create: `src/soundtouch_watchdog/domain/routing.py`
- Test: `tests/test_routing.py`

**Interfaces:**
- Consumes: `compose_digest(folded, context, *, first_pass)` and `Message` (`domain/digest.py`),
  `SelfNotes`, `with_self_notes` (`domain/self_report.py`), `Folded` (`domain/policy.py`),
  `AlertKey` (`domain/watch.py`), `FindingKind` (`domain/findings.py`).
- Produces: `MessagePart`, `NotifierSwitches`, `MessageRouting`, `Routed`, `DueParts`,
  `Settled`, `route_digest`, `with_routed_notes`, `settle` (signatures below). Tasks 2-6 use
  exactly these names.

**Out of scope:**
- `domain/digest.py` - `compose_digest` is called per notifier with a filtered `Folded`; it does
  not change.
- `domain/self_report.py` - Task 5 changes `compose_start`; nothing here.

**STOP conditions:**
- `Folded` is not a dataclass that `dataclasses.replace` accepts, or `compose_digest` reads
  `pending` or `recheck_at`;
- importing `domain/self_report.py` from `domain/routing.py` makes an import cycle;
- a step's verification fails twice after one reasonable fix attempt.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_routing.py`. Reuse the builders of `tests/test_digest.py` by copying the few
you need (`_due`, `_short`, `_down`, `_alert`, `_recovered`, `CONTEXT`); do not import from
another test module (`from tests.x` breaks under bare pytest in CI).

```python
"""Which notifier carries which message part, and what a delivery settles."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.routing import (
    DueParts,
    MessagePart,
    MessageRouting,
    NotifierSwitches,
    Routed,
    route_digest,
    settle,
    with_routed_notes,
)
from soundtouch_watchdog.domain.self_report import CorruptReport, SelfNotes

ALL_ON = NotifierSwitches()
NO_ALERTS = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.ALERTS})
NO_RECOVERIES = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.RECOVERIES})
UNREACHABLE_MUTED = NotifierSwitches(muted_kinds=frozenset({FindingKind.UNREACHABLE}))


def test_all_on_carries_every_alerting_kind_and_every_part() -> None:
    assert all(ALL_ON.carries(part) for part in MessagePart)
    assert all(ALL_ON.carries_alert(kind) for kind in FindingKind if kind.alerts)


def test_a_kind_that_never_alerts_is_carried_by_nobody() -> None:
    assert not ALL_ON.carries_alert(FindingKind.UNREGISTERED)


def test_a_muted_kind_is_not_carried_and_neither_is_its_recovery() -> None:
    assert not UNREACHABLE_MUTED.carries_alert(FindingKind.UNREACHABLE)
    assert not UNREACHABLE_MUTED.carries_recovery(FindingKind.UNREACHABLE)
    assert UNREACHABLE_MUTED.carries_alert(FindingKind.SHORT)


def test_a_recovery_needs_the_alert_switch_too() -> None:
    assert not NO_ALERTS.carries_recovery(FindingKind.SHORT)
    assert not NO_RECOVERIES.carries_recovery(FindingKind.SHORT)


def test_the_recovered_note_needs_the_failing_report_switch_too() -> None:
    no_report = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.FAILING_PASSES})
    assert ALL_ON.carries_recovered_note()
    assert not no_report.carries_recovered_note()


def test_a_kind_no_notifier_carries_is_unrouted() -> None:
    routing = MessageRouting(by_notifier={"email": UNREACHABLE_MUTED, "ntfy": NO_ALERTS})
    assert routing.unrouted_kinds() == frozenset({FindingKind.UNREACHABLE})


def test_a_kind_one_notifier_carries_is_routed() -> None:
    routing = MessageRouting(by_notifier={"email": UNREACHABLE_MUTED, "ntfy": ALL_ON})
    assert routing.unrouted_kinds() == frozenset()


def test_an_empty_routing_routes_nothing_away() -> None:
    # check and accept run passes with no notifier: their policy must stay as it is today.
    assert MessageRouting(by_notifier={}).unrouted_kinds() == frozenset()


def test_carriers_lists_the_notifiers_whose_switch_is_on() -> None:
    no_start = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    routing = MessageRouting(by_notifier={"email": no_start, "ntfy": ALL_ON})
    assert routing.carriers(MessagePart.START) == ("ntfy",)


@pytest.mark.parametrize(
    ("switches", "silent"),
    [
        (ALL_ON, False),
        (NotifierSwitches(parts=frozenset()), True),
        (
            NotifierSwitches(
                parts=frozenset({MessagePart.ALERTS}),
                muted_kinds=frozenset(kind for kind in FindingKind if kind.alerts),
            ),
            True,
        ),
        (NotifierSwitches(parts=frozenset({MessagePart.PASSES_COMPLETE_AGAIN})), True),
        (NotifierSwitches(parts=frozenset({MessagePart.RECOVERIES})), True),
    ],
)
def test_sends_nothing_when_no_notifier_carries_anything(switches: NotifierSwitches, silent: bool) -> None:
    assert MessageRouting(by_notifier={"email": switches}).sends_nothing is silent
```

Add the digest tests, built with the copied `_due` (alerts for `_short("kitchen", ...)` and
`_down("hall", ...)`, a recovery for a second short):

```python
def test_route_digest_leaves_out_a_muted_kind_and_says_what_it_carried() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")), _alert(_down(HALL, "Hall")))
    routed = route_digest(UNREACHABLE_MUTED, folded=folded, context=CONTEXT, first_pass=None)
    assert routed.message is not None
    assert "Hall" not in routed.message.body
    assert "Kitchen" in routed.message.body
    assert [key.kind for key in routed.alerts] == [FindingKind.SHORT]


def test_route_digest_with_nothing_carried_composes_no_message() -> None:
    folded = _due(_alert(_down(HALL, "Hall")))
    assert route_digest(UNREACHABLE_MUTED, folded=folded, context=CONTEXT, first_pass=None).message is None


def test_the_first_pass_summary_is_left_out_when_switched_off() -> None:
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.BASELINE_SUMMARY})
    routed = route_digest(off, folded=_due(), context=CONTEXT, first_pass={})
    assert routed.message is None
    assert routed.first_pass is False


def test_notes_follow_their_switches() -> None:
    corrupt = CorruptReport(moved_to="/s/state.json.corrupt", found_at=0)
    notes = SelfNotes(corrupt=corrupt, recovered=True, failed_in_a_row=4)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.CORRUPT_STATE})
    routed = with_routed_notes(Routed(message=None), switches=off, notes=notes, site="home", tz=None)
    assert routed.message is not None
    assert "corrupt" not in routed.message.body
    assert (routed.corrupt, routed.recovered) == (False, True)
```

Add the settling tests (alert keys from `_due`):

```python
def test_a_part_is_settled_when_one_notifier_that_carried_it_took_it() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")))
    key = folded.alerts[0]
    routed = {"email": Routed(message=_MESSAGE, alerts=(key,)), "ntfy": Routed(message=_MESSAGE, alerts=(key,))}
    settled = settle(routed, taken={"ntfy"}, due=DueParts())
    assert settled.alerts == frozenset({key})
    assert settled.complete


def test_a_part_no_carrier_took_stays_due_and_the_delivery_is_incomplete() -> None:
    folded = _due(_alert(_short(KITCHEN, "Kitchen")))
    key = folded.alerts[0]
    settled = settle({"email": Routed(message=_MESSAGE, alerts=(key,))}, taken=set(), due=DueParts())
    assert settled.alerts == frozenset()
    assert not settled.complete


def test_a_due_part_no_notifier_carries_is_settled_at_once() -> None:
    folded = _due(recovered=[_recovered(_short(BATH, "Bath"))])
    key = folded.recoveries[0]
    due = DueParts(recoveries=frozenset({key}), first_pass=True, corrupt=True, recovered=True)
    settled = settle({}, taken=set(), due=due)
    assert settled.recoveries == frozenset({key})
    assert (settled.first_pass, settled.corrupt, settled.recovered, settled.complete) == (True, True, True, True)


def test_a_due_part_a_carrier_failed_to_deliver_stays_owed() -> None:
    folded = _due(recovered=[_recovered(_short(BATH, "Bath"))])
    key = folded.recoveries[0]
    due = DueParts(corrupt=True, first_pass=True, recovered=True, recoveries=frozenset({key}))
    routed = {"email": Routed(message=_MESSAGE, corrupt=True, first_pass=True, recovered=True, recoveries=(key,))}
    settled = settle(routed, taken=set(), due=due)
    assert not settled.corrupt
    assert not settled.first_pass
    assert not settled.recovered
    assert key not in settled.recoveries
    assert not settled.complete


def test_a_carried_recovery_one_carrier_failed_to_deliver_makes_the_delivery_incomplete() -> None:
    folded = _due(recovered=[_recovered(_short(BATH, "Bath"))])
    key = folded.recoveries[0]
    routed = {"email": Routed(message=_MESSAGE, recoveries=(key,))}
    settled = settle(routed, taken=set(), due=DueParts(recoveries=frozenset({key})))
    assert not settled.complete


def test_a_part_another_notifier_carried_and_took_does_not_settle_for_the_one_that_did_not() -> None:
    routed = {"email": Routed(message=_MESSAGE, corrupt=True), "ntfy": Routed(message=_MESSAGE)}
    settled = settle(routed, taken={"ntfy"}, due=DueParts(corrupt=True))
    assert not settled.corrupt
    assert not settled.complete
```

`_MESSAGE` is a module constant `Message(subject="s", body="b", urgent=True)`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_routing.py -q -p no:cacheprovider`
Expected: collection ERROR, `ModuleNotFoundError: No module named 'soundtouch_watchdog.domain.routing'`.

- [ ] **Step 3: Write `domain/routing.py`**

```python
"""Which notifier carries which part of a message, and what a delivery settles.

Every part a pass, a start or a failing streak can make due has a switch per notifier (owner
decisions 2026-10-12): the owner may want recoveries on the phone and not in the inbox. A
notifier gets its own message, composed by the existing composers from only the parts it
carries. A recovery goes only where its alert would go, and the "passes complete again" note only
where the failing report would go, so a channel never hears "fixed" about something it was
never told. A part no notifier carries is settled at once, so nothing stays owed for ever.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from .digest import compose_digest
from .findings import FindingKind
from .self_report import SelfNotes, with_self_notes

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping
    from datetime import tzinfo

    from .digest import DigestContext, Message
    from .policy import Folded
    from .watch import AlertKey, Baseline

__all__ = [
    "DueParts",
    "MessagePart",
    "MessageRouting",
    "NotifierSwitches",
    "Routed",
    "Settled",
    "route_digest",
    "settle",
    "with_routed_notes",
]


class MessagePart(str, Enum):
    """A part of a message that can be switched off per notifier; the value is its TOML key."""

    START = "start"
    CORRUPT_STATE = "corrupt_state"
    ALERTS = "alerts"
    RECOVERIES = "recoveries"
    BASELINE_SUMMARY = "first_pass_summary"
    FAILING_PASSES = "failing_passes"
    PASSES_COMPLETE_AGAIN = "passes_complete_again"


@dataclass(frozen=True, slots=True)
class NotifierSwitches:
    """What one notifier carries.

    Attributes:
        parts: The parts switched on; every part by default.
        muted_kinds: Alert kinds this notifier never carries, nor their recoveries.
    """

    parts: frozenset[MessagePart] = frozenset(MessagePart)
    muted_kinds: frozenset[FindingKind] = frozenset()

    def carries(self, part: MessagePart) -> bool:
        """Whether this notifier's switch for ``part`` is on."""
        return part in self.parts

    def carries_alert(self, kind: FindingKind) -> bool:
        """Whether an alert of ``kind`` goes through this notifier."""
        return kind.alerts and self.carries(MessagePart.ALERTS) and kind not in self.muted_kinds

    def carries_recovery(self, kind: FindingKind) -> bool:
        """Whether a recovery of ``kind`` goes through this notifier: only where its alert would."""
        return self.carries(MessagePart.RECOVERIES) and self.carries_alert(kind)

    def carries_recovered_note(self) -> bool:
        """Whether "passes complete again" goes through this notifier: only where the report would."""
        return self.carries(MessagePart.PASSES_COMPLETE_AGAIN) and self.carries(MessagePart.FAILING_PASSES)

    @property
    def silent(self) -> bool:
        """This notifier carries nothing at all."""
        # A recovery needs its alert and the recovered note needs the failing report, so neither
        # counts as content on its own.
        others = self.parts - {MessagePart.ALERTS, MessagePart.RECOVERIES, MessagePart.PASSES_COMPLETE_AGAIN}
        return not others and not self.carries_recovered_note() and not any(self.carries_alert(k) for k in FindingKind)


@dataclass(frozen=True, slots=True)
class MessageRouting:
    """The switches of every configured notifier, by notifier name.

    Attributes:
        by_notifier: Each configured notifier's switches; a notifier that is not configured has
            no entry.
    """

    by_notifier: Mapping[str, NotifierSwitches]

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_notifier", MappingProxyType(dict(self.by_notifier)))

    def carriers(self, part: MessagePart) -> tuple[str, ...]:
        """The notifiers whose switch for ``part`` is on, in configuration order."""
        return tuple(name for name, switches in self.by_notifier.items() if switches.carries(part))

    def unrouted_kinds(self) -> frozenset[FindingKind]:
        """Alerting kinds no configured notifier carries.

        An empty routing (a command that sends nothing: ``check``, ``accept``) routes nothing
        away, so its passes judge alerts as they always did.
        """
        if not self.by_notifier:
            return frozenset()
        switches = self.by_notifier.values()
        return frozenset(k for k in FindingKind if k.alerts and not any(s.carries_alert(k) for s in switches))

    @property
    def sends_nothing(self) -> bool:
        """No configured notifier carries anything.

        An empty routing - no notifier configured - sends nothing; serve refuses to start without a
        notifier, so callers that report it guard on having one.
        """
        return all(switches.silent for switches in self.by_notifier.values())


@dataclass(frozen=True, slots=True, kw_only=True)
class Routed:
    """One notifier's message and the parts it carries.

    Attributes:
        message: What this notifier is sent; ``None`` when it carries nothing due.
        alerts: The due alerts in it.
        recoveries: The due recoveries in it.
        first_pass: It carries the first-pass summary.
        corrupt: It carries the corrupt-state notice.
        recovered: It carries "passes complete again".
    """

    message: Message | None
    alerts: tuple[AlertKey, ...] = ()
    recoveries: tuple[AlertKey, ...] = ()
    first_pass: bool = False
    corrupt: bool = False
    recovered: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DueParts:
    """What was due besides alerts, so a part no notifier carries can be settled at once.

    Alerts are not here: the policy never makes due a kind no notifier carries.
    """

    recoveries: frozenset[AlertKey] = frozenset()
    first_pass: bool = False
    corrupt: bool = False
    recovered: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Settled:
    """What a delivery settled, part by part.

    Attributes:
        alerts: Alerts one notifier that carried them took.
        recoveries: Recoveries one carrier took, and those no notifier carries.
        first_pass: The first-pass summary is settled.
        corrupt: The corrupt notice is settled.
        recovered: "Passes complete again" is settled.
        complete: Every part that was sent reached at least one notifier.
    """

    alerts: frozenset[AlertKey]
    recoveries: frozenset[AlertKey]
    first_pass: bool
    corrupt: bool
    recovered: bool
    complete: bool


def route_digest(
    switches: NotifierSwitches, *, folded: Folded, context: DigestContext, first_pass: Mapping[str, Baseline] | None
) -> Routed:
    """One notifier's digest: :func:`compose_digest` over only the parts it carries.

    Args:
        switches: The notifier's switches.
        folded: The pass as the alert policy folded it.
        context: Site, accounts, time zone and any service version change.
        first_pass: The last-known-goods while the first-pass summary is due, else ``None``.

    Returns:
        The message (``None`` when it carries nothing due) and the parts in it.
    """
    alerts = tuple(key for key in folded.alerts if switches.carries_alert(key.kind))
    recoveries = tuple(key for key in folded.recoveries if switches.carries_recovery(key.kind))
    summary = first_pass if switches.carries(MessagePart.BASELINE_SUMMARY) else None
    message = compose_digest(replace(folded, alerts=alerts, recoveries=recoveries), context, first_pass=summary)
    return Routed(message=message, alerts=alerts, recoveries=recoveries, first_pass=summary is not None)


def with_routed_notes(
    routed: Routed, *, switches: NotifierSwitches, notes: SelfNotes, site: str, tz: tzinfo | None
) -> Routed:
    """``routed`` with the notes this notifier carries put ahead of its digest (:func:`with_self_notes`).

    Args:
        routed: The notifier's digest.
        switches: The notifier's switches.
        notes: Everything owed about the watchdog itself.
        site: The site's name.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The notifier's message with its notes, and which notes it carries.
    """
    corrupt = notes.corrupt if switches.carries(MessagePart.CORRUPT_STATE) else None
    recovered = notes.recovered and switches.carries_recovered_note()
    kept = SelfNotes(corrupt=corrupt, recovered=recovered, failed_in_a_row=notes.failed_in_a_row)
    message = with_self_notes(routed.message, notes=kept, site=site, tz=tz)
    return replace(routed, message=message, corrupt=corrupt is not None, recovered=recovered)


def settle(routed: Mapping[str, Routed], *, taken: Collection[str], due: DueParts) -> Settled:
    """What a delivery settled: a part one carrier took, or a due part no notifier carries.

    Args:
        routed: Each notifier's message and parts; a ``None`` message was not sent.
        taken: The notifiers that took their message.
        due: What was due besides alerts.

    Returns:
        The settled parts, and whether every part that was sent reached a notifier.
    """
    sides = _Sides(
        sent=tuple(r for r in routed.values() if r.message is not None),
        took=tuple(r for name, r in routed.items() if r.message is not None and name in taken),
    )
    alerts = frozenset(key for r in sides.took for key in r.alerts)
    recoveries = frozenset(key for r in sides.took for key in r.recoveries)
    sent_alerts = frozenset(key for r in sides.sent for key in r.alerts)
    sent_recoveries = frozenset(key for r in sides.sent for key in r.recoveries)
    first_pass = sides.part(lambda r: r.first_pass, was_due=due.first_pass)
    corrupt = sides.part(lambda r: r.corrupt, was_due=due.corrupt)
    recovered = sides.part(lambda r: r.recovered, was_due=due.recovered)
    reached = sent_alerts <= alerts and sent_recoveries <= recoveries
    return Settled(
        alerts=alerts,
        recoveries=recoveries | (due.recoveries - sent_recoveries),
        first_pass=first_pass.settled,
        corrupt=corrupt.settled,
        recovered=recovered.settled,
        complete=reached and all(p.reached for p in (first_pass, corrupt, recovered)),
    )
```

The two private helpers finish the module (`Callable` joins the `TYPE_CHECKING` imports;
`NamedTuple` comes from `typing`):

```python
class _Part(NamedTuple):
    settled: bool  # a carrier took it, or it was due and nobody carried it
    reached: bool  # it was not sent, or a carrier took it


@dataclass(frozen=True, slots=True)
class _Sides:
    sent: tuple[Routed, ...]
    took: tuple[Routed, ...]

    def part(self, has: Callable[[Routed], bool], *, was_due: bool) -> _Part:
        carried = any(has(r) for r in self.sent)
        delivered = any(has(r) for r in self.took)
        return _Part(settled=delivered or (was_due and not carried), reached=delivered or not carried)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_routing.py -q -p no:cacheprovider`
Expected: all passed. Then the five worktree gates.

- [ ] **Step 5: Mutation arms**

With `mutation_arm.py`, each arm one edit, each must turn at least one test RED:
`carries_recovery` without the `carries_alert` clause; `unrouted_kinds` without the empty-routing
guard; `settle` without `due.recoveries - sent_recoveries`; `with_routed_notes` ignoring
`CORRUPT_STATE`.

- [ ] **Step 6: Commit**

```bash
git add src/soundtouch_watchdog/domain/routing.py tests/test_routing.py
git commit -F .bitranox/sdd/rank33-task1-msg.txt src/soundtouch_watchdog/domain/routing.py tests/test_routing.py
```

Message: `feat(domain): message routing per notifier (rank 33, task 1)` plus a body naming the
three rules (recovery follows its alert, recovered note follows the report, an uncarried part is
settled at once).

---

### Task 2: Settings, the shipped file, and the old key's refusal

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (`HeartbeatSettings` :283-304,
  `WatchdogSettings` :560-574, `alert_policy` :778, `pass_config` :792, `serve_config` :828-849)
- Create: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/64-watchdog-messages.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/60-watchdog.toml:149-154`
- Modify: `src/soundtouch_watchdog/application/watch_pass.py` (`PassConfig` :82-98)
- Modify: `src/soundtouch_watchdog/application/serve.py` (`ServeConfig` :194-218, `_announce` :597-610)
- Modify: `src/soundtouch_watchdog/composition/__init__.py:172`
- Modify: `CONFIG.md:139` (companion file list)
- Test: `tests/test_message_settings.py` (new), `tests/test_watchdog_settings.py`,
  `tests/test_deployed_companions.py:57`, `tests/test_serve_loop.py`, `tests/test_heartbeat.py:96`,
  `tests/test_cli_install_service.py:1328-1350`

**Interfaces:**
- Consumes: Task 1's `MessagePart`, `NotifierSwitches`, `MessageRouting`.
- Produces:
  - `MessageSwitchSettings` (pydantic, frozen, `extra="forbid"`) with the eight keys and
    `switches() -> NotifierSwitches`;
  - `MessagesSettings` with `email` and `ntfy: MessageSwitchSettings`;
  - `WatchdogSettings.messages: MessagesSettings`;
  - `message_routing(settings: WatchdogSettings, *, notifiers: Collection[str]) -> MessageRouting`;
  - `pass_config(settings, *, notifiers: Collection[str] = ())` and
    `serve_config(settings, *, notifiers: Collection[str])`;
  - `PassConfig.routing: MessageRouting` (required, keyword-only);
  - `ServeConfig.start_message` is REMOVED; serve reads `config.passes.routing`.

**Out of scope:**
- `application/serve.py` delivery code beyond `_announce`'s one condition - Task 4 and Task 5.
- `domain/policy.py` - Task 3.
- `INSTALL.md` and the install-service help, which describe the forced-on corrupt notice - Task 5,
  which removes that rule; keep them consistent with the code of this task.

**STOP conditions:**
- the defaults-vs-TOML test cannot merge two shipped files without changing what it asserts
  for `60-watchdog.toml`;
- `config-deploy`'s commenting refuses the new file;
- a ValidationError from the `mode="before"` refusal does not reach `error.problems` as one
  `watchdog.heartbeat: ...` line.

- [ ] **Step 1: Write the failing settings tests**

Create `tests/test_message_settings.py`. Drive the real loader where the test is about loading
(`load_watchdog_settings` or `WatchdogSettings.model_validate`), as `tests/test_watchdog_settings.py`
does with its `_problems(**sections)` helper (:83).

```python
"""The per-notifier message switches as the configuration states them."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.cli.config_load import rejection_problems
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, message_routing
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.routing import MessagePart, NotifierSwitches


def _refused(section: dict[str, object]) -> tuple[str, ...]:
    with pytest.raises(ValidationError) as caught:
        WatchdogSettings.model_validate(section)
    return rejection_problems(caught.value, section="watchdog")


def test_every_switch_is_on_by_default() -> None:
    routing = message_routing(WatchdogSettings(), notifiers=("email", "ntfy"))
    assert routing.by_notifier == {"email": NotifierSwitches(), "ntfy": NotifierSwitches()}


def test_a_switch_turned_off_reaches_only_its_notifier() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"email": {"recoveries": False}}})
    routing = message_routing(settings, notifiers=("email", "ntfy"))
    assert not routing.by_notifier["email"].carries(MessagePart.RECOVERIES)
    assert routing.by_notifier["ntfy"].carries(MessagePart.RECOVERIES)


@pytest.mark.parametrize("part", list(MessagePart))
def test_each_key_switches_its_own_part(part: MessagePart) -> None:
    settings = WatchdogSettings.model_validate({"messages": {"ntfy": {part.value: False}}})
    switches = message_routing(settings, notifiers=("ntfy",)).by_notifier["ntfy"]
    assert switches.parts == frozenset(MessagePart) - {part}


def test_muted_kinds_are_read_by_their_value() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"email": {"muted_kinds": ["clock-reset"]}}})
    switches = message_routing(settings, notifiers=("email",)).by_notifier["email"]
    assert switches.muted_kinds == frozenset({FindingKind.CLOCK_RESET})


def test_a_table_for_a_notifier_that_is_not_configured_has_no_effect() -> None:
    settings = WatchdogSettings.model_validate({"messages": {"ntfy": {"alerts": False}}})
    assert set(message_routing(settings, notifiers=("email",)).by_notifier) == {"email"}


def test_an_unknown_kind_is_refused_by_its_key() -> None:
    [line] = _refused({"messages": {"email": {"muted_kinds": ["unreachabel"]}}})
    assert line.startswith("watchdog.messages.email.muted_kinds.0:")


def test_a_kind_that_never_alerts_is_refused_as_nothing_to_mute() -> None:
    [line] = _refused({"messages": {"email": {"muted_kinds": ["unregistered"]}}})
    assert "never alert" in line


def test_an_unknown_switch_is_refused() -> None:
    [line] = _refused({"messages": {"email": {"alert": False}}})
    assert line.startswith("watchdog.messages.email.alert:")


def test_the_old_start_message_key_is_refused_naming_the_new_one() -> None:
    [line] = _refused({"heartbeat": {"start_message": False}})
    assert line == (
        "watchdog.heartbeat: start_message has moved: set start in [watchdog.messages.email] and "
        "[watchdog.messages.ntfy] instead"
    )
```

Add to `tests/test_cli_check.py` beside `test_a_misspelt_setting_is_a_config_error_naming_the_key`
(:143) an end-to-end arm: a `config.toml` holding `[watchdog.heartbeat] start_message = false`
makes `check --json` exit 78 with `error.problems[0].message` containing
`set start in [watchdog.messages.email]`. Copy the setup of the test at :143.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/pytest tests/test_message_settings.py tests/test_cli_check.py -q -p no:cacheprovider`
Expected: ImportError on `message_routing`; the CLI arm fails on the message (today it says
"Extra inputs are not permitted").

- [ ] **Step 3: Add the models and the refusal to `watchdog.py`**

Beside the other section models (after `NtfySettings`):

```python
class MessageSwitchSettings(BaseModel, frozen=True, extra="forbid"):
    """Which messages one notifier is sent; every switch on by default."""

    start: bool = True
    corrupt_state: bool = True
    alerts: bool = True
    recoveries: bool = True
    first_pass_summary: bool = True
    failing_passes: bool = True
    passes_complete_again: bool = True
    muted_kinds: tuple[FindingKind, ...] = ()

    @field_validator("muted_kinds")
    @classmethod
    def _alerting_kinds_only(cls, value: tuple[FindingKind, ...]) -> tuple[FindingKind, ...]:
        # FindingKind.alerts is the one statement of which kinds ever alert.
        silent = [kind.value for kind in value if not kind.alerts]
        if silent:
            raise ValueError(f"{', '.join(silent)} never alert, so there is nothing to mute")
        return value

    def switches(self) -> NotifierSwitches:
        """These settings as the domain's switches."""
        on = {
            MessagePart.START: self.start,
            MessagePart.CORRUPT_STATE: self.corrupt_state,
            MessagePart.ALERTS: self.alerts,
            MessagePart.RECOVERIES: self.recoveries,
            MessagePart.BASELINE_SUMMARY: self.first_pass_summary,
            MessagePart.FAILING_PASSES: self.failing_passes,
            MessagePart.PASSES_COMPLETE_AGAIN: self.passes_complete_again,
        }
        return NotifierSwitches(
            parts=frozenset(p for p, is_on in on.items() if is_on), muted_kinds=frozenset(self.muted_kinds)
        )


class MessagesSettings(BaseModel, frozen=True, extra="forbid"):
    """The message switches, one table per notifier."""

    email: MessageSwitchSettings = Field(default_factory=MessageSwitchSettings)
    ntfy: MessageSwitchSettings = Field(default_factory=MessageSwitchSettings)
```

In `HeartbeatSettings`, delete `start_message: bool = True` and the docstring sentence about
the start message, and add:

```python
@model_validator(mode="before")
@classmethod
def _start_message_moved(cls, data: object) -> object:
    # The start message is a message like the others now; a bare "extra input" would not say where it went.
    if isinstance(data, dict) and "start_message" in cast("dict[str, object]", data):
        raise ValueError(
            "start_message has moved: set start in [watchdog.messages.email] and [watchdog.messages.ntfy] instead"
        )
    return data
```

Add
`messages: MessagesSettings = Field(default_factory=MessagesSettings)` to `WatchdogSettings`
after `ntfy`, and the builder:

```python
def message_routing(settings: WatchdogSettings, *, notifiers: Collection[str]) -> MessageRouting:
    """The switches of every configured notifier; a table for one not configured has no effect.

    Args:
        settings: The watchdog settings.
        notifiers: The names of the configured notifiers, in their order.

    Returns:
        The routing serve sends by.

    Raises:
        ValueError: A notifier has no messages table (a new notifier added without one).
    """
    tables = {"email": settings.messages.email, "ntfy": settings.messages.ntfy}
    unknown = [name for name in notifiers if name not in tables]
    if unknown:
        raise ValueError(f"no [watchdog.messages] table for notifier(s) {', '.join(unknown)}")
    return MessageRouting(by_notifier={name: tables[name].switches() for name in notifiers})
```

`pass_config(settings, *, notifiers: Collection[str] = ())` adds
`routing=message_routing(settings, notifiers=notifiers)` to the `PassConfig(...)` it returns.
`serve_config(settings, *, notifiers: Collection[str])` passes `notifiers` to `pass_config` and
drops `start_message=`. Update both doctests.

- [ ] **Step 4: Thread the names through the callers**

- `application/watch_pass.py` `PassConfig`: add `routing: MessageRouting` (keyword-only,
  required) with a docstring line.
- `application/serve.py` `ServeConfig`: delete `start_message` and its docstring lines (208-209,
  217). In `_announce` replace line 599 with
  `if not self._config.passes.routing.carriers(MessagePart.START) and opening.notice is None:`.
  The corrupt notice stays forced on here until Task 5.
- `composition/__init__.py:172`: `serve_config(settings, notifiers=[n.name for n in notifiers])`.
- `tests/test_serve_loop.py`: `Rig.loop` (:158) builds `serve_config(self.settings,
  notifiers=[n.name for n in notifiers])`; :651 and :752 pass `notifiers=("email", "ntfy")`;
  every `HeartbeatSettings(start_message=...)` becomes a `messages=` setting. Give `_settings`
  (:98-117) a keyword `messages: MessagesSettings | None = None`; `None` means both `start`
  switches off (today's base sets `start_message=False`):
  `MessagesSettings.model_validate({"email": {"start": False}, "ntfy": {"start": False}})`.
  `_started_rig(site, tmp_path, *, start_message=True)` (:996) becomes
  `_started_rig(site, tmp_path, *, messages: MessagesSettings | None = None)` and puts
  `messages or MessagesSettings()` (every switch on) into its `model_copy(update=...)` in place of
  `heartbeat`; its callers that passed `start_message=False` pass
  `messages=MessagesSettings.model_validate({"email": {"start": False}, "ntfy": {"start": False}})`.
- `tests/test_heartbeat.py:96`: drop `start_message=True`.
- `tests/test_cli_install_service.py:1328-1350`: `_serve_settings(..., start_message)` sets the
  two `start` switches instead; `serve_config(settings, notifiers=...)` at :1350.
- `tests/test_watchdog_settings.py:230-232`: the test asserts `start` is on for both notifiers.
- `tests/test_watchdog_settings.py` defaults test (:111): read and merge `60-watchdog.toml` and
  `64-watchdog-messages.toml` (`rtoml.load` each, then a recursive merge of their `watchdog`
  tables) before comparing with `WatchdogSettings().model_dump()`. Keep `DEFAULTS_FILE` and add
  `MESSAGES_FILE`.
- `tests/test_deployed_companions.py:57`: add `"64-watchdog-messages.toml"` to the list.

- [ ] **Step 5: Write the shipped files**

`defaultconfig.d/64-watchdog-messages.toml`, every value on one line (`config-deploy` refuses a
multi-line array):

```toml
# ==============================================================================
# Watchdog messages - which messages each notifier is sent
# ==============================================================================
#
# One table per notifier. A switch turned off leaves that part out of that notifier's message
# only; the other notifier still gets it. When no notifier carries a part, it is settled at once
# (the pass's log line still records it), and an alert kind no notifier carries is still found
# and logged but never held, alerted or recovered. test-alert ignores these switches.
#
# Environment Variable: SOUNDTOUCH_WATCHDOG___WATCHDOG__MESSAGES__EMAIL__RECOVERIES=false
# .env: WATCHDOG__MESSAGES__EMAIL__RECOVERIES=false
#
[watchdog.messages.email]
# Purpose: On serve's start, say how long the watchdog was not running. serve exits 75 when no
#          notifier it sent the start message to took it; with start off everywhere, no start
#          message is sent and nothing is checked at start.
# Type: boolean
start = true

# Purpose: A corrupt state file was moved aside and every last-known-good is taken anew
# Type: boolean
corrupt_state = true

# Purpose: Faults that passed their threshold and confirm hold
# Type: boolean
alerts = true

# Purpose: An alerted fault has cleared; sent only where its alert would be sent
# Type: boolean
recoveries = true

# Purpose: Until every speaker has a last-known-good, what is held so far
# Type: boolean
first_pass_summary = true

# Purpose: Several passes in a row failed (the watchdog itself is in trouble)
# Type: boolean
failing_passes = true

# Purpose: Passes complete again after that report; sent only where the report would be sent
# Type: boolean
passes_complete_again = true

# Purpose: Alert kinds this notifier never sends, nor their recoveries. notifier-failing is
#          reported through the OTHER notifiers; muting it on the only working one silences it.
# Type: list of finding kinds such as "unreachable", "clock-reset"; not unregistered or
#       absolute-location, which never alert
muted_kinds = []

[watchdog.messages.ntfy]
# The same switches for ntfy; see [watchdog.messages.email] above.
start = true
corrupt_state = true
alerts = true
recoveries = true
first_pass_summary = true
failing_passes = true
passes_complete_again = true
muted_kinds = []
```

`60-watchdog.toml:149-154`: delete the `start_message` key and its comment; leave
`[watchdog.heartbeat]` with `secret_url` and `timeout_s`, and add one comment line:
`# The start message moved to [watchdog.messages.<notifier>] start (64-watchdog-messages.toml).`
`CONFIG.md:139`: add `64-watchdog-messages.toml` to the companion list.

- [ ] **Step 6: Run the tests, then the gates**

Run: `.venv/bin/pytest tests/test_message_settings.py tests/test_watchdog_settings.py tests/test_deployed_companions.py tests/test_serve_loop.py tests/test_cli_check.py tests/test_documented_config_examples.py -q -p no:cacheprovider`
Expected: all passed. Then the five worktree gates; `grep -rn start_message src tests` lists only
the refusal and its tests.

- [ ] **Step 7: Mutation arms**

Each must RED a test: drop the refusal validator; drop `_alerting_kinds_only`; map `RECOVERIES`
to `self.alerts` in `switches()`; make `message_routing` include every table whatever
`notifiers` says.

- [ ] **Step 8: Commit** every file of this task by path:
`feat(config): per-notifier message switches; start_message refused (rank 33, task 2)`.

---

### Task 3: An alert kind no notifier carries never becomes due

**Files:**
- Modify: `src/soundtouch_watchdog/domain/policy.py` (`AlertPolicy` :51-84, `_arm` :312-326)
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (`alert_policy` :778-789, `pass_config`)
- Test: `tests/test_policy.py`, `tests/test_watch_pass.py`

**Interfaces:**
- Consumes: Task 2's `pass_config(settings, *, notifiers)` and `message_routing`; Task 1's
  `MessageRouting.unrouted_kinds()`.
- Produces: `AlertPolicy.unrouted: frozenset[FindingKind] = frozenset()`;
  `alert_policy(settings, *, unrouted: frozenset[FindingKind] = frozenset())`.

**Out of scope:**
- `FindingKind.alerts` and `_SILENT` (`domain/findings.py:70-77, 164`) - a silent kind never
  alerts anywhere; an unrouted kind only because of this site's switches. Keep them apart.
- `_absent` and `_found` - an already alerted key of a kind that became unrouted keeps its
  recovery; serve settles that recovery at once because nobody carries it (Task 4).

**STOP conditions:**
- an unrouted kind's key still shows up in `Folded.pending` or gives `recheck_at` after the
  change;
- `check` or `accept` change behaviour (their passes run with no notifier, so `unrouted` must be
  empty there).

- [ ] **Step 1: Write the failing policy tests** in `tests/test_policy.py`, with its `_policy`,
  `_pass` and constants (:32-63):

```python
def test_an_unrouted_kind_is_counted_but_never_held_or_made_due() -> None:
    policy = replace(_policy(hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    keys: Mapping[AlertKey, KeyState] = {}
    for step in range(5):
        folded = _pass(keys, UNREACHABLE_ONE, now=step * 600, policy=policy)
        keys = folded.keys
    assert folded.keys[AlertKey.of(UNREACHABLE_ONE)].streak == 5
    assert (folded.alerts, folded.pending, folded.recheck_at) == ((), (), None)


def test_a_kind_that_becomes_unrouted_while_held_drops_its_hold() -> None:
    held = _pass({}, UNREACHABLE_ONE, now=0, policy=_policy(unreachable=1, hold_s=HOLD_S))
    assert held.pending
    unrouted = replace(_policy(unreachable=1, hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    folded = _pass(held.keys, UNREACHABLE_ONE, now=600, policy=unrouted)
    assert folded.keys[AlertKey.of(UNREACHABLE_ONE)].confirm_at is None
    assert folded.pending == ()


def test_a_kind_routed_again_goes_through_the_hold_and_alerts() -> None:
    unrouted = replace(_policy(unreachable=1, hold_s=HOLD_S), unrouted=frozenset({FindingKind.UNREACHABLE}))
    quiet = _pass({}, UNREACHABLE_ONE, now=0, policy=unrouted)
    routed = _policy(unreachable=1, hold_s=HOLD_S)
    held = _pass(quiet.keys, UNREACHABLE_ONE, now=600, policy=routed)
    assert held.pending and not held.alerts
    due = _pass(held.keys, UNREACHABLE_ONE, now=600 + HOLD_S, policy=routed)
    assert [key.kind for key in due.alerts] == [FindingKind.UNREACHABLE]
```

If `_policy` cannot take `unrouted`, use `dataclasses.replace` as above; do not widen `_policy`.
Add to `tests/test_watch_pass.py` one end-to-end arm: with
`pass_config(settings, notifiers=("email",))`, `thresholds.service_down = 1`,
`messages.email.muted_kinds = ["service-down"]` and `home_site.service_up = False`, three passes
in a row (the file's `_pass` helper, `at=NOW`, `NOW + STEP`, `NOW + 2 * STEP`) leave
`outcome.folded.alerts` empty every time while each pass's log record counts `service-down` in
`pass_findings` (`_pass_records(caplog)`, :126).

- [ ] **Step 2: Run to verify they fail**: `TypeError: ... unexpected keyword argument 'unrouted'`
  (or `replace` refusing the field).

- [ ] **Step 3: Implement**

In `AlertPolicy` add the field after `confirm_hold_s`:

```python
    unrouted: frozenset[FindingKind] = frozenset()
```

with an `Attributes:` line: "Alerting kinds no configured notifier carries: found and counted,
never held or due." In `_arm` replace the first guard:

```python
    if kind in this.policy.unrouted:
        # Nobody would be told: hold nothing, so no recheck pass runs for it and switching it
        # back on starts its hold afresh.
        return replace(state, confirm_at=None), False
    if not kind.alerts or state.streak < needed or _cooling(state, this):
        return state, False
```

`alert_policy(settings, *, unrouted=frozenset())` passes it through; `pass_config` builds
`routing` first and calls `alert_policy(settings, unrouted=routing.unrouted_kinds())`.

- [ ] **Step 4: Run the tests, then the gates.**
- [ ] **Step 5: Mutation arms**: return `state` (not the cleared one) for an unrouted kind; drop
  the `unrouted=` in `pass_config`.
- [ ] **Step 6: Commit**: `feat(policy): an alert kind no notifier carries never becomes due (rank 33, task 3)`.

---

### Task 4: Each notifier is sent its own pass message, each part recorded by who carried it

**Files:**
- Modify: `src/soundtouch_watchdog/application/delivery.py` (`deliver` :72-93)
- Modify: `src/soundtouch_watchdog/application/watch_pass.py` (`PassOutcome` :101-130, `_Judged`
  :141, `_judge` :208-234, `_message` :263-274, `log_pass` :313)
- Modify: `src/soundtouch_watchdog/application/serve.py` (`recorded_state` :303-355, `_deliver`
  :670-700, `_with_notes` :715-719, `_record` :721-746)
- Test: `tests/test_delivery.py`, `tests/test_watch_pass.py`, `tests/test_serve_loop.py`

**Interfaces:**
- Consumes: Task 1's `Routed`, `route_digest`, `with_routed_notes`, `DueParts`, `settle`,
  `Settled`; Task 2's `PassConfig.routing`.
- Produces:
  - `deliver_each(messages: Mapping[str, Message], notifiers: Sequence[Notifier]) -> Delivery`:
    sends each notifier named in `messages` its own message, skips the others (no outcome for
    them); `deliver(message, notifiers)` becomes
    `deliver_each({n.name: message for n in notifiers}, notifiers)`.
  - `PassOutcome.routed: Mapping[str, Routed]` REPLACES `PassOutcome.message`.
  - `recorded_state(loaded, outcome, delivery, *, settled: Settled | None, configured, at, failing, notice)`.

**Out of scope:**
- `_announce`, `_record_start`, `started_state`, `_report_failing` - Task 5.
- `alert_trial` - `test-alert` sends through every notifier on purpose and keeps `deliver`.

**STOP conditions:**
- `test_watch_pass.py` needs more than the mechanical `outcome.message` rewrite below;
- an alert is due that no notifier carries (Task 3's invariant broke): `settle` would leave it
  due for ever.

- [ ] **Step 1: Snapshot, then the mechanical test rewrite.** Commit the worktree first
  (`snapshot-before-bulk-rewrite`). In `tests/test_watch_pass.py` add

```python
def _message(outcome: PassOutcome) -> Message | None:
    return outcome.routed["email"].message
```

  make `_pass` (:69) build `pass_config(settings, notifiers=("email",))`, and replace each
  `outcome.message` with `_message(outcome)` (41 sites; count them before and after with
  `grep -c`). Use a script that replaces the exact token and asserts the count. Do not hand-edit.

- [ ] **Step 2: Write the failing serve tests** in `tests/test_serve_loop.py`. They use the
  existing `Rig`, `SpyNotifier`, `SpyHeartbeat`, `ClockedStop`, `_passes(caplog)` and
  `_ntfy_failed(rig, n)` (:1153), and the pattern of
  `test_a_delivered_alert_is_recorded_at_the_clock_after_its_delivery` (:365): with
  `service_down=1` and `home_site.service_up = False` the first pass makes `service-down` due at
  once, and the first-pass summary is not due while the service is down. Widen `_rig` (:182) to
  `_rig(site, tmp_path, *, messages: MessagesSettings | None = None, **settings: int)` and pass
  `messages` into `_settings` (Task 2 gave it the keyword). Place these after `_ntfy_failed`.

```python
SERVICE_DOWN = AlertKey(FindingKind.SERVICE_DOWN, "service")
NO_SUMMARY: dict[str, object] = {"first_pass_summary": False}


def _messages(email: dict[str, object] | None = None, ntfy: dict[str, object] | None = None) -> MessagesSettings:
    # start off unless asked for, as the base _settings has it: these tests count pass messages.
    return MessagesSettings.model_validate(
        {"email": {"start": False, **(email or {})}, "ntfy": {"start": False, **(ntfy or {})}}
    )


def _service_up(site: FakeSite) -> None:
    site.service_up = True


def _not_alerted(rig: Rig) -> bool:
    state = rig.state().watch.keys.get(SERVICE_DOWN)
    return state is None or not state.alerted


def test_a_recovery_switched_off_for_email_still_reaches_ntfy(home_site: FakeSite, tmp_path: Path) -> None:
    messages = _messages({"recoveries": False, **NO_SUMMARY}, NO_SUMMARY)
    rig = _rig(home_site, tmp_path, service_down=1, messages=messages)
    home_site.service_up = False
    email = SpyNotifier("email")
    ntfy = SpyNotifier("ntfy", on_send=lambda _m: _service_up(home_site))
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=1))
    assert [m.urgent for m in email.sent] == [True]  # the alert only
    assert [m.urgent for m in ntfy.sent] == [True, False]  # the alert, then its recovery
    assert _not_alerted(rig)


def test_a_notifier_with_nothing_to_carry_is_sent_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages({"alerts": False}))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == []
    assert len(ntfy.sent) == 1


def test_a_kind_muted_for_email_alerts_through_ntfy_only(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages({"muted_kinds": ["service-down"]}))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert email.sent == []
    assert "service-down" in ntfy.sent[0].body
    assert rig.state().watch.keys[SERVICE_DOWN].alerted


def test_a_kind_muted_everywhere_is_counted_never_held_and_never_sent(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    muted: dict[str, object] = {"muted_kinds": ["service-down"]}
    rig = _rig(home_site, tmp_path, service_down=1, hold_s=300, messages=_messages(muted, muted))
    home_site.service_up = False
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=2))
    assert email.sent == [] == ntfy.sent
    assert [kind for kind, _ in _passes(caplog)] == ["station", "site", "site"]  # no recheck pass
    key = rig.state().watch.keys[SERVICE_DOWN]
    assert (key.streak, key.alerted, key.confirm_at) == (3, False, None)


def test_an_alert_one_carrier_took_is_recorded_and_the_heartbeat_follows(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1)
    home_site.service_up = False
    heartbeat = SpyHeartbeat()
    notifiers = (SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy"))
    rig.loop(*notifiers, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    assert rig.state().watch.keys[SERVICE_DOWN].alerted
    assert heartbeat.beats == 1


def test_an_alert_only_a_failing_notifier_carried_stays_due_and_stops_the_heartbeat(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(None, {"alerts": False}))
    home_site.service_up = False
    heartbeat = SpyHeartbeat()
    ntfy = SpyNotifier("ntfy")
    rig.loop(SpyNotifier("email", fails_with="refused"), ntfy, heartbeat=heartbeat).run(ClockedStop(rig.clock, waits=0))
    assert ntfy.sent == []
    assert _not_alerted(rig)
    assert heartbeat.beats == 0


def test_a_recovery_no_notifier_carries_is_settled_at_once(home_site: FakeSite, tmp_path: Path) -> None:
    no_recovery = {"recoveries": False, **NO_SUMMARY}
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(no_recovery, no_recovery))
    home_site.service_up = False
    email = SpyNotifier("email", on_send=lambda _m: _service_up(home_site))
    ntfy = SpyNotifier("ntfy")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=2))
    assert (len(email.sent), len(ntfy.sent)) == (1, 1)  # the alert; no recovery, and none owed later
    assert _not_alerted(rig)


def test_a_notifier_sent_nothing_keeps_its_failing_streak(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, service_down=1, messages=_messages(None, {"alerts": False}))
    _ntfy_failed(rig, 2)
    home_site.service_up = False
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy")).run(ClockedStop(rig.clock, waits=0))
    assert rig.state().notifier_health.streaks["ntfy"].failures == 2
```

  Check the field names `NotifierHealth.streaks` and `NotifierStreak.failures` against
  `domain/notify.py:82-119` and use what is there. In `tests/test_delivery.py`, beside its
  `deliver` tests:

```python
def test_deliver_each_sends_each_notifier_its_own_message_and_tries_no_other() -> None:
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    first = Message(subject="a", body="a", urgent=True)
    delivery = deliver_each({"email": first}, (email, ntfy))
    assert email.sent == [first]
    assert ntfy.sent == []
    assert set(delivery.outcomes) == {"email"}
```

- [ ] **Step 3: Run them to verify they fail** (the routing is ignored, so email still gets the
  recovery).

- [ ] **Step 4: Implement `deliver_each`** in `delivery.py`, moving `deliver`'s body into it:

```python
def deliver_each(messages: Mapping[str, Message], notifiers: Sequence[Notifier]) -> Delivery:
    """Send each notifier named in ``messages`` its own message; the others are not tried.

    Args:
        messages: The message for each notifier that is sent one, by notifier name.
        notifiers: Every configured notifier; their names must be unique.

    Returns:
        Each tried notifier's outcome, in configuration order.

    Raises:
        ValueError: Two notifiers share a name.
    """
    _check_unique(notifiers)
    outcomes = {n.name: _sent(n, messages[n.name]) for n in notifiers if n.name in messages}
    delivery = Delivery(outcomes)
    _log(delivery)
    return delivery


def deliver(message: Message, notifiers: Sequence[Notifier]) -> Delivery:
    """Send ``message`` through every notifier (:func:`deliver_each` with one message for all)."""
    return deliver_each({notifier.name: message for notifier in notifiers}, notifiers)
```

  `_check_unique` is the duplicate-name check now at :86-89, moved into a helper. Keep `deliver`'s
  existing docstring Examples on whichever function they describe.

- [ ] **Step 5: Compose per notifier in `watch_pass.py`.** Rename `_message` to `_routed`:

```python
def _routed(site: SiteReading, state: StoredState, folded: Folded, *, this: _Pass) -> Mapping[str, Routed]:
    baselines = state.watch.baselines
    context = DigestContext(
        site=this.config.site,
        accounts=_accounts(site, baselines),
        tz=this.config.tz,
        version_change=state.version_change,
    )
    # While the first-pass summary is owed, every message says what is held as last-known-good
    # (decision 11), so an install that starts broken is seen even if the first message was lost.
    taken = dict(baselines) if state.first_pass_summary.due else None
    routing = this.config.routing.by_notifier
    return {
        name: route_digest(switches, folded=folded, context=context, first_pass=taken)
        for name, switches in routing.items()
    }
```

  `_Judged.message` and `PassOutcome.message` become `routed: Mapping[str, Routed]`;
  `log_pass` reports `"pass_message_due": any(r.message is not None for r in outcome.routed.values())`.
  Update the module docstring (:7) to say the caller sends each notifier its routed message.

- [ ] **Step 6: Deliver and record per part in `serve.py`.**

```python
    def _deliver(self, outcome: PassOutcome, guard: PassGuard) -> None:
        self._join(outcome.state.failing_passes)
        carried = self._owed(outcome)
        routed = self._with_notes(outcome.routed, carried)
        messages = {name: r.message for name, r in routed.items() if r.message is not None}
        delivery = None
        if messages:
            # Every notifier may take its whole budget: the deadline grows by their sum first.
            self._for_delivery(guard)
            delivery = deliver_each(messages, self._ports.notifiers)
        settled = settle(routed, taken=_taken(delivery), due=_due(outcome, carried))
        if carried.recovery and settled.recovered:
            # The owner was told passes complete again (or nobody is to be): every streak so far
            # is settled, whether the record below is saved or not.
            self._failing = FailingPasses()
        self._record_and_beat(outcome, delivery, settled, guard, notice=carried.notice)
```

  with module helpers

```python
def _taken(delivery: Delivery | None) -> frozenset[str]:
    return frozenset() if delivery is None else frozenset(n for n, o in delivery.outcomes.items() if o.ok)


def _due(outcome: PassOutcome, carried: Carried) -> DueParts:
    return DueParts(
        recoveries=frozenset(outcome.folded.recoveries),
        first_pass=outcome.first_pass_summary_since is not None,
        corrupt=carried.notice is not None,
        recovered=carried.recovery,
    )
```

  `_record_and_beat` holds the rest of today's `_deliver` (:684-700) with two changes: the
  record runs when `delivery is not None`, or `settled` settled anything (`settled.recoveries`,
  `settled.first_pass`, `settled.corrupt`, `settled.recovered`), or the failing count is stale;
  and `beat = recorded is not False and settled.complete`. Log `pass_delivered` as
  `None if delivery is None else delivery.delivered` as today.

  `_with_notes(routed, carried)` builds today's `SelfNotes` once and returns
  `{name: with_routed_notes(r, switches=routing[name], notes=notes, site=passes.site, tz=passes.tz) for name, r in routed.items()}`
  with `routing = self._config.passes.routing.by_notifier`.

  `recorded_state` takes `settled: Settled | None` and replaces the single `took` flag:

```python
state = dataclasses.replace(loaded, failing_passes=failing)
if settled is None:
    return state
keys = record_delivery(loaded.watch.keys, outcome.folded, alerts=settled.alerts, recoveries=settled.recoveries, now=at)
state = dataclasses.replace(state, watch=dataclasses.replace(loaded.watch, keys=keys))
if delivery is not None:
    state = _learnt(state, delivery, configured=configured)
if settled.first_pass and outcome.first_pass_summary_since is not None:
    state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
if settled.corrupt and notice is not None:
    state = state.corrupt_notice_delivered(notice)
return state
```

  Update its docstring: each part is settled when one notifier that carried it took it, or
  when no notifier carries it. `_record` passes `settled` through.

- [ ] **Step 7: Run the tests, then the gates.** The existing heartbeat tests (:1812-1931) and
  first-pass tests (:374, :1933) must pass unchanged in what they assert.
- [ ] **Step 8: Mutation arms**: `_taken` returning every sent name; `settle` called with
  `due=DueParts()`; `beat` back to `delivery.delivered`; `route_digest` given `NotifierSwitches()`
  instead of the notifier's switches.
- [ ] **Step 9: Commit**: `feat(serve): one message per notifier, each part recorded by its carriers (rank 33, task 4)`.

---

### Task 5: The start message and the failing-pass report are routed; the corrupt notice can be switched off

**Files:**
- Modify: `src/soundtouch_watchdog/domain/self_report.py` (`compose_start` :93-117)
- Modify: `src/soundtouch_watchdog/domain/routing.py` (add `route_start`)
- Modify: `src/soundtouch_watchdog/application/serve.py` (module docstring :56-66, `_announce`
  :597-610, `_record_start` :612-626, `_delivered_or_end` :628-635, `started_state` :358-380,
  `_report_failing` :796-813)
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/install_service.py:135-136` and
  `INSTALL.md:375-382` together (`tests/test_install_md_help_quotes.py` pins the quote)
- Test: `tests/test_routing.py`, `tests/test_self_report.py` (or wherever `compose_start` is
  tested: `grep -rln compose_start tests`), `tests/test_serve_loop.py` (:1012-1230, :1259-1630),
  `tests/test_cli_serve.py:158`

**Interfaces:**
- Consumes: Task 1's types; Task 4's `deliver_each`, `settle`.
- Produces: `compose_start(start, *, site, tz, report_corrupt: bool = True)`;
  `route_start(switches: NotifierSwitches, *, start: Start, site: str, tz: tzinfo | None) -> Routed`;
  `started_state(loaded, delivery, *, settled: Settled, configured, notice)`.

**Out of scope:**
- `StartMessageUndeliveredError` (`domain/errors.py:439-460`) and serve's exit 75 mapping
  (`adapters/cli/commands/serve.py:79-81`) - the error keeps its shape; only who counts changes.
- The failing report's effect on notifier health: today it teaches nothing (it never calls
  `NotifierHealth.after`) and stays so; widening it is not this change.

**STOP conditions:**
- with `start` on and `corrupt_state` off, the gap line can no longer say why the gap is not
  known without naming the corrupt file;
- a test of the old forced-on rule
  (`test_a_corrupt_state_file_is_reported_at_start_even_with_the_start_message_off`, :1109) is
  needed for anything but the case `corrupt_state` on.

- [ ] **Step 1: Write the failing tests.**

  In `tests/test_routing.py`:

```python
def test_a_start_message_without_the_corrupt_line_still_says_why_the_gap_is_unknown() -> None:
    start = Start(started_at=7200, last_pass_at=None, state_read=True, corrupt=CORRUPT)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.CORRUPT_STATE})
    routed = route_start(off, start=start, site="home", tz=timezone.utc)
    assert routed.message is not None
    assert "its state file was corrupt" in routed.message.body  # the gap line
    assert "moved aside" not in routed.message.body  # the corrupt line
    assert routed.corrupt is False


def test_the_corrupt_notice_alone_when_start_is_off() -> None:
    start = Start(started_at=7200, last_pass_at=None, state_read=True, corrupt=CORRUPT)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    routed = route_start(off, start=start, site="home", tz=timezone.utc)
    assert routed.message is not None and "moved aside" in routed.message.body
    assert routed.corrupt is True


def test_no_start_message_when_neither_is_carried() -> None:
    start = Start(started_at=7200, last_pass_at=3600, state_read=True, corrupt=None)
    off = NotifierSwitches(parts=frozenset(MessagePart) - {MessagePart.START})
    assert route_start(off, start=start, site="home", tz=timezone.utc).message is None
```

  (`CORRUPT = CorruptReport(moved_to="/s/state.json.corrupt", found_at=3600)`.)

  In `tests/test_serve_loop.py`, beside the start tests (:1012-1230), with Task 4's
  `_messages` (every `start` off unless given) and Task 2's `_started_rig(..., messages=...)`:

```python
def test_a_start_message_only_ntfy_carries_ends_serve_when_ntfy_fails(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages(None, {"start": True}))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="HTTP 503")
    with pytest.raises(StartMessageUndeliveredError) as raised:
        rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert raised.value.reasons == {"ntfy": "HTTP 503"}
    assert email.sent == []


def test_a_start_message_email_took_lets_serve_run_and_ntfy_gets_none(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages({"start": True}, None))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy", fails_with="HTTP 503")
    rig.loop(email, ntfy).run(ClockedStop(rig.clock, waits=0))
    assert "started" in email.sent[0].subject
    assert all("started" not in message.subject for message in ntfy.sent)


def test_a_corrupt_state_no_notifier_carries_is_settled_at_start(home_site: FakeSite, tmp_path: Path) -> None:
    quiet: dict[str, object] = {"corrupt_state": False}
    rig = _started_rig(home_site, tmp_path, messages=_messages(quiet, quiet))
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=0))
    assert all("corrupt" not in message.body for message in ntfy.sent)
    assert rig.state().corrupt_notice is None
```

  REPLACE `test_a_corrupt_state_file_is_reported_at_start_even_with_the_start_message_off`
  (:1109): it asserts the forced-on rule the owner's "all mails" request removes; say so in the
  commit message. Its successor keeps the body and changes the setup and the subject:

```python
def test_with_start_off_a_corrupt_state_is_reported_alone_where_it_is_carried(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _started_rig(home_site, tmp_path, messages=_messages())  # start off, corrupt_state on
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    ntfy = SpyNotifier("ntfy")
    rig.loop(ntfy).run(ClockedStop(rig.clock, waits=1))
    notice = ntfy.sent[0]
    assert notice.subject == "[home] soundtouch-watchdog: the state file was corrupt"
    assert f"moved aside to {rig.store.path.with_name(f'state.json.corrupt-{NOW}')}" in notice.body
    assert notice.urgent
    assert all("corrupt" not in message.body for message in ntfy.sent[1:])
    assert rig.state().corrupt_notice is None
```

  Beside the failing-report tests (:1259-1630), with `_failing_first` (:1236) and `_kinds`
  (:1460):

```python
def test_a_failing_report_off_for_email_reaches_ntfy_and_so_does_its_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, messages=_messages({"failing_passes": False}))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, open_site=_failing_first(rig, 3, error="down")).run(ClockedStop(rig.clock, waits=3))
    # email keeps passes_complete_again on, but carries no report, so no "complete again" either.
    assert _kinds(email) == ["other"]
    assert _kinds(ntfy) == ["report", "recovery"]


def test_a_failing_report_no_notifier_carries_is_not_marked_and_owes_no_recovery(
    home_site: FakeSite, tmp_path: Path
) -> None:
    off: dict[str, object] = {"failing_passes": False}
    rig = _rig(home_site, tmp_path, messages=_messages(off, off))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, open_site=_failing_first(rig, 3, error="down")).run(ClockedStop(rig.clock, waits=3))
    assert _kinds(email) == ["other"] == _kinds(ntfy)
    assert rig.state().failing_passes == FailingPasses()
```

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: `compose_start` and `route_start`.** In `compose_start` add the keyword
  `report_corrupt: bool = True` and append the corrupt line and subject part only when
  `start.corrupt is not None and report_corrupt`; `urgent` follows the same condition. The gap
  line keeps reading `start.corrupt`. In `domain/routing.py`:

```python
def route_start(switches: NotifierSwitches, *, start: Start, site: str, tz: tzinfo | None) -> Routed:
    """One notifier's start message: the gap where ``start`` is on, the corrupt notice where it is carried.

    Args:
        switches: The notifier's switches.
        start: What this start knows about the time before it.
        site: The site's name.
        tz: The zone times are shown in; ``None`` for the host's own.

    Returns:
        The message (``None`` when the notifier carries neither) and whether it reports the corrupt state.
    """
    corrupt = start.corrupt is not None and switches.carries(MessagePart.CORRUPT_STATE)
    if switches.carries(MessagePart.START):
        return Routed(message=compose_start(start, site=site, tz=tz, report_corrupt=corrupt), corrupt=corrupt)
    if corrupt:
        notes = SelfNotes(corrupt=start.corrupt)
        return Routed(message=with_self_notes(None, notes=notes, site=site, tz=tz), corrupt=True)
    return Routed(message=None)
```

  Add `route_start` to `__all__`; import `Start` and `compose_start` from `.self_report`.

- [ ] **Step 4: Route the start in `serve.py`.**

```python
    def _announce(self, opening: _Opening, guard: PassGuard) -> None:
        # The start message, before any pass: the gap and a corrupt state, each where its switch is on.
        passes = self._config.passes
        start = Start(
            started_at=self._ports.clock.now(),
            last_pass_at=opening.last_pass_at,
            state_read=opening.read,
            corrupt=_report(opening.notice),
        )
        routed = {
            name: route_start(switches, start=start, site=passes.site, tz=passes.tz)
            for name, switches in passes.routing.by_notifier.items()
        }
        messages = {name: r.message for name, r in routed.items() if r.message is not None}
        settled = settle(routed, taken=frozenset(), due=DueParts(corrupt=opening.notice is not None))
        if not messages:
            if settled.corrupt and opening.notice is not None:
                self._record_start(None, settled, opening.notice, guard)
            return
        self._for_delivery(guard)
        delivery = self._delivered_or_end(messages)
        settled = settle(routed, taken=_taken(delivery), due=DueParts(corrupt=opening.notice is not None))
        self._record_start(delivery, settled, opening.notice, guard)
```

  If this exceeds the size limits, split the two `settle` calls into a helper. `_delivered_or_end(messages)`
  calls `deliver_each(messages, self._ports.notifiers)` and raises when no outcome is ok; the
  reasons come from `delivery.outcomes`, which holds only the notifiers sent to.
  `_record_start(delivery: Delivery | None, settled: Settled, notice: CorruptNotice | None, guard: PassGuard)`
  passes both on; `started_state(loaded, delivery: Delivery | None, *, settled, configured, notice)`
  learns from `delivery` when it is not `None` and clears the notice when `settled.corrupt`. Rewrite the module docstring
  bullet (:56-66) to state the routed rule; delete "and whenever a corrupt state is owed".

- [ ] **Step 5: Route the failing report.**

```python
    def _report_failing(self, exc: Exception, guard: PassGuard, *, persist: bool) -> None:
        carriers = self._config.passes.routing.carriers(MessagePart.FAILING_PASSES)
        if not carriers:
            # Nobody is to be told, so nothing is marked and no "passes complete again" is owed.
            return
        message = compose_failing(
            site=self._config.passes.site, consecutive=self._failing.consecutive, error=_describe(exc)
        )
        try:
            self._for_delivery(guard)
            delivery = deliver_each(dict.fromkeys(carriers, message), self._ports.notifiers)
        except Exception as report_exc:
            # The report must not end the loop: the pass is already counted as failing.
            logger.error("the failing-pass report could not be sent: %s", _describe(report_exc))
            return
        if not delivery.delivered:
            logger.warning("the failing-pass report was delivered by no notifier; the next failing pass sends it again")
            return
        self._failing = self._failing.marked()
        unrecorded = self._save_failing(guard) if persist else "the state lock was busy"
        if unrecorded is not None:
            logger.warning("the failing-pass report was delivered but not marked in the state: %s", unrecorded)
```

- [ ] **Step 6: The install-service help and INSTALL.md.** Rewrite the sentence at
  `install_service.py:135-136` ("sent even with watchdog.heartbeat.start_message off ...") and
  the quote in `INSTALL.md:375-382` to the new rule, in the same words in both: the start message
  goes to each notifier whose `[watchdog.messages.<notifier>] start` is on, and a corrupt state
  to each whose `corrupt_state` is on; serve exits 75 when none it sent to took it.

- [ ] **Step 7: Run the tests, then the gates.**
- [ ] **Step 8: Mutation arms**: `report_corrupt` ignored in `compose_start`; `_report_failing`
  sending to every notifier; `_delivered_or_end` back to `deliver`; the `if not carriers: return`
  replaced by marking the streak.
- [ ] **Step 9: Commit**: `feat(serve): route the start message and the failing report; corrupt notice switchable (rank 33, task 5)`.

---

### Task 6: Nothing to send is said, docs, CHANGELOG

**Files:**
- Modify: `src/soundtouch_watchdog/application/serve.py:526` (start log)
- Modify: `src/soundtouch_watchdog/application/self_check.py` (`ProblemKind` :99-116,
  `SelfCheckConfig` :162-178, `run_self_check` :243-261)
- Modify: `src/soundtouch_watchdog/adapters/cli/notifier_config.py:34-38` (text constant)
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/self_check.py:101-109`
- Modify: `CONFIG.md` (new section after "Alerting through a proxy", :567), `CHANGELOG.md`
- Test: `tests/test_self_check.py` (find with `grep -rln run_self_check tests`), `tests/test_serve_loop.py`

**Interfaces:**
- Consumes: `MessageRouting.sends_nothing`, `message_routing`.
- Produces: `ProblemKind.SENDS_NOTHING = "sends-nothing"`; `SelfCheckConfig.sends_nothing: bool`;
  the constant `SENDS_NOTHING` in `notifier_config.py`.

**Out of scope:**
- `install_verdict.py` - it reads self-check's problems; a new kind that is not in `verdict`'s
  allow-list already makes the verdict PROBLEMS. Check that this is the outcome, do not special-case it.

**STOP conditions:**
- `verdict` (`self_check.py:232-240`) treats an unknown kind other than as PROBLEMS.

- [ ] **Step 1: Failing tests.** A self-check whose settings switch every part off for every
  configured notifier lists one `sends-nothing` problem and its verdict is PROBLEMS; with one
  switch on it lists none. A serve loop built with every switch off logs one WARNING at start
  naming `[watchdog.messages]` and keeps running (it completes a pass).
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.** `SENDS_NOTHING = "every message is switched off for every configured
  notifier ([watchdog.messages.<notifier>]): serve would send nothing"`. In `run_self_check`
  after the `NO_NOTIFIER` line, add the problem when `config.notifiers and config.sends_nothing`.
  `commands/self_check.py` sets `sends_nothing=message_routing(settings, notifiers=names).sends_nothing`.
  In serve, after `logger.info("serve started", ...)`:

```python
            if self._config.passes.routing.sends_nothing:
                logger.warning("every message is switched off for every notifier ([watchdog.messages]): serve sends nothing")
```

- [ ] **Step 4: Docs.** `CONFIG.md` gets `## Messages: which notifier is sent what` with: the
  two tables and their eight keys (a table), the three routing rules (a recovery goes where its
  alert goes; "passes complete again" where the failing report goes; a part no notifier carries
  is settled at once and an unrouted alert kind is never held), the start check, and one
  ```` ```toml ```` example that `tests/test_documented_config_examples.py` loads:

```toml
[watchdog.messages.email]
recoveries = false
muted_kinds = ["unreachable"]
```

  `CHANGELOG.md` `[Unreleased]`: under `### Added` the per-notifier switches and `muted_kinds`;
  under `### Changed` that `[watchdog.heartbeat] start_message` moved to
  `[watchdog.messages.<notifier>] start` and an old key is refused (exit 78) naming the new one,
  and that the corrupt-state notice is no longer forced on.
- [ ] **Step 5: Run the tests, then the gates.**
- [ ] **Step 6: Commit**: `feat: say when every message is switched off; docs (rank 33, task 6)`.

---

## Finishing

1. Whole-branch review (opus) over `git merge-base main HEAD..HEAD` against the design doc and
   this plan (`bitranox:process-review-requesting-code-review`); one fix round per finding set,
   re-reviewed.
2. Tell the template-sync session before `make test`; fast-forward main to the branch (or rebase
   onto a main that moved); `env -u VIRTUAL_ENV make test` in the main checkout; tell it when done.
3. Close OPEN-WORK rank 33 with `- [x]` and the merge sha; rank 30's next becomes rank 32.

## Plan decisions taken while writing (logged in EXECUTION-USER-REVIEW.md)

- "Passes complete again" goes only to notifiers that carry the failing report, mirroring the
  recovery-follows-alert rule the owner approved.
- A failing report no notifier carries is NOT marked, so no "passes complete again" is owed. The
  design said "settled at once"; marking it would owe a recovery for a report nobody got.
- `check` and `accept` run passes with no notifier: an empty routing routes no kind away, so their
  judgement does not change.
- `sends-nothing` is a self-check problem (verdict PROBLEMS) while serve only warns and runs.
