# soundtouch-watchdog Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A service that watches Bose SoundTouch speakers on a self-hosted AfterTouch service and
tells the owner, by email and ntfy, when presets, stations, clocks or the migration break, with
an opt-in repair-once.

**Architecture:** The bitranox CLI template's clean architecture: a pure domain (readings,
findings, classification, locations), an application layer (ports, the read-site and check use
cases, later the alert policy and the serve loop), adapters (speaker HTTP, AfterTouch HTTP,
stream probe, state, notifiers, CLI), and a composition root. Tests drive the real adapters
through an in-process `FakeSite` on `httpx2.MockTransport`, fed with redacted real bodies.

**Tech Stack:** Python 3.10-3.14, uv, bmk (`make test`), rich-click, lib_layered_config,
lib_log_rich, pydantic 2, httpx2, lxml + types-lxml, orjson, btx_lib_mail, pytest, pyright
strict, ruff, import-linter.

## Global Constraints

- Python floor 3.10 (`requires-python = ">=3.10"`); CI on Linux, macOS and Windows; every
  classifier 3.10-3.14 stays.
- Distribution name `soundtouch-watchdog`, import package `soundtouch_watchdog`, console scripts
  `soundtouch-watchdog` and `soundtouch_watchdog`, config slug `soundtouch-watchdog`, env prefix
  `SOUNDTOUCH_WATCHDOG___`.
- Gate: `make test` only, never a hand-picked subset. pyright strict: define types, never
  suppress. Solve a lint finding, never exempt it.
- Read-only by default. No task in M0-M1 writes to a speaker or to the service.
- Only the relative Orion location form is written (the absolute form only for firmware that
  cannot resolve it); all three stored forms are read.
- Speakers are read at most one request at a time each; parallel only across speakers.
- The watchdog reads only AfterTouch's ungated endpoints for a pass; `/setup/health` is never
  polled.
- No private data in a tracked file: no RFC 1918 address, real device id, MAC, serial, account
  id, room or site name. Fixtures use 192.0.2.0/24, `F0F0...` ids, `SERIAL-n`, `Speaker n`.
- No AI attribution in commits, PRs, docs or repo settings. Commit messages via `git commit -F`.
- ASCII punctuation only in every file written (no em dashes, no curly quotes).
- `.github/` is template-managed: never edited here.
- The GitHub repo `bitranox/soundtouch-watchdog` is created only with the owner's confirmation;
  nothing is pushed anywhere before that.

---

## Inputs, frozen

- The design: `docs/plans/2026-09-27-soundtouch-watchdog-design.md` at commit `154e05f`.
- The distribution-name fix on `main`: `f30ba14`. This plan's branch `watchdog-v1` starts there.
- Live captures, 2026-09-27, read-only GETs at two of the owner's sites (AfterTouch v0.137.1):
  17 bodies packed in `docs/plans/2026-09-27-captures.local.json` inside the worktree
  (git-ignored by `*.local.json`; private; consumed by Task 3). The site-specific context stays
  in `docs/plans/2026-09-27-private-context.local.md` in the main checkout.
- Upstream AfterTouch source at tag `v0.137.1` (github.com/gesellix/Bose-SoundTouch), read for
  the endpoints, the stored-presets handler, the health checks and the admin gate.
- An adversarial "elephants in the room" review of the design against the captures and the
  upstream source, run before this plan was written. Its load-bearing claims were re-checked
  against the source and a live body before use; one of them was wrong (item 6 below).

## What the captures and the review changed

Each item states the design text, what was measured, and what this plan does instead. These are
corrections backed by evidence, not preferences; the owner confirms them at checkpoint C1.

1. **Firmware 20 would alert and "repair" forever.** The design suppresses only `unregistered`.
   The firmware-20 adapter's stored-presets view reads `rows: []` against six presets, because the
   service reads a speaker's copy under the account `/info` reports, which is empty there
   (upstream `handler_stored_presets.go:173-185`). Plan: `unregistered` masks EVERY stored-copy
   kind (Task 6 rule 6), and last-known-good is per speaker (M2), so one such device can never
   keep its site from being promoted.
2. **The "four service URLs" signal fires on a healthy site.** Upstream's own
   `runtime_bmx_url_stale` check flags 5 of 6 speakers at the home site as still on the Bose cloud,
   while all six have the radio source READY and play. Reading that URL also needs telnet or SSH.
   Plan: `fell-off` = `margeURL` on a Bose host (HTTP `/info`) or the radio source not READY; the
   other three URLs are not read. Loss of the account becomes a last-known-good diff in M2.
3. **The clock has a precise endpoint.** Speakers, firmware 20 included, answer `GET /clockTime`
   with a UTC epoch and the last sync time. Plan: read that; the tolerance drops from a whole day
   (needed for the Date header's local-time-labelled-GMT) to one hour.
4. **Upstream's `disagrees` flag is cached.** It is computed from the player's cached device
   status (`handler_stored_presets.go:190-213`), which is why a write shows `disagrees` for about
   a minute. Plan: read only the stored ROWS and compare them with the live `/presets` by button
   and by decoded stream (Task 6 `compare_stored`). This also makes a legacy-form slot agree with
   its Orion-form row, which a string comparison would call a disagreement.
5. **The device list and the discovery placeholder.** `/api/setup/devices` holds a "discovery
   placeholder" (`device_id` equal to its IP, no product code) that would read as permanently
   unreachable, and it is admin-gated when `admin_area_auth` is on. Plan: the device list comes
   from the player's `/api/control/devices` (ungated, keyed by IP, which is also the key the
   stored-presets endpoint needs, and it holds no placeholder).
6. **Liveness versus version.** The review proposed the root `/health` in place of
   `/api/setup/version`. Checked live: `/health` is ungated and good for liveness, but it reports
   `"version":"0.0.1"` on a v0.137.1 service. Plan: `/health` for liveness; the version still
   comes from `/api/setup/version`, as an optional read (a 401 there yields an empty version, never
   a failed pass). `/setup/health` is never polled: 12 s per call, SSH into every speaker, gated,
   unversioned text, and it reports false faults at a healthy site.
7. **The station probe measures the wrong host.** The design says the service host "fetches
   streams on the speakers' behalf"; upstream `bmx.go:75-97` only decodes the blob and hands the
   speaker the URL. Plan: the probe answers "does the stream still exist and serve audio", and
   the `station-dead` fix text says a stream can pass here and still fail on the speaker's TLS.
8. **Compose as designed cannot start.** Stock `python:3.13-slim` has no `uv`/`uvx`. Plan (M2):
   `ghcr.io/astral-sh/uv:python3.13-bookworm-slim` running a PINNED version, so a restart never
   silently upgrades. Still no image of our own.
9. **Repair is rate-limited per speaker, but every write is account-wide.** Six speakers could
   be rewritten six times in six hours, and choosing a direction for `disagrees` automatically is
   how the 2026-09-27 11:50 incident spread one wrong write to six speakers. Plan (M3,
   recommendation for C2): one repair window per ACCOUNT; `disagrees` is never repaired
   automatically; `account-short` is repaired service-side through the player's per-slot `adopt`
   (no speaker write at all), `short` from last-known-good.
10. **Alert fan-out and the old guard's hold.** One deliberate preset delete in the player gives
    `short` on every speaker of the account at once. Plan (M2): one digest per pass grouped by
    account, the old guard's hold-and-recheck before sending, and an `accept` hint in the text.

---

## HIGH plan: milestones, the slice that proves it, what is cut, risks

| Milestone | Delivers                                                                                                                            | Ends at                                                                       |
|-----------|-------------------------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------|
| M0        | Identity, dependencies, template demo commands gone, redacted real fixtures with a leak guard                                       | green gate                                                                    |
| M1        | Read-only `check`: service, every speaker, stored rows, optional station probe; findings; `--json`; exit 0/1/2                      | **C1**: `check` run read-only at all three sites next to the existing guards  |
| M2        | Alerting service: state and per-speaker last-known-good, alert policy, email + ntfy, `serve`, `accept`, `test-alert`, install paths | **C2**: a read-only week at the home site beside its guard, findings compared |
| M3        | Opt-in repair-once with every guard RED-first                                                                                       | **C3**: one deliberate repair on one speaker, with the owner's go-ahead       |
| M4        | Skill (baseline, write, baseline), docs rewrite with the licence check, marketplace files, repo creation, release                   | owner confirms the repo; PyPI through `make release`                          |

**The smallest slice that proves the product:** M1. It exercises every read the later milestones
rely on against three real sites, and every finding kind except the diff-based ones. If
classification is wrong, C1 shows it before any alert, state or write exists to be wrong on top
of it.

**Cut from version 1 unless C1 or C2 says otherwise:** reading the runtime BMX / stats / update
URLs on the speakers (the service side of BMX is covered over HTTP: the pass reads the service's
BMX registry and reports `registry-foreign`); `service-upgraded` as its own alert kind (the version is stated in every alert instead);
`wedged` repair (POWER is a toggle, already cut by the design); polling `/setup/health`.

**Risks, ranked by cost if they bite:**

1. A repair spreads a wrong preset set account-wide (it happened once). Mitigated by M3 coming
   last, the per-account window, no automatic `disagrees`, and C3's single supervised repair.
2. False alarms teach the owner to ignore the watchdog. Mitigated by C1 and C2 comparing against
   the existing guards, and thresholds re-measured from journals (the old ones were per site; the
   new streaks are per speaker, so the numbers cannot be carried over).
3. The watchdog dies with its host (the power cut that resets the clocks) and nobody hears.
   Decision at C1: an outside heartbeat, or a "started after N h down" message, or both.
4. An upstream AfterTouch change breaks parsing. Mitigated by `extra="ignore"` boundary models,
   typed errors naming the endpoint, and `service-down`/`unreachable` reporting rather than
   crashing.
5. ICY-status stream servers that httpx2 rejects read as dead. Checked at C1 by probing every
   real station.

## MID plan: components, interfaces, verification per milestone

**M0 (Tasks 1-3).** `pyproject.toml` identity and dependencies; `hello`/`logdemo` removed, `fail`
hidden; `tests/fixtures/` from the captures through `redact_captures.py`, guarded by
`test_fixtures_redacted.py`. Verification: gate green, leak test red on raw bodies (already
proven on the real captures while writing this plan: 19 failures raw, 0 redacted).

**M1 (Tasks 4-11).**

- Domain: `locations` (Orion write, both-form read), `readings` (frozen dataclasses),
  `findings` (kinds, fixes), `classify` (stateless rules), `streams` (probe verdicts).
- Adapters: `speaker` (hardened lxml, five sequential GETs), `aftertouch` (ungated endpoints,
  pydantic boundary models, typed errors), `stream` (bounded probe), `config/watchdog`
  (`[watchdog]` section), `site_access` (the HTTP clients of one pass), `memory/site` (`FakeSite`).
- Application: ports (`ServiceReader`, `SpeakerReader`, `StreamProber`, `Clock`, `OpenSite`),
  `read_site`, `run_check`.
- CLI: `check [--json] [--stations]`.
- Verification: unit tests per rule; end-to-end tests through `FakeSite` with the real bodies;
  every task's code was run while writing this plan (pytest and pyright strict on Python 3.10,
  ruff under this repo's config) before it was written down.

**M2 (tasks written after C1).** Components, so C1 can judge them:

- `StateStore`: one JSON file (pydantic schema with a version field), written atomically
  (temp file, fsync, rename); a corrupt file is reported once and replaced, never a crash loop.
  Holds per-speaker last-known-good (presets as button to stream and name, account, marge URL),
  the last device list (so a down service does not blind the pass), the service version, and
  the alert state.
- Alert policy: a streak per speaker per kind; a reading that says nothing about a kind (the
  speaker unreachable, the service not asked) HOLDS that kind's streak instead of clearing it;
  thresholds per kind; hold-and-recheck before sending; a cooldown after an alert; one recovery
  message; one digest per pass grouped by account. Thresholds come from replaying the existing
  guards' journals through the new policy, not from the old per-site numbers.
- Notifiers behind one `Notifier` port: `EmailNotifier` (btx_lib_mail through its `Transport`
  seam) and `NtfyNotifier` (httpx2 POST to a topic URL with an optional token). A failed delivery
  does not start the cooldown.
- `serve`: one loop, per-check intervals (presets and fell-off 10 min, clock 15 min, stations
  daily), SIGTERM-clean, a start message. `accept` promotes the current reading to
  last-known-good after a deliberate change. `test-alert` sends one message through every
  configured notifier.
- Install: a compose service on the pinned uv image; `uv tool install` plus a systemd unit
  (written by `install-service` or documented; decided at C1), with explicit run user and file
  modes, verified as that user.
- Verification: policy replay against the real journals (local only, the journals are private)
  plus a committed synthetic journal; end-to-end `serve` passes on `FakeSite` with a fake clock
  and a spy notifier; C2's live week.

**M3 (tasks written after C2).** Repair guards, each with a test that fails when the guard is
removed: re-read the precondition in the same pass; never write while the radio source is not
READY; write the relative Orion form; verify after writing (the player's cache lags about a minute:
re-read, do not assume); name the account-wide effect in every repair message; one repair per
account per six hours, then the ordinary alert.

**M4 (tasks written after C3).** The skill with `bitranox:meta-skill-writer` (baseline first);
README, INSTALL, CONFIG, ai-transparency rewritten, each licence claim checked against `LICENSE`
and `pyproject.toml`; `.claude-plugin/plugin.json` and `marketplace.json`; branch protection;
the repo created with the owner's confirmation; PyPI through `make release`.

---

## Detailed plan: M0 and M1, up to checkpoint C1

Every task below is written against the design at `154e05f` and the captures of 2026-09-27. The
tasks for M2 to M4 are NOT written yet: they are written after checkpoint C1 decides the open
questions listed there, because task-level code for a decision not yet taken is a stale brief.

Conventions for every task:

- Work in the worktree `.claude/worktrees/watchdog-v1` on branch `watchdog-v1`.
- The gate is `make test` (bmk: ruff format and check, pyright strict, import-linter, bandit,
  pytest with coverage). Never a hand-picked subset. Read the result from the trailing
  `{"result":"pass",...}` envelope and the exit code, not from the absence of errors.
- A single test run during a step uses `.venv/bin/python -m pytest <path> -v` (bmk syncs the
  `.venv`; do not run it while `make test` runs).
- New modules carry `from __future__ import annotations`, a module docstring saying what the
  module is for, Google-style docstrings, and `__all__`.
- Python floor is 3.10: no `StrEnum`, no `tomllib`, no `typing.override`. Enums are
  `class X(str, Enum)` and every place an enum reaches text uses `.value` explicitly (an f-string
  of a str-Enum renders the VALUE on 3.10 and `Class.MEMBER` on 3.11+).
- Commit messages are written to a file and passed with `git commit -F <file>`; no `-m`.
- Private data never enters a tracked file: no RFC 1918 address, real device id, MAC, serial,
  account id, room name or site name. Task 3 adds a test that fails on the first three.

---

### Task 1: Project identity and runtime dependencies

The distribution name and the repository URLs were fixed on `main` in `f30ba14`
(`name = "soundtouch-watchdog"`, which is also what PyCharm's pyproject import names the module
after). The description, version and keywords are still the template's. This task makes the
package say what it is and adds the two runtime libraries every later task uses.

**Files:**
- Modify: `pyproject.toml` (`[project]` description, version, keywords, dependencies,
  `[project.optional-dependencies].dev`)
- Modify: `src/soundtouch_watchdog/__init__conf__.py` (`title`, `version`)
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.toml` (the macOS path comments
  still name "Bitranox Template Py Cli")
- Test: `tests/test_metadata_sync.py` (existing; must stay green)

**Interfaces:**
- Consumes: nothing.
- Produces: `httpx2` and `lxml` importable at runtime; `types-lxml` for pyright.

**Out of scope** - do NOT touch, though they look related:
- `README.md`, `INSTALL.md`, `CONFIG.md`, `ai-transparency.md`, `CHANGELOG.md` - rewritten in M4
  as one docs task, together with the licence check the design asks for.
- `.github/` - template-managed; never edited in this repo.

**STOP conditions** - stop and report rather than improvise, if:
- `make test` fails in a file this task did not touch;
- bmk rewrites `__init__conf__.py` back to the old values (then the sync source is somewhere
  else, and hand edits would fight it);
- `uv` cannot resolve `lxml>=6.1.3` or `types-lxml>=2026.2.16` for Python 3.10.

- [ ] **Step 1: Edit `pyproject.toml`**

In `[project]` (the `name` line is already right; shown for orientation):

```toml
name = "soundtouch-watchdog"
version = "0.1.0"
description = "Watches Bose SoundTouch speakers on a self-hosted AfterTouch service and alerts when presets, stations, clocks or the migration break"
```

```toml
dependencies = [
    "rich-click>=1.9.9",
    "lib_cli_exit_tools>=2.3.4",
    "lib_log_rich>=6.3.7",
    "lib_layered_config>=5.6.2",
    "btx_lib_mail>=1.5.2",
    "pydantic>=2.13.5",
    "orjson>=3.12.0",
    "httpx2>=2.13.1",
    "lxml>=6.1.3",
]
keywords = ["bose", "soundtouch", "aftertouch", "watchdog", "monitoring", "presets", "internet-radio"]
```

In `[project.optional-dependencies].dev`: delete the line `"httpx2>=2.13.1",` (it is a runtime
dependency now) and add `"types-lxml>=2026.2.16",` after `"pyright[nodejs]>=1.1.414",`.

- [ ] **Step 2: Edit `src/soundtouch_watchdog/__init__conf__.py`**

```python
#: Human-readable summary shown in CLI help output.
title = (
    "Watches Bose SoundTouch speakers on a self-hosted AfterTouch service"
    " and alerts when presets, stations, clocks or the migration break"
)
#: Current release version pulled from ``pyproject.toml`` by automation.
version = "0.1.0"
```

- [ ] **Step 3: Fix the stale path comments in `defaultconfig.toml`**

Replace both occurrences of `bitranox/Bitranox Template Py Cli` with
`bitranox/soundtouch_watchdog` (that is `LAYEREDCONF_VENDOR/LAYEREDCONF_APP`, which is what
lib_layered_config builds the macOS path from).

- [ ] **Step 4: Run the gate**

Run: `make test`
Expected: exit 0 and a trailing `{"result":"pass",...}`. Then confirm the resolved versions:

Run: `.venv/bin/python -c "import httpx2, lxml.etree, importlib.metadata as m; print(m.version('httpx2'), m.version('lxml'))"`
Expected: two version numbers at or above the floors.

- [ ] **Step 5: Commit**

Stage `pyproject.toml`, `src/soundtouch_watchdog/__init__conf__.py`,
`src/soundtouch_watchdog/adapters/config/defaultconfig.toml`, plus whatever bmk regenerated
(`Makefile`, `CONFIG.md` table alignment); check `git status --porcelain` first so nothing else
rides along. Message file:

```text
Give the package its own description, version and runtime dependencies

The template's description and 1.7.2 version were still in place; the
watchdog starts at 0.1.0. httpx2 and lxml become runtime dependencies
(speaker and service reads); types-lxml keeps pyright strict without
suppressions.
```

---

### Task 2: Remove the template's demo commands

`hello` and `logdemo` exist to demonstrate the template and mean nothing in a watchdog. `fail`
stays, hidden: the root CLI's traceback handling is tested through it, and a hidden command is
the smallest change that keeps that coverage.

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/info.py` (delete `cli_hello`, hide
  `cli_fail`)
- Delete: `src/soundtouch_watchdog/adapters/cli/commands/logging.py`
- Delete: `src/soundtouch_watchdog/domain/behaviors.py`, `tests/test_behaviors.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/__init__.py`,
  `src/soundtouch_watchdog/adapters/cli/__init__.py`, `src/soundtouch_watchdog/adapters/cli/root.py`
  (registration lists and the `hello` doctest), `src/soundtouch_watchdog/domain/__init__.py`
  (if it re-exports `build_greeting`)
- Modify: `tests/test_cli_core.py`, `tests/test_cli_env_file.py`

**Interfaces:**
- Consumes: nothing.
- Produces: a CLI whose visible commands are `info`, `config`, `config-deploy`,
  `config-generate-examples`, `send-email`, `send-notification`.

**Out of scope:**
- `send-email` / `send-notification` - they stay; the skill uses `send-notification` as the SMTP
  smoke test until `test-alert` exists (M2).
- `tests/test_module_entry.py` - it drives `fail`, which stays.

**STOP conditions:**
- `grep -rn "build_greeting\|cli_hello\|cli_logdemo\|logdemo" src tests` still finds a hit after
  Step 4;
- a test other than the ones listed asserts on `Hello World`.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_cli_core.py`:

```python
@pytest.mark.os_agnostic
def test_help_lists_no_template_demo_commands(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
    strip_ansi: Callable[[str], str],
) -> None:
    """The watchdog ships no hello/logdemo demo commands, and keeps fail out of --help."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["--help"], obj=production_factory)

    assert result.exit_code == 0
    listed = strip_ansi(result.output)
    for gone in ("hello", "logdemo", "fail"):
        assert f" {gone} " not in listed
    assert " info " in listed
```

- [ ] **Step 2: Run it to see it fail**

Run: `.venv/bin/python -m pytest tests/test_cli_core.py::test_help_lists_no_template_demo_commands -v`
Expected: FAIL on `" hello " not in listed`.

- [ ] **Step 3: Remove the commands**

In `info.py` delete `cli_hello` and the `build_greeting` import; change the `fail` decorator to

```python
@click.command("fail", context_settings=CLICK_CONTEXT_SETTINGS, hidden=True)
```

and set `__all__ = ["cli_fail", "cli_info"]`; update the module docstring's Contents list. Delete
`commands/logging.py`, `domain/behaviors.py` and `tests/test_behaviors.py`. Remove `cli_hello` and
`cli_logdemo` from `commands/__init__.py`, `cli/__init__.py` and `root.py`'s `_register_commands`.
In `root.py`'s docstring example replace the `hello` invocation with:

```python
        >>> result = runner.invoke(cli, ["info"])
        >>> result.exit_code
        0
        >>> "Info for soundtouch_watchdog" in result.output
        True
```

- [ ] **Step 4: Move the tests that used `hello` onto `info`**

In `tests/test_cli_core.py` delete `test_hello_command_outputs_greeting` and the `logdemo` test;
in the `--traceback hello` test at line 210 use `info`. In `tests/test_cli_env_file.py` replace
every `"hello"` argument with `"info"` and every `"Hello World"` assertion with
`"Info for soundtouch_watchdog"`. These tests exercise `--env-file` and `--profile` loading; the
subcommand is only the vehicle, and `info` is the simplest one that still loads config.

- [ ] **Step 5: Run the gate**

Run: `make test`
Expected: exit 0, `{"result":"pass",...}`.

- [ ] **Step 6: Commit** - message: `Drop the template's hello and logdemo demo commands` with a body
saying `fail` stays hidden because the traceback tests drive it.

---

### Task 3: Redacted fixtures from the live captures, and a leak guard

The design asks for real bodies as fixtures. They exist: 14 bodies captured read-only on
2026-09-27 at two sites, packed in the git-ignored
`docs/plans/2026-09-27-captures.local.json` inside this worktree. They carry private addresses,
device ids, serials, account ids and room names, so they are redacted by a committed tool before
any of them becomes a fixture, and a test makes a leak fail the gate.

**Files:**
- Create: `tests/fixtures/redact_captures.py` (the tool; not collected by pytest)
- Create: `tests/fixtures/service/*.json`, `tests/fixtures/speaker/*.xml` (output of the tool
  plus the derived fixtures below)
- Create: `tests/fixtures/README.md` (provenance of every fixture file)
- Create: `tests/test_fixtures_redacted.py`

**Interfaces:**
- Consumes: `docs/plans/2026-09-27-captures.local.json` (local only).
- Produces: the fixture files named in Step 4, used by Tasks 6, 7, 9 and 10.

**Out of scope:**
- `docs/plans/2026-09-27-private-context.local.md` and the captures file - never committed.

**STOP conditions:**
- the captures file is missing (a fresh clone does not have it): report, do not invent bodies;
- after redaction an Orion location no longer decodes to the same stream as before (the tool
  must never touch the `data=` blob).

- [ ] **Step 1: Write the leak guard first**

```python
"""Every committed fixture is free of private network identifiers.

The fixtures are redacted copies of real speaker and service bodies. This test is the gate that
keeps a future capture from being committed unredacted: it fails on any RFC 1918 address and on
any device id, MAC or serial that is not in the redacted namespace the tool writes.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
# Device ids and MACs are 12 hex digits; the tool rewrites every one into F0F0xxxxxxxx.
_HEX12 = re.compile(r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{12})(?![0-9A-Fa-f])")
_SERIAL_FIELD = re.compile(
    r'(?:serial_number|serialNumber|device_serial_number|product_serial_number)"?[:>]\s*"?([^"<,}]+)'
)


def _fixture_files() -> list[Path]:
    return sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix in {".json", ".xml"})


def test_there_are_fixtures_to_check() -> None:
    assert len(_fixture_files()) >= 10


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_no_private_ipv4(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    private = [ip for ip in _IPV4.findall(text) if ipaddress.ip_address(ip).is_private and not ip.startswith("127.")]
    # TEST-NET ranges are documentation addresses, reported as private by ipaddress; allow them.
    leaked = [ip for ip in private if not ip.startswith(("192.0.2.", "198.51.100.", "203.0.113."))]
    assert leaked == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_no_real_hardware_ids(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    real_ids = [h for h in _HEX12.findall(text) if not h.upper().startswith("F0F0")]
    assert real_ids == []
    assert all(s.startswith("SERIAL-") for s in _SERIAL_FIELD.findall(text))
```

The `_HEX12` pattern also matches inside a base64 `data=` blob by accident only if the blob
contains 12 consecutive hex characters. If Step 5 reports such a hit inside a blob, narrow the
check to the text outside `data=...` for that file rather than loosening the pattern.

- [ ] **Step 2: Run it** - `.venv/bin/python -m pytest tests/test_fixtures_redacted.py -v`.
Expected: FAIL at `test_there_are_fixtures_to_check` (no fixtures yet).

- [ ] **Step 3: Write the redaction tool**

```python
"""Turn the local 2026-09-27 captures into committable fixtures.

Run once, by hand, from the repository root:

    .venv/bin/python tests/fixtures/redact_captures.py docs/plans/2026-09-27-captures.local.json

It rewrites private values into documentation namespaces and never touches a preset
location's ``data=`` blob, whose base64 JSON holds only a public station name and stream URL:

* RFC 1918 IPv4 addresses -> TEST-NET-1 (192.0.2.0/24), numbered in order of first appearance,
* 12-hex device ids and MACs -> F0F0 followed by a counter,
* serial numbers -> SERIAL-<n>, account ids -> 1000001, 1000002, ...,
* speaker names -> "Speaker A", "Speaker B", ...

The mapping is deterministic for one input, so a re-run produces the same files.
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).parent

# Which capture becomes which fixture. Keys are capture names inside the packed file.
TARGETS = {
    "home/health.json": "service/health.json",
    "home/api_setup_version.json": "service/version.json",
    "home/api_control_devices.json": "service/control_devices_home.json",
    "home/speaker31_stored_presets.json": "service/stored_agrees.json",
    "fw20site/adapter100_stored_presets.json": "service/stored_fw20_rows_empty.json",
    "home/speaker31_info_with_headers.txt": "speaker/info_st30.xml",
    "home/speaker31_presets.xml": "speaker/presets_orion.xml",
    "home/speaker31_sources.xml": "speaker/sources_ready.xml",
    "home/speaker31_now_playing.xml": "speaker/now_playing_standby.xml",
    "home/speaker31_clock_time.xml": "speaker/clock_time_ok.xml",
    "fw20site/adapter100_info_with_headers.txt": "speaker/info_fw20.xml",
    "fw20site/adapter100_presets.xml": "speaker/presets_fw20.xml",
    "fw20site/adapter100_sources.xml": "speaker/sources_fw20.xml",
    "fw20site/adapter100_clock_time.xml": "speaker/clock_time_fw20.xml",
}
# Where speaker (room) names are found. Replaced as literal strings afterwards, so a station name
# in a preset or a stored row is never touched by a generic "name" rule.
_SPEAKER_NAMES = (
    re.compile(r'<info deviceID="[^"]*"><name>([^<]+)</name>'),
    re.compile(r'"info":\{"device_id":"[^"]*","name":"([^"]+)"'),
)

_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_HEX12 = re.compile(r"(?<![0-9A-Fa-f])([0-9A-F]{12})(?![0-9A-Fa-f])")
_SERIAL = re.compile(
    r'("(?:device_serial_number|product_serial_number|serial_number)":")([^"]*)(")|(<serialNumber>)([^<]*)(</serialNumber>)'
)
_ACCOUNT = re.compile(r'("(?:account_id|marge_account_uuid)":")(\d+)(")|(<margeAccountUUID>)(\d+)(</margeAccountUUID>)')
_DATA_BLOB = re.compile(r"data=[A-Za-z0-9%+/=]+")


class Redactor:
    """Holds the value maps so one value gets the same replacement in every file."""

    def __init__(self, speaker_names: list[str]) -> None:
        self.ips: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.serials: dict[str, str] = {}
        self.accounts: dict[str, str] = {}
        self.names = {name: f"Speaker {index}" for index, name in enumerate(dict.fromkeys(speaker_names), start=1)}

    def _ip(self, match: re.Match[str]) -> str:
        ip = match.group(1)
        if not ipaddress.ip_address(ip).is_private or ip.startswith("127."):
            return ip
        return self.ips.setdefault(ip, f"192.0.2.{10 + len(self.ips)}")

    def _hex(self, match: re.Match[str]) -> str:
        return self.ids.setdefault(match.group(1), f"F0F0{len(self.ids) + 1:08X}")

    @staticmethod
    def _pair(table: dict[str, str], make: str, match: re.Match[str]) -> str:
        opening, value, closing = [g for g in match.groups() if g is not None]
        return f"{opening}{table.setdefault(value, make.format(n=len(table) + 1))}{closing}"

    def redact(self, text: str) -> str:
        """Redact one body, leaving every data= blob byte-identical."""
        blobs: list[str] = []

        def park(match: re.Match[str]) -> str:
            blobs.append(match.group(0))
            return f"\x00BLOB{len(blobs) - 1}\x00"

        text = _DATA_BLOB.sub(park, text)
        for real in sorted(self.names, key=len, reverse=True):
            text = text.replace(real, self.names[real])
        text = _IPV4.sub(self._ip, text)
        text = _HEX12.sub(self._hex, text)
        text = _SERIAL.sub(lambda m: self._pair(self.serials, "SERIAL-{n}", m), text)
        text = _ACCOUNT.sub(lambda m: self._pair(self.accounts, "100000{n}", m), text)
        for index, blob in enumerate(blobs):
            text = text.replace(f"\x00BLOB{index}\x00", blob)
        return text


def _body_only(text: str) -> str:
    """Drop the HTTP header block a `curl -i` capture starts with."""
    if not text.startswith("HTTP/"):
        return text
    for separator in ("\r\n\r\n", "\n\n"):
        if separator in text:
            return text.split(separator, 1)[1]
    return text


def main(argv: list[str]) -> int:
    packed: dict[str, str] = json.loads(Path(argv[1]).read_text(encoding="utf-8"))["files"]
    names = [m.group(1) for text in packed.values() for pattern in _SPEAKER_NAMES for m in pattern.finditer(text)]
    redactor = Redactor(names)
    for source, target in TARGETS.items():
        (OUT / target).parent.mkdir(parents=True, exist_ok=True)
        (OUT / target).write_text(redactor.redact(_body_only(packed[source])).strip() + "\n", encoding="utf-8")
    counts = f"ips={len(redactor.ips)} ids={len(redactor.ids)} names={len(redactor.names)}"
    sys.stderr.write(f"{len(TARGETS)} fixtures written; {counts}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
```

Speaker (room) names become `Speaker 1`, `Speaker 2`, ... everywhere they occur, collected
from the `/info` and `/api/control/devices` bodies first and then replaced as literal strings:
a generic `"name"` rule would also rename the station names in stored-preset rows, which must
stay equal to the `itemName` on the speaker.

- [ ] **Step 4: Run the tool and add the derived fixtures**

Run: `.venv/bin/python tests/fixtures/redact_captures.py docs/plans/2026-09-27-captures.local.json`
Expected: `14 fixtures written; ...` on stderr, files under `tests/fixtures/service` and
`tests/fixtures/speaker`.

Then create these DERIVED fixtures by copying a redacted one and changing exactly what the name
says (each change is listed in the README of Step 5). The stored-preset rows are the only part
of a stored-presets body the watchdog reads (see "What the captures changed" item 4), so the
derived service bodies change rows, never the `slots` / `disagrees` fields:

- `speaker/presets_legacy.xml` - `presets_orion.xml` with slot 6's location rewritten into the
  legacy form `http://192.0.2.10:8000/custom/v1/playback/<b64>?name=S`, where `<b64>` is
  `base64.urlsafe_b64encode(b"http://dfm.hostingradio.ru/montecarlo96.aacp").decode()`.
- `speaker/presets_bose_host.xml` - `presets_orion.xml` with slot 1's `192.0.2.10:8000` replaced
  by `content.api.bose.io` (an unmigrated preset: same blob, cloud host).
- `speaker/presets_five.xml` - `presets_orion.xml` without the `<preset id="3">` element.
- `speaker/sources_radio_unavailable.xml` - `sources_ready.xml` with the `LOCAL_INTERNET_RADIO`
  item's `status="READY"` changed to `status="UNAVAILABLE"`.
- `speaker/now_playing_setup.xml` - `<?xml version="1.0" encoding="UTF-8" ?><nowPlaying deviceID="F0F000000001" source="SETUP"><ContentItem source="SETUP" isPresetable="false" /></nowPlaying>`
  (SYNTHETIC: the shape the owner's private guard documents; no capture exists. Replace it with a
  real body the next time a speaker wedges.)
- `speaker/clock_time_2015.xml` - `clock_time_ok.xml` with `utcTime="1436214410"` (2015-07-06,
  the reset a power cut produces).
- `speaker/info_st30_bose_marge.xml` - `info_st30.xml` with `<margeURL>` set to
  `https://streaming.bose.com`.
- `service/stored_one_slot_differs.json` - `stored_agrees.json` with row index 1 (slot 2) given
  row index 4's `location` and `name` (the service stores slot 5's station on button 2).
- `service/stored_no_slot_row.json` - `stored_agrees.json` with a seventh row
  `{"index":6,"button":"","slot":0,"source":"LOCAL_INTERNET_RADIO","location":"","name":"stray","verdict":"no-slot"}`.
- `service/stored_rows_empty.json` - `stored_agrees.json` with `"rows":[]` (a registered
  speaker whose service copy is gone: the account-short shape).
- `service/stored_five_rows.json` - `stored_agrees.json` without row index 2 (slot 3), for the
  speaker-has-it, service-lost-it case on one button.

- [ ] **Step 5: Write `tests/fixtures/README.md`**

A table, one row per file: file, provenance (`captured 2026-09-27, redacted` or
`derived from <file>: <exact change>`), and what it stands for. Keep the derived rows honest:
`now_playing_setup.xml` is synthetic until a real wedge is captured.

- [ ] **Step 6: Run the leak guard and a round trip**

Run: `.venv/bin/python -m pytest tests/test_fixtures_redacted.py -v`
Expected: PASS for every file.

Run: `grep -c "192.168\|10\.0\.0\." -r tests/fixtures`
Expected: every count 0 (a second instrument next to the test; the test is the real gate).

- [ ] **Step 7: Run the gate and commit** - `make test`, then commit `tests/fixtures` and
`tests/test_fixtures_redacted.py` with a message naming the capture date and the redaction rules.

---

### Task 4: Preset locations (domain)

Reading both location forms and writing only the Orion form is the one piece of logic every later
check depends on, so it comes first and is pinned against values generated by upstream's own Go
code and against the 12 locations the player actually stored at two sites.

**Files:**
- Create: `src/soundtouch_watchdog/domain/locations.py`
- Test: `tests/test_locations.py`

**Interfaces:**
- Produces:
  - `ORION_PATH: str`, `PLAYBACK_PATH: str`, `CLOUD_MARKERS: tuple[str, ...]`
  - `orion_location(service: str, stream_url: str, name: str, *, image_url: str = "") -> str`
  - `decode_stream(location: str) -> str` - the stream a location wraps, `""` when none
  - `is_cloud_host(url: str) -> bool`

**Out of scope:**
- soundtouch-decloud's `soundtouch_core.py` - this is a port, not a shared dependency. Its
  golden values are copied, its file is not edited.

**STOP conditions:**
- a golden test fails after porting (the port changed behaviour; do not adjust the golden).

- [ ] **Step 1: Write the failing tests**

```python
"""Preset locations: byte-exact Orion writes, and reads of both stored forms."""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path

import pytest

from soundtouch_watchdog.domain.locations import (
    ORION_PATH,
    PLAYBACK_PATH,
    decode_stream,
    is_cloud_host,
    orion_location,
)

SERVICE = "http://192.0.2.10:8000"

# Produced by upstream's own bmx.BuildOrionLocation (v0.137.1, pkg/service/bmx/bmx.go), run in
# Go, not by this code; copied from soundtouch-decloud's tests. Byte equality is the point: the
# player compares and shares what it stores, so a location that decodes the same but is spelled
# differently is a second format.
ORION_GOLDEN = [
    (
        ("Example Radio", "", "https://radio.example.com/live.mp3"),
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data="
        "eyJuYW1lIjoiRXhhbXBsZSBSYWRpbyIsImltYWdlVXJsIjoiIiwic3RyZWFtVXJsIjoiaHR0cHM6Ly9yYWRpby5leGFtc"
        "GxlLmNvbS9saXZlLm1wMyJ9",
    ),
    (
        (
            "Ö1 <live> & more",
            "https://img.example.com/a.png?x=1&y=2",
            "https://stream.example.at/oe1-q2a.mp3?ua=SoundTouch&n=1",
        ),
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data="
        "eyJuYW1lIjoiw5YxIFx1MDAzY2xpdmVcdTAwM2UgXHUwMDI2IG1vcmUiLCJpbWFnZVVybCI6Imh0dHBzOi8vaW1nLmV4Y"
        "W1wbGUuY29tL2EucG5nP3g9MVx1MDAyNnk9MiIsInN0cmVhbVVybCI6Imh0dHBzOi8vc3RyZWFtLmV4YW1wbGUuYXQvb2"
        "UxLXEyYS5tcDM%2FdWE9U291bmRUb3VjaFx1MDAyNm49MSJ9",
    ),
    (
        ("line\u2028sep", "", "http://s.example.com/a b"),
        "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data="
        "eyJuYW1lIjoibGluZVx1MjAyOHNlcCIsImltYWdlVXJsIjoiIiwic3RyZWFtVXJsIjoiaHR0cDovL3MuZXhhbXBsZS5jb"
        "20vYSBiIn0%3D",
    ),
]


@pytest.mark.parametrize(("args", "expected"), ORION_GOLDEN)
def test_orion_location_is_byte_identical_to_upstream(args: tuple[str, str, str], expected: str) -> None:
    name, image, stream = args
    assert orion_location(SERVICE, stream, name, image_url=image) == expected


@pytest.mark.parametrize(("args", "_expected"), ORION_GOLDEN)
def test_orion_location_round_trips(args: tuple[str, str, str], _expected: str) -> None:
    name, image, stream = args
    assert decode_stream(orion_location(SERVICE, stream, name, image_url=image)) == stream


def test_a_trailing_slash_on_the_service_changes_nothing() -> None:
    assert orion_location(SERVICE + "/", "https://a.example.com/s", "A") == orion_location(
        SERVICE, "https://a.example.com/s", "A"
    )


def test_the_legacy_playback_form_decodes() -> None:
    stream = "https://radio.example.com/stream?x=1&y=2"
    encoded = base64.urlsafe_b64encode(stream.encode()).decode()
    assert decode_stream(f"{SERVICE}{PLAYBACK_PATH}{encoded}?name=S") == stream


def test_legacy_form_without_padding_decodes() -> None:
    stream = "http://dfm.hostingradio.ru/montecarlo96.aacp"
    encoded = base64.urlsafe_b64encode(stream.encode()).decode().rstrip("=")
    assert decode_stream(f"{SERVICE}{PLAYBACK_PATH}{encoded}") == stream


@pytest.mark.parametrize(
    "location",
    [
        "",
        "spotify:album:xyz",
        f"{SERVICE}{ORION_PATH}",
        f"{SERVICE}{ORION_PATH}?data=",
        f"{SERVICE}{ORION_PATH}?data=%%%not-base64",
        f"{SERVICE}{ORION_PATH}?data=" + base64.b64encode(b"[1,2]").decode(),
        f"{SERVICE}{PLAYBACK_PATH}@@@",
        "https://radio.example.com/live.mp3",
    ],
)
def test_anything_else_decodes_to_nothing(location: str) -> None:
    assert decode_stream(location) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://content.api.bose.io/bmx/registry", True),
        ("https://streaming.bose.com", True),
        ("http://worldwide.bosecm.com", True),
        ("http://192.0.2.10:8000", False),
        ("http://notbose.io.example.com", False),
        ("http://evil-bose.com", False),
        ("", False),
    ],
)
def test_cloud_host_matches_whole_domains_only(url: str, expected: bool) -> None:
    assert is_cloud_host(url) is expected


# The real-world golden: the 12 locations AfterTouch's player stored at two sites, rebuilt from
# their decoded stream and name, must come out byte-identical. A regex reads the fixture on
# purpose, so this test does not depend on the speaker adapter.
FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
_PRESET = re.compile(r'<preset id="(\d+)"[^>]*><ContentItem [^>]*location="([^"]*)"[^>]*><itemName>([^<]*)</itemName>')


@pytest.mark.parametrize("fixture", ["presets_orion.xml", "presets_fw20.xml"])
def test_every_location_the_player_stored_is_rebuilt_byte_for_byte(fixture: str) -> None:
    body = (FIXTURES / fixture).read_text(encoding="utf-8")
    presets = _PRESET.findall(body)
    assert len(presets) == 6
    for _slot, raw_location, raw_name in presets:
        location, name = html.unescape(raw_location), html.unescape(raw_name)
        base = location.split(ORION_PATH, 1)[0]
        assert orion_location(base, decode_stream(location), name) == location
```

- [ ] **Step 2: Run to see them fail**

Run: `.venv/bin/python -m pytest tests/test_locations.py -v`
Expected: ERROR at import (`No module named 'soundtouch_watchdog.domain.locations'`).

- [ ] **Step 3: Implement `domain/locations.py`**

```python
"""Preset locations: the two forms a speaker stores, and the one this watchdog writes.

An internet-radio preset does not hold its stream URL. It holds a LOCATION the speaker follows
to fetch a station document, in one of two forms found on migrated speakers:

* the Orion form ``<service>/core02/svc-bmx-adapter-orion/prod/orion/station?data=<blob>``,
  which AfterTouch's player and ``soundtouch-cli`` write, and
* the older ``<service>/custom/v1/playback/<base64url>`` form, which still plays and is still
  stored on speakers.

Both are READ by decoding the stream they wrap, because comparing location strings calls a
correct preset in the other form missing. Only the Orion form is WRITTEN.
"""

from __future__ import annotations

import base64
import binascii
import json
import urllib.parse
from typing import cast

__all__ = ["CLOUD_MARKERS", "ORION_PATH", "PLAYBACK_PATH", "decode_stream", "is_cloud_host", "orion_location"]

ORION_PATH = "/core02/svc-bmx-adapter-orion/prod/orion/station"
PLAYBACK_PATH = "/custom/v1/playback/"
CLOUD_MARKERS = ("bose.com", "bose.io", "bosecm.com")

# What Go's json.Marshal escapes on top of JSON itself (its HTML-safe default). Upstream builds
# the blob with json.Marshal, so a byte-identical location needs the same escaping. The stdlib
# json module is used rather than orjson because its compact output plus these replacements is
# what the golden values were proven against, and this is not a hot path.
_GO_JSON_ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026", "\u2028": "\\u2028", "\u2029": "\\u2029"}


def orion_location(service: str, stream_url: str, name: str, *, image_url: str = "") -> str:
    """Wrap a stream URL as the Orion station location AfterTouch's player writes.

    Byte for byte what upstream's ``BuildOrionLocation`` (v0.137.1) builds: Go's JSON field
    order and escaping, standard base64 with padding, ``url.QueryEscape``.

    Args:
        service: Base URL the SPEAKER reaches the service at (its ``margeURL``).
        stream_url: The station's direct stream.
        name: Station name as the button shows it.
        image_url: Optional station artwork.

    Returns:
        The location to store in a preset.

    Examples:
        >>> orion_location("http://192.0.2.10:8000/", "https://a.example/s", "A").startswith(
        ...     "http://192.0.2.10:8000/core02/svc-bmx-adapter-orion/prod/orion/station?data=")
        True
    """
    payload = json.dumps(
        {"name": name, "imageUrl": image_url, "streamUrl": stream_url}, separators=(",", ":"), ensure_ascii=False
    )
    for char, escaped in _GO_JSON_ESCAPES.items():
        payload = payload.replace(char, escaped)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    return f"{service.rstrip('/')}{ORION_PATH}?data={urllib.parse.quote_plus(encoded, safe='')}"


def decode_stream(location: str) -> str:
    """Return the stream URL a stored location wraps, in either form, or ``""``.

    Args:
        location: A preset location as the speaker or the service reports it.

    Returns:
        The wrapped stream URL, or ``""`` for anything that is not one of the two forms.

    Examples:
        >>> decode_stream("spotify:album:x")
        ''
    """
    if PLAYBACK_PATH in location:
        return _decode_playback(location)
    if ORION_PATH in location:
        return _decode_orion(location)
    return ""


def is_cloud_host(url: str) -> bool:
    """Does this URL's host belong to Bose's shut-down cloud?

    Whole domains only: ``bose.io`` and ``x.bose.io`` match, ``notbose.io`` and ``evil-bose.com``
    do not, so a look-alike host is not mistaken for the cloud (or the other way round).

    Examples:
        >>> is_cloud_host("http://content.api.bose.io/x"), is_cloud_host("http://192.0.2.10:8000")
        (True, False)
    """
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == marker or host.endswith("." + marker) for marker in CLOUD_MARKERS)


def _decode_playback(location: str) -> str:
    encoded = location.split(PLAYBACK_PATH, 1)[1].split("?", 1)[0]
    try:
        return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
    except binascii.Error, ValueError, UnicodeDecodeError:
        return ""


def _decode_orion(location: str) -> str:
    blob = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query).get("data", [""])[0]
    if not blob:
        return ""
    # Bose's own adapter wrote base64url; the player writes the standard alphabet. Accept both.
    normalised = blob.replace("-", "+").replace("_", "/")
    try:
        decoded: object = json.loads(base64.b64decode(normalised + "=" * (-len(normalised) % 4), validate=True))
    except binascii.Error, ValueError, UnicodeDecodeError:
        return ""
    return _stream_field(decoded)


def _stream_field(decoded: object) -> str:
    """The ``streamUrl`` of a decoded blob, typed: json gives ``Any``, so narrow before reading."""
    if not isinstance(decoded, dict):
        return ""
    stream = cast("dict[str, object]", decoded).get("streamUrl", "")
    return stream if isinstance(stream, str) else ""
```

Add `from typing import cast` to the imports. The `cast` is the typed facade the repo's rule asks
for: after the `isinstance` check pyright knows only `dict[Unknown, Unknown]`, and the cast
states the JSON object shape instead of switching the check off.

- [ ] **Step 4: Run the tests** - `.venv/bin/python -m pytest tests/test_locations.py -v`.
Expected: all PASS, including the 12 real-world rebuilds.

- [ ] **Step 5: Prove the byte test can fail** - temporarily change `separators=(",", ":")` to
`separators=(", ", ": ")` in a COPY-backed edit (copy the file aside first, restore from the copy,
never `git checkout`), re-run, expect the golden and real-world tests to FAIL, restore.

- [ ] **Step 6: Gate and commit** - `make test`; commit
`Read both preset location forms and write the Orion form byte-exactly`.

---

### Task 5: What a pass reads, and what it can find (domain model)

Frozen dataclasses for everything one pass learns, and the finding kinds with the fix each one
names. No I/O and no parsing: adapters produce these, classification consumes them.

**Files:**
- Create: `src/soundtouch_watchdog/domain/readings.py`
- Create: `src/soundtouch_watchdog/domain/findings.py`
- Modify: `src/soundtouch_watchdog/domain/errors.py` (add `ServiceUnavailableError`,
  `ServiceAuthRequiredError`)
- Test: `tests/test_findings.py`

**Interfaces:**
- Produces (`domain/readings.py`):
  - `RADIO_SOURCE = "LOCAL_INTERNET_RADIO"`
  - `RowVerdict(str, Enum)`: `OK="ok"`, `NO_SLOT="no-slot"`, `OUT_OF_RANGE="out-of-range"`,
    `EMPTY_CONTENT="empty-content"`, `UNKNOWN="unknown"`; classmethod `parse(value: str) -> RowVerdict`
  - `DeviceRef(ip: str, device_id: str, name: str)`
  - `Preset(slot: int, name: str, source: str, location: str, stream: str)`
  - `SpeakerInfo(device_id: str, name: str, account: str, marge_url: str)`
  - `StoredRow(index: int, slot: int, verdict: RowVerdict, location: str, name: str)`
  - `SpeakerReading(device: DeviceRef, reachable: bool, info: SpeakerInfo | None = None,
    presets: tuple[Preset, ...] = (), radio_ready: bool = False, wedged: bool = False,
    clock_epoch: int | None = None, stored_rows: tuple[StoredRow, ...] | None = None, error: str = "")`
  - `ServiceStatus(str, Enum)`: `UP="up"`, `DOWN="down"`
  - `ServiceReading(status: ServiceStatus, version: str = "", error: str = "")`
  - `StreamVerdict(str, Enum)`: `AUDIO="audio"`, `PLAYLIST="playlist"`, `HLS="hls"`,
    `NOT_AUDIO="not-audio"`, `DEAD="dead"`; property `playable -> bool`
  - `StreamProbe(verdict: StreamVerdict, status: int | None, content_type: str, resolved_to: str = "")`
  - `StationHolder(speaker: str, slot: int, name: str)`
  - `StationReading(stream: str, probe: StreamProbe, holders: tuple[StationHolder, ...])`
  - `SiteReading(service: ServiceReading, speakers: tuple[SpeakerReading, ...], stations: tuple[StationReading, ...] = ())`
- Produces (`domain/findings.py`):
  - `FindingKind(str, Enum)`: `SHORT`, `ACCOUNT_SHORT`, `DISAGREES`, `UNREGISTERED`, `WEDGED`,
    `UNREACHABLE`, `FELL_OFF`, `CLOCK_RESET`, `STATION_DEAD`, `SERVICE_DOWN` with the values
    `"short"`, `"account-short"`, `"disagrees"`, `"unregistered"`, `"wedged"`, `"unreachable"`,
    `"fell-off"`, `"clock-reset"`, `"station-dead"`, `"service-down"`; properties
    `fix -> str`, `alerts -> bool`, `repairable -> bool`
  - `SERVICE_SUBJECT = "service"`
  - `Finding(kind: FindingKind, subject: str, subject_name: str, detail: str)`
- Produces (`domain/errors.py`): `ServiceUnavailableError(Exception)`,
  `ServiceAuthRequiredError(ServiceUnavailableError)`

`service-upgraded` is NOT a kind in M1: it needs the previous run's version, which is state (M2).
`service-auth` is not a kind either: the pass reads only ungated endpoints (see "What the
captures changed" item 6), so a 401 can only come from the optional version read, which then
reports an empty version rather than a finding.

**Out of scope:**
- `domain/enums.py` - the template's `OutputFormat` / `DeployTarget` stay as they are.

**STOP conditions:**
- import-linter reports `domain` importing anything outside the standard library and
  `soundtouch_watchdog.domain`.

- [ ] **Step 1: Write the failing tests**

```python
"""Finding kinds: every kind names a fix, and only the intended kinds alert or repair."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, Finding, FindingKind
from soundtouch_watchdog.domain.readings import RowVerdict, StreamVerdict


@pytest.mark.parametrize("kind", list(FindingKind))
def test_every_kind_names_a_fix(kind: FindingKind) -> None:
    assert kind.fix.strip()


def test_only_unregistered_stays_silent() -> None:
    assert [k for k in FindingKind if not k.alerts] == [FindingKind.UNREGISTERED]


def test_repairable_kinds_are_the_three_the_design_names() -> None:
    assert {k for k in FindingKind if k.repairable} == {
        FindingKind.SHORT,
        FindingKind.ACCOUNT_SHORT,
        FindingKind.DISAGREES,
    }


def test_kind_values_are_the_wire_names() -> None:
    # The value is what reaches JSON, logs and mail; the enum repr differs across 3.10 and 3.11+.
    assert FindingKind.ACCOUNT_SHORT.value == "account-short"
    assert f"{FindingKind.FELL_OFF.value}" == "fell-off"


def test_a_finding_carries_its_kinds_fix() -> None:
    finding = Finding(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch", "connection refused")
    assert finding.kind.fix == FindingKind.SERVICE_DOWN.fix


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ok", RowVerdict.OK),
        ("no-slot", RowVerdict.NO_SLOT),
        ("something-new", RowVerdict.UNKNOWN),
        ("", RowVerdict.UNKNOWN),
    ],
)
def test_an_unknown_row_verdict_is_kept_as_unknown(raw: str, expected: RowVerdict) -> None:
    assert RowVerdict.parse(raw) is expected


def test_only_audio_is_playable() -> None:
    assert [v for v in StreamVerdict if v.playable] == [StreamVerdict.AUDIO]
```

- [ ] **Step 2: Run to see them fail** - `.venv/bin/python -m pytest tests/test_findings.py -v`;
expected: import error.

- [ ] **Step 3: Implement `domain/readings.py`**

```python
"""What one pass reads about a site: the service, each speaker, each station.

Frozen dataclasses: the trusted internal shapes adapters parse external bodies into. Nothing
here performs I/O or parsing.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = [
    "RADIO_SOURCE",
    "DeviceRef",
    "Preset",
    "RowVerdict",
    "ServiceReading",
    "ServiceStatus",
    "SiteReading",
    "SpeakerInfo",
    "SpeakerReading",
    "StationHolder",
    "StationReading",
    "StoredRow",
    "StreamProbe",
    "StreamVerdict",
]

#: The source internet-radio presets name. Its READY status doubles as "the speaker has finished
#: booting": presets written or judged before it mounts are discarded or unreliable.
RADIO_SOURCE = "LOCAL_INTERNET_RADIO"


class RowVerdict(str, Enum):
    """How AfterTouch judges one row of the preset list it stores for a speaker.

    Mirrors upstream's ``StoredPresetRow.Verdict`` (v0.137.1). ``UNKNOWN`` holds a verdict a later
    upstream adds, so an unfamiliar row is counted as one the speaker cannot recall rather than
    silently as fine.
    """

    OK = "ok"
    NO_SLOT = "no-slot"
    OUT_OF_RANGE = "out-of-range"
    EMPTY_CONTENT = "empty-content"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: str) -> RowVerdict:
        """Map a wire verdict to a member, keeping anything unfamiliar as ``UNKNOWN``.

        Examples:
            >>> RowVerdict.parse("no-slot").value, RowVerdict.parse("new").value
            ('no-slot', 'unknown')
        """
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


@dataclass(frozen=True, slots=True)
class DeviceRef:
    """A speaker as the service's player knows it. The player keys speakers by IP address."""

    ip: str
    device_id: str
    name: str


@dataclass(frozen=True, slots=True)
class Preset:
    """One button on a speaker. ``stream`` is the decoded stream URL, ``""`` when there is none."""

    slot: int
    name: str
    source: str
    location: str
    stream: str


@dataclass(frozen=True, slots=True)
class SpeakerInfo:
    """What a speaker's own ``/info`` says. ``account`` is ``""`` when it reports none."""

    device_id: str
    name: str
    account: str
    marge_url: str


@dataclass(frozen=True, slots=True)
class StoredRow:
    """One row of the preset list the service stores for a speaker. ``slot`` is 0 for no button."""

    index: int
    slot: int
    verdict: RowVerdict
    location: str
    name: str


@dataclass(frozen=True, slots=True)
class SpeakerReading:
    """One speaker at one moment.

    ``stored_rows`` is ``None`` when the service could not be asked, which is different from an
    empty tuple (the service was asked and stores nothing).
    """

    device: DeviceRef
    reachable: bool
    info: SpeakerInfo | None = None
    presets: tuple[Preset, ...] = ()
    radio_ready: bool = False
    wedged: bool = False
    clock_epoch: int | None = None
    stored_rows: tuple[StoredRow, ...] | None = None
    error: str = ""


class ServiceStatus(str, Enum):
    """Whether the AfterTouch service answered its liveness endpoint."""

    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class ServiceReading:
    """The service at one moment. ``version`` is ``""`` when it could not be read."""

    status: ServiceStatus
    version: str = ""
    error: str = ""


class StreamVerdict(str, Enum):
    """What fetching a station's stream URL returned."""

    AUDIO = "audio"
    PLAYLIST = "playlist"
    HLS = "hls"
    NOT_AUDIO = "not-audio"
    DEAD = "dead"

    @property
    def playable(self) -> bool:
        """Only audio plays; a playlist is followed one level before it is judged."""
        return self is StreamVerdict.AUDIO


@dataclass(frozen=True, slots=True)
class StreamProbe:
    """The result of probing one stream URL, after following a playlist at most one level."""

    verdict: StreamVerdict
    status: int | None
    content_type: str
    resolved_to: str = ""


@dataclass(frozen=True, slots=True)
class StationHolder:
    """Which speaker holds a station on which button, for the alert text."""

    speaker: str
    slot: int
    name: str


@dataclass(frozen=True, slots=True)
class StationReading:
    """One distinct stream held by one or more presets, and what probing it returned."""

    stream: str
    probe: StreamProbe
    holders: tuple[StationHolder, ...]


@dataclass(frozen=True, slots=True)
class SiteReading:
    """Everything one pass read."""

    service: ServiceReading
    speakers: tuple[SpeakerReading, ...]
    stations: tuple[StationReading, ...] = ()
```

- [ ] **Step 4: Implement `domain/findings.py`**

```python
"""The kinds of fault a pass can find, and the fix each one names.

Every alert an owner receives says which fix applies, so the fix text lives beside the kind and
not in the notifier. The wording follows the design's table; station and service texts name the
limits of what was actually measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

__all__ = ["SERVICE_SUBJECT", "Finding", "FindingKind"]

#: The subject of a finding about the AfterTouch service itself rather than a speaker.
SERVICE_SUBJECT = "service"


class FindingKind(str, Enum):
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

    @property
    def fix(self) -> str:
        """The action this kind of fault needs, as the alert states it."""
        return _FIXES[self]

    @property
    def alerts(self) -> bool:
        """Does this kind reach an owner at all? ``unregistered`` is expected and never does."""
        return self is not FindingKind.UNREGISTERED

    @property
    def repairable(self) -> bool:
        """May an opt-in repair act on this kind? Decided per kind; see the M3 checkpoint."""
        return self in _REPAIRABLE


_FIXES: dict[FindingKind, str] = {
    FindingKind.SHORT: "Restore the missing preset, or choose 'Keep ours' in the AfterTouch player.",
    FindingKind.ACCOUNT_SHORT: (
        "The speaker still plays; the service's own copy is thin. Restore it before the next "
        "account sync empties the speaker: 'Take the speaker's' in the player, per button."
    ),
    FindingKind.DISAGREES: "Settle each button in the AfterTouch player: 'Keep ours' or 'Take the speaker's'.",
    FindingKind.UNREGISTERED: "Nothing: expected where the speaker reports no account (firmware 20).",
    FindingKind.WEDGED: "Press POWER on the speaker once; its state machine is stuck in setup.",
    FindingKind.UNREACHABLE: "Look at the speaker's power and network.",
    FindingKind.FELL_OFF: "Re-run the soundtouch-decloud migration step named in the detail.",
    FindingKind.CLOCK_RESET: "Repair the clock with the soundtouch-decloud clock step; HTTPS stations fail until then.",
    FindingKind.STATION_DEAD: (
        "Find the station's current stream (soundtouch-decloud validate). Probed from the watchdog's "
        "host, not the speaker: a stream that passes here can still fail on the speaker's older TLS."
    ),
    FindingKind.SERVICE_DOWN: "Look at the AfterTouch container.",
}

_REPAIRABLE = frozenset({FindingKind.SHORT, FindingKind.ACCOUNT_SHORT, FindingKind.DISAGREES})


@dataclass(frozen=True, slots=True)
class Finding:
    """One fault found in one pass.

    Attributes:
        kind: What is wrong.
        subject: The speaker's device id, ``SERVICE_SUBJECT``, or ``station:<stream url>``.
        subject_name: What a person calls the subject (the speaker's name, the station's name).
        detail: What was measured, in one line.
    """

    kind: FindingKind
    subject: str
    subject_name: str
    detail: str
```

- [ ] **Step 5: Add the two errors to `domain/errors.py`**

```python
class ServiceUnavailableError(Exception):
    """The AfterTouch service did not answer, or answered something unusable.

    Example:
        >>> str(ServiceUnavailableError("connection refused"))
        'connection refused'
    """


class ServiceAuthRequiredError(ServiceUnavailableError):
    """An admin-gated service endpoint answered 401: credentials are needed.

    Example:
        >>> isinstance(ServiceAuthRequiredError("401"), ServiceUnavailableError)
        True
    """
```

and add both names to `__all__` (sorted).

- [ ] **Step 6: Run the tests** - `.venv/bin/python -m pytest tests/test_findings.py -v`: PASS.
- [ ] **Step 7: Gate and commit** - `make test`; commit `Model what a pass reads and the faults it can find`.

---

### Task 6: Classify one reading (pure)

The judgement that turns readings into findings. This is where the live captures bit hardest,
so every rule here names the capture or the upstream code that forced it.

**Files:**
- Create: `src/soundtouch_watchdog/domain/classify.py`
- Test: `tests/test_classify.py`

**Interfaces:**
- Consumes: Task 4 `decode_stream`, `is_cloud_host`; Task 5 types.
- Produces:
  - `CLOCK_TOLERANCE_S: int = 3600`
  - `classify_site(site: SiteReading, *, now: int, clock_tolerance_s: int = CLOCK_TOLERANCE_S) -> tuple[Finding, ...]`
  - `classify_speaker(reading: SpeakerReading, *, now: int, clock_tolerance_s: int = CLOCK_TOLERANCE_S) -> tuple[Finding, ...]`
  - `compare_stored(presets: tuple[Preset, ...], rows: tuple[StoredRow, ...]) -> StoredComparison`
  - `StoredComparison(missing_on_speaker: tuple[int, ...], thin_in_service: tuple[int, ...],
    differing: tuple[int, ...], unrecallable: int)` with property `clean -> bool`

The rules, in the order `classify_speaker` applies them:

1. Not reachable, or no `/info`: `unreachable`, and nothing else. A speaker that did not answer
   tells nothing about its presets (the owner's history: 1303 unreadable readings in 11692 from
   one sleeping WiFi speaker that was never short).
2. `fell-off` if the speaker's `margeURL` is on a Bose cloud host, or the radio source is not
   READY. Both are HTTP reads; the runtime BMX URL is not read at all (item 2 of "What the
   captures changed").
3. `clock-reset` when `/clockTime`'s `utcTime` is more than `clock_tolerance_s` from `now`.
4. Radio source not READY: stop here. Presets and the state machine are not judged during the
   70-80 s the source takes to mount after boot, and presets must never be written then.
5. `wedged` (from `/now_playing`): stop here; a wedged box's preset reading is not trusted.
6. `unregistered` when `/info` reports no account: stop here. Every stored-copy kind is masked,
   because the service reads such a speaker's copy under an empty account and falls back to a
   guess (upstream `handler_stored_presets.go:173-185`); the firmware-20 capture shows the result,
   an empty copy against six presets.
7. Stored copy, only when the service was asked: compare the live presets with the stored ROWS
   by button, by decoded stream (so a legacy-form slot and its Orion-form row agree):
   `short` for buttons the service has and the speaker lacks, `account-short` for buttons the
   speaker has and the service lacks, `disagrees` for buttons both have with different streams
   or for any row the speaker cannot recall. Upstream's own `disagrees` flag is NOT used: it is
   computed from the player's cached status, which can be minutes old.

**Out of scope:**
- Streaks, thresholds, alert policy, last-known-good: M2. `classify_*` is stateless and reports
  what one reading shows.

**STOP conditions:**
- a rule above turns out to contradict a fixture (then the rule or the fixture is wrong; report
  which, do not tune the test).

- [ ] **Step 1: Write the failing tests**

The tests build readings directly (no parsing) so each rule is pinned alone; Task 9 runs the
same rules end to end from the real fixture bodies.

```python
"""Classification rules, one test per rule and per capture that forced it."""

from __future__ import annotations

import base64
from dataclasses import replace

import pytest

from soundtouch_watchdog.domain.classify import CLOCK_TOLERANCE_S, classify_site, classify_speaker, compare_stored
from soundtouch_watchdog.domain.findings import SERVICE_SUBJECT, FindingKind
from soundtouch_watchdog.domain.locations import PLAYBACK_PATH, orion_location
from soundtouch_watchdog.domain.readings import (
    DeviceRef,
    Preset,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StationHolder,
    StationReading,
    StoredRow,
    StreamProbe,
    StreamVerdict,
)

SERVICE = "http://192.0.2.10:8000"
NOW = 1_790_519_117
STREAMS = [f"https://radio{n}.example.com/live" for n in range(1, 7)]
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")


def _preset(slot: int, stream: str) -> Preset:
    location = orion_location(SERVICE, stream, f"Station {slot}")
    return Preset(slot=slot, name=f"Station {slot}", source="LOCAL_INTERNET_RADIO", location=location, stream=stream)


def _row(slot: int, stream: str, verdict: RowVerdict = RowVerdict.OK) -> StoredRow:
    return StoredRow(
        index=slot - 1,
        slot=slot,
        verdict=verdict,
        location=orion_location(SERVICE, stream, f"Station {slot}"),
        name=f"Station {slot}",
    )


SIX = tuple(_preset(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
SIX_ROWS = tuple(_row(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
HEALTHY = SpeakerReading(
    device=DEVICE,
    reachable=True,
    info=SpeakerInfo(device_id=DEVICE.device_id, name=DEVICE.name, account="1000001", marge_url=SERVICE),
    presets=SIX,
    radio_ready=True,
    clock_epoch=NOW - 5,
    stored_rows=SIX_ROWS,
)


def _kinds(reading: SpeakerReading) -> list[FindingKind]:
    return [f.kind for f in classify_speaker(reading, now=NOW)]


def test_a_healthy_speaker_has_no_findings() -> None:
    assert _kinds(HEALTHY) == []


def test_an_unreachable_speaker_is_only_unreachable() -> None:
    reading = SpeakerReading(device=DEVICE, reachable=False, error="timed out")
    findings = classify_speaker(reading, now=NOW)
    assert [f.kind for f in findings] == [FindingKind.UNREACHABLE]
    assert findings[0].detail == "timed out"
    assert findings[0].subject == DEVICE.device_id


def test_a_bose_marge_url_has_fallen_off() -> None:
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, info=replace(HEALTHY.info, marge_url="https://streaming.bose.com"))
    assert _kinds(reading) == [FindingKind.FELL_OFF]


def test_radio_not_ready_is_fell_off_and_nothing_about_presets() -> None:
    reading = replace(HEALTHY, radio_ready=False, presets=(), wedged=True, stored_rows=())
    assert _kinds(reading) == [FindingKind.FELL_OFF]


def test_a_2015_clock_is_a_reset() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=1_436_214_410)) == [FindingKind.CLOCK_RESET]


def test_a_clock_inside_the_tolerance_is_fine() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=NOW - CLOCK_TOLERANCE_S)) == []


def test_an_unread_clock_is_not_a_fault() -> None:
    assert _kinds(replace(HEALTHY, clock_epoch=None)) == []


def test_wedged_stops_before_the_stored_copy() -> None:
    assert _kinds(replace(HEALTHY, wedged=True, stored_rows=())) == [FindingKind.WEDGED]


def test_no_account_is_unregistered_and_masks_every_stored_copy_kind() -> None:
    """The firmware-20 capture: no account, and a service copy with no rows against six presets."""
    assert HEALTHY.info is not None
    reading = replace(HEALTHY, info=replace(HEALTHY.info, account=""), stored_rows=())
    assert _kinds(reading) == [FindingKind.UNREGISTERED]


def test_service_lost_the_copy_is_account_short() -> None:
    findings = classify_speaker(replace(HEALTHY, stored_rows=()), now=NOW)
    assert [f.kind for f in findings] == [FindingKind.ACCOUNT_SHORT]
    assert "1, 2, 3, 4, 5, 6" in findings[0].detail


def test_speaker_lost_a_button_the_service_has_is_short() -> None:
    reading = replace(HEALTHY, presets=tuple(p for p in SIX if p.slot != 3))
    findings = classify_speaker(reading, now=NOW)
    assert [f.kind for f in findings] == [FindingKind.SHORT]
    assert "3" in findings[0].detail


def test_a_different_station_on_a_button_disagrees() -> None:
    rows = tuple(_row(2, STREAMS[4]) if r.slot == 2 else r for r in SIX_ROWS)
    assert _kinds(replace(HEALTHY, stored_rows=rows)) == [FindingKind.DISAGREES]


def test_a_row_no_button_can_recall_disagrees() -> None:
    stray = StoredRow(index=6, slot=0, verdict=RowVerdict.NO_SLOT, location="", name="stray")
    assert _kinds(replace(HEALTHY, stored_rows=(*SIX_ROWS, stray))) == [FindingKind.DISAGREES]


def test_legacy_form_on_the_speaker_agrees_with_an_orion_row() -> None:
    """Comparing location strings would call this a disagreement; the stream is the same."""
    stream = STREAMS[5]
    encoded = base64.urlsafe_b64encode(stream.encode()).decode()
    legacy = Preset(
        slot=6,
        name="Station 6",
        source="LOCAL_INTERNET_RADIO",
        location=f"{SERVICE}{PLAYBACK_PATH}{encoded}?name=S",
        stream=stream,
    )
    reading = replace(HEALTHY, presets=(*SIX[:5], legacy))
    assert _kinds(reading) == []


def test_an_unasked_service_judges_nothing_about_the_copy() -> None:
    assert _kinds(replace(HEALTHY, stored_rows=None)) == []


def test_compare_stored_reports_each_button_once() -> None:
    presets = tuple(p for p in SIX if p.slot != 1)
    rows = tuple(r for r in SIX_ROWS if r.slot != 2)
    rows = tuple(_row(3, STREAMS[0]) if r.slot == 3 else r for r in rows)
    comparison = compare_stored(presets, rows)
    assert comparison.missing_on_speaker == (1,)
    assert comparison.thin_in_service == (2,)
    assert comparison.differing == (3,)
    assert comparison.unrecallable == 0
    assert not comparison.clean


def test_a_down_service_is_one_finding_on_the_service_subject() -> None:
    site = SiteReading(service=ServiceReading(status=ServiceStatus.DOWN, error="refused"), speakers=())
    findings = classify_site(site, now=NOW)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT)]


@pytest.mark.parametrize("verdict", [v for v in StreamVerdict if not v.playable])
def test_an_unplayable_stream_is_one_station_finding(verdict: StreamVerdict) -> None:
    station = StationReading(
        stream=STREAMS[0],
        probe=StreamProbe(
            verdict=verdict, status=404 if verdict is StreamVerdict.DEAD else 200, content_type="text/html"
        ),
        holders=(
            StationHolder(speaker="Speaker 1", slot=1, name="Station 1"),
            StationHolder(speaker="Speaker 2", slot=1, name="Station 1"),
        ),
    )
    site = SiteReading(service=ServiceReading(status=ServiceStatus.UP), speakers=(HEALTHY,), stations=(station,))
    findings = classify_site(site, now=NOW)
    assert [(f.kind, f.subject) for f in findings] == [(FindingKind.STATION_DEAD, f"station:{STREAMS[0]}")]
    assert "Speaker 1 button 1" in findings[0].detail
    assert verdict.value in findings[0].detail


def test_a_playable_stream_is_no_finding() -> None:
    station = StationReading(stream=STREAMS[0], probe=StreamProbe(StreamVerdict.AUDIO, 200, "audio/mpeg"), holders=())
    site = SiteReading(service=ServiceReading(status=ServiceStatus.UP), speakers=(), stations=(station,))
    assert classify_site(site, now=NOW) == ()
```

- [ ] **Step 2: Run to see them fail** - `.venv/bin/python -m pytest tests/test_classify.py -v`;
expected: import error.

- [ ] **Step 3: Implement `domain/classify.py`**

```python
"""Turn one reading into findings.

Stateless on purpose: this reports what ONE reading shows. Whether a finding is worth an alert
(streaks, thresholds, cooldowns) and whether it differs from the last known good state are the
alert policy's questions, not this module's.
"""

from __future__ import annotations

from dataclasses import dataclass

from .findings import SERVICE_SUBJECT, Finding, FindingKind
from .locations import decode_stream, is_cloud_host
from .readings import (
    RADIO_SOURCE,
    Preset,
    RowVerdict,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StationReading,
    StoredRow,
)

__all__ = ["CLOCK_TOLERANCE_S", "StoredComparison", "classify_site", "classify_speaker", "compare_stored"]

#: How far a speaker's clock may be from the watchdog's before it is called reset. /clockTime
#: gives a UTC epoch, so a precise bound is possible; an hour ignores ordinary drift and still
#: catches the fault that matters, a box back in 2015 after a power cut (TLS then fails).
CLOCK_TOLERANCE_S = 3600


@dataclass(frozen=True, slots=True)
class StoredComparison:
    """Where a speaker's live presets and the service's stored rows differ, button by button."""

    missing_on_speaker: tuple[int, ...]
    thin_in_service: tuple[int, ...]
    differing: tuple[int, ...]
    unrecallable: int

    @property
    def clean(self) -> bool:
        """True when both sides hold the same stream on every button and every row is recallable."""
        return not (self.missing_on_speaker or self.thin_in_service or self.differing or self.unrecallable)


def classify_site(site: SiteReading, *, now: int, clock_tolerance_s: int = CLOCK_TOLERANCE_S) -> tuple[Finding, ...]:
    """Classify everything one pass read.

    Args:
        site: The pass's readings.
        now: The watchdog's clock, epoch seconds.
        clock_tolerance_s: Allowed speaker clock offset.

    Returns:
        Findings in the order service, speakers, stations.
    """
    findings: list[Finding] = []
    if site.service.status is ServiceStatus.DOWN:
        findings.append(Finding(FindingKind.SERVICE_DOWN, SERVICE_SUBJECT, "AfterTouch service", site.service.error))
    for reading in site.speakers:
        findings.extend(classify_speaker(reading, now=now, clock_tolerance_s=clock_tolerance_s))
    findings.extend(_station(station) for station in site.stations if not station.probe.verdict.playable)
    return tuple(findings)


def classify_speaker(
    reading: SpeakerReading, *, now: int, clock_tolerance_s: int = CLOCK_TOLERANCE_S
) -> tuple[Finding, ...]:
    """Classify one speaker reading; see the rules in the module's plan task, applied in order.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading
        >>> gone = SpeakerReading(DeviceRef("192.0.2.11", "F0F000000001", "Kitchen"), reachable=False)
        >>> [f.kind.value for f in classify_speaker(gone, now=0)]
        ['unreachable']
    """
    info = reading.info
    if not reading.reachable or info is None:
        return (_speaker(reading, FindingKind.UNREACHABLE, reading.error or "did not answer"),)
    found = [*_fell_off(reading, info), *_clock(reading, now=now, tolerance_s=clock_tolerance_s)]
    if not reading.radio_ready:
        return tuple(found)
    if reading.wedged:
        return (
            *found,
            _speaker(reading, FindingKind.WEDGED, "answers, but /now_playing reports SETUP or EVENT_IN_WRONG_STATE"),
        )
    if not info.account:
        return (
            *found,
            _speaker(
                reading, FindingKind.UNREGISTERED, "/info reports no account; the service files it under 'default'"
            ),
        )
    return (*found, *_stored_copy(reading))


def compare_stored(presets: tuple[Preset, ...], rows: tuple[StoredRow, ...]) -> StoredComparison:
    """Compare live presets with the service's stored rows by button and by decoded stream.

    Args:
        presets: What the speaker reports now.
        rows: What the service stores for it.

    Returns:
        The buttons that differ, each in exactly one category.
    """
    theirs = {p.slot: p.stream or p.location for p in presets}
    ours = {r.slot: decode_stream(r.location) or r.location for r in rows if r.verdict is RowVerdict.OK}
    unrecallable = sum(1 for r in rows if r.verdict is not RowVerdict.OK)
    return StoredComparison(
        missing_on_speaker=tuple(sorted(set(ours) - set(theirs))),
        thin_in_service=tuple(sorted(set(theirs) - set(ours))),
        differing=tuple(sorted(s for s in set(ours) & set(theirs) if ours[s] != theirs[s])),
        unrecallable=unrecallable,
    )


def _fell_off(reading: SpeakerReading, info: SpeakerInfo) -> list[Finding]:
    reasons: list[str] = []
    if is_cloud_host(info.marge_url):
        reasons.append(f"account URL points at the Bose cloud ({info.marge_url})")
    if not reading.radio_ready:
        reasons.append(f"radio source {RADIO_SOURCE} is not READY")
    return [_speaker(reading, FindingKind.FELL_OFF, "; ".join(reasons))] if reasons else []


def _clock(reading: SpeakerReading, *, now: int, tolerance_s: int) -> list[Finding]:
    if reading.clock_epoch is None or abs(reading.clock_epoch - now) <= tolerance_s:
        return []
    offset_h = (reading.clock_epoch - now) / 3600
    return [_speaker(reading, FindingKind.CLOCK_RESET, f"speaker clock is {offset_h:+.1f} h from the watchdog's")]


def _stored_copy(reading: SpeakerReading) -> list[Finding]:
    if reading.stored_rows is None:
        return []
    comparison = compare_stored(reading.presets, reading.stored_rows)
    found: list[Finding] = []
    if comparison.missing_on_speaker:
        found.append(
            _speaker(
                reading,
                FindingKind.SHORT,
                f"button(s) {_buttons(comparison.missing_on_speaker)} missing on the speaker",
            )
        )
    if comparison.differing or comparison.unrecallable:
        detail = (
            f"button(s) {_buttons(comparison.differing)} differ; {comparison.unrecallable} row(s) no button can recall"
        )
        found.append(_speaker(reading, FindingKind.DISAGREES, detail))
    if comparison.thin_in_service:
        found.append(
            _speaker(
                reading,
                FindingKind.ACCOUNT_SHORT,
                f"button(s) {_buttons(comparison.thin_in_service)} missing in the service's copy",
            )
        )
    return found


def _station(station: StationReading) -> Finding:
    holders = ", ".join(f"{h.speaker} button {h.slot}" for h in station.holders) or "no preset"
    name = station.holders[0].name if station.holders else station.stream
    detail = f"{station.probe.verdict.value} (HTTP {station.probe.status}); held by {holders}"
    return Finding(FindingKind.STATION_DEAD, f"station:{station.stream}", name, detail)


def _speaker(reading: SpeakerReading, kind: FindingKind, detail: str) -> Finding:
    return Finding(kind, reading.device.device_id, reading.device.name, detail)


def _buttons(slots: tuple[int, ...]) -> str:
    return ", ".join(str(s) for s in slots) or "none"
```

- [ ] **Step 4: Run the tests** - `.venv/bin/python -m pytest tests/test_classify.py -v`: PASS.

- [ ] **Step 5: Prove the masking rule can fail** - copy `classify.py` aside, delete the
`if not info.account:` early return, run `test_no_account_is_unregistered_and_masks_every_stored_copy_kind`,
expect FAIL with `ACCOUNT_SHORT` in the list, restore from the copy.

- [ ] **Step 6: Gate and commit** - `make test`; commit `Classify one reading into findings`.

---

### Task 7: Speaker adapter (read-only)

Reads one speaker over its local HTTP API (port 8090) into a `SpeakerReading`. The speaker's XML
is untrusted network input, so it is parsed with lxml in its hardened configuration and with a
size cap.

**Files:**
- Create: `src/soundtouch_watchdog/adapters/speaker/__init__.py`
- Create: `src/soundtouch_watchdog/adapters/speaker/parse.py`
- Create: `src/soundtouch_watchdog/adapters/speaker/reader.py`
- Test: `tests/test_speaker_adapter.py`

**Interfaces:**
- Consumes: Task 4 `decode_stream`; Task 5 `DeviceRef`, `Preset`, `SpeakerInfo`, `SpeakerReading`,
  `RADIO_SOURCE`; Task 3 fixtures under `tests/fixtures/speaker/`.
- Produces:
  - `parse.py`: `MAX_BODY_BYTES = 262_144`, `SpeakerBodyError(ValueError)`,
    `parse_info(body: bytes) -> SpeakerInfo`, `parse_presets(body: bytes) -> tuple[Preset, ...]`,
    `parse_radio_ready(body: bytes) -> bool`, `parse_wedged(body: bytes) -> bool`,
    `parse_clock(body: bytes) -> int | None`
  - `reader.py`: `SPEAKER_PORT = 8090`, `HttpSpeakerReader(client: httpx2.Client, *, port: int = SPEAKER_PORT)`
    with `read(device: DeviceRef) -> SpeakerReading`

Five GETs per speaker, one at a time (the speakers' RomPager server is old; parallelism is across
speakers, never within one): `/info`, `/presets`, `/sources`, `/now_playing`, `/clockTime`.
`/now_playing` keeps its body on HTTP 500, because a wedged speaker answers 500 WITH the document
naming the fault (owner's journal, 2026-09-20). `/clockTime` is optional: a failure there leaves
the clock unread, it does not make the speaker unreachable.

**Out of scope:**
- Writing to a speaker (`/storePreset`, `/key`): M3, behind its own checkpoint.
- The telnet port 17000 and SSH: never used by the watchdog.

**STOP conditions:**
- `types-lxml` does not type an lxml call used here (then report the call; do not add
  `# type: ignore`);
- a fixture parses differently from what its README row says.

- [ ] **Step 1: Write the failing tests**

```python
"""Speaker adapter: parse the real captured bodies, refuse hostile XML, read over HTTP."""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest

from soundtouch_watchdog.adapters.speaker.parse import (
    MAX_BODY_BYTES,
    SpeakerBodyError,
    parse_clock,
    parse_info,
    parse_presets,
    parse_radio_ready,
    parse_wedged,
)
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
from soundtouch_watchdog.domain.readings import DeviceRef

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_info_of_a_registered_speaker() -> None:
    info = parse_info(_body("info_st30.xml"))
    assert info.device_id.startswith("F0F0")
    assert info.name.startswith("Speaker ")
    assert info.account
    assert info.marge_url.startswith("http://192.0.2.")


def test_info_of_the_firmware_20_adapter_has_no_account() -> None:
    assert parse_info(_body("info_fw20.xml")).account == ""


@pytest.mark.parametrize("fixture", ["presets_orion.xml", "presets_fw20.xml"])
def test_six_presets_with_decoded_streams(fixture: str) -> None:
    presets = parse_presets(_body(fixture))
    assert [p.slot for p in presets] == [1, 2, 3, 4, 5, 6]
    assert all(p.stream.startswith(("http://", "https://")) for p in presets)
    assert all(p.source == "LOCAL_INTERNET_RADIO" for p in presets)


def test_an_escaped_ampersand_in_a_stream_survives() -> None:
    slot4 = parse_presets(_body("presets_orion.xml"))[3]
    assert slot4.stream.endswith("skey:1565865957&context=fHA6LTE=")


def test_the_legacy_form_decodes_to_the_same_stream() -> None:
    legacy = parse_presets(_body("presets_legacy.xml"))[5]
    assert legacy.stream == "http://dfm.hostingradio.ru/montecarlo96.aacp"
    assert "/custom/v1/playback/" in legacy.location


def test_a_missing_button_is_simply_absent() -> None:
    assert [p.slot for p in parse_presets(_body("presets_five.xml"))] == [1, 2, 4, 5, 6]


@pytest.mark.parametrize(
    ("fixture", "ready"),
    [("sources_ready.xml", True), ("sources_fw20.xml", True), ("sources_radio_unavailable.xml", False)],
)
def test_radio_readiness_is_read_from_the_attribute(fixture: str, ready: bool) -> None:
    assert parse_radio_ready(_body(fixture)) is ready


@pytest.mark.parametrize(
    ("body", "wedged"),
    [
        (_body("now_playing_standby.xml"), False),
        (_body("now_playing_setup.xml"), True),
        (b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>", True),
    ],
)
def test_wedge_detection(body: bytes, wedged: bool) -> None:
    assert parse_wedged(body) is wedged


@pytest.mark.parametrize(
    ("fixture", "epoch"), [("clock_time_ok.xml", 1_790_519_117), ("clock_time_2015.xml", 1_436_214_410)]
)
def test_clock_is_the_utc_epoch(fixture: str, epoch: int) -> None:
    assert parse_clock(_body(fixture)) == epoch


def test_an_external_entity_is_never_resolved() -> None:
    hostile = (
        b'<?xml version="1.0"?><!DOCTYPE info [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<info deviceID="F0F000000001"><name>&xxe;</name><margeAccountUUID></margeAccountUUID>'
        b"<margeURL>http://192.0.2.10:8000</margeURL></info>"
    )
    assert "root:" not in parse_info(hostile).name


def test_an_oversized_body_is_refused_before_parsing() -> None:
    with pytest.raises(SpeakerBodyError, match="bytes"):
        parse_info(b"<info>" + b" " * MAX_BODY_BYTES + b"</info>")


def test_the_wrong_document_is_refused() -> None:
    with pytest.raises(SpeakerBodyError, match="expected <presets>"):
        parse_presets(_body("info_st30.xml"))


def _reader(routes: dict[str, tuple[int, bytes]], *, refuse: bool = False) -> HttpSpeakerReader:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if refuse:
            raise httpx2.ConnectError("connection refused", request=request)
        status, body = routes.get(request.url.path, (404, b""))
        return httpx2.Response(status, content=body)

    return HttpSpeakerReader(httpx2.Client(transport=httpx2.MockTransport(handle)))


HEALTHY_ROUTES = {
    "/info": (200, _body("info_st30.xml")),
    "/presets": (200, _body("presets_orion.xml")),
    "/sources": (200, _body("sources_ready.xml")),
    "/now_playing": (200, _body("now_playing_standby.xml")),
    "/clockTime": (200, _body("clock_time_ok.xml")),
}


def test_a_healthy_speaker_reads_completely() -> None:
    reading = _reader(HEALTHY_ROUTES).read(DEVICE)
    assert reading.reachable
    assert len(reading.presets) == 6
    assert reading.radio_ready
    assert not reading.wedged
    assert reading.clock_epoch == 1_790_519_117
    assert reading.stored_rows is None


def test_a_500_on_now_playing_keeps_the_wedge_document() -> None:
    routes = {**HEALTHY_ROUTES, "/now_playing": (500, b"<errors><error>EVENT_IN_WRONG_STATE</error></errors>")}
    reading = _reader(routes).read(DEVICE)
    assert reading.reachable
    assert reading.wedged


def test_a_missing_clock_endpoint_leaves_the_clock_unread() -> None:
    routes = {k: v for k, v in HEALTHY_ROUTES.items() if k != "/clockTime"}
    reading = _reader(routes).read(DEVICE)
    assert reading.reachable
    assert reading.clock_epoch is None


def test_a_refused_connection_is_unreachable_with_the_reason() -> None:
    reading = _reader({}, refuse=True).read(DEVICE)
    assert not reading.reachable
    assert "refused" in reading.error


def test_an_error_status_on_presets_is_unreachable_not_short() -> None:
    reading = _reader({**HEALTHY_ROUTES, "/presets": (503, b"")}).read(DEVICE)
    assert not reading.reachable
    assert reading.presets == ()
```

- [ ] **Step 2: Run to see them fail** - `.venv/bin/python -m pytest tests/test_speaker_adapter.py -v`;
expected: import error.

- [ ] **Step 3: Implement `adapters/speaker/parse.py`**

```python
"""Parse a SoundTouch speaker's XML answers into domain readings.

The body comes from the network, so it is treated as hostile: a body over MAX_BODY_BYTES is
refused before parsing, and lxml runs with entity resolution, DTD loading and network access
off. A parser is built per call because an lxml parser must not be shared between the threads
that read several speakers at once.
"""

from __future__ import annotations

from lxml import etree

from soundtouch_watchdog.domain.locations import decode_stream
from soundtouch_watchdog.domain.readings import RADIO_SOURCE, Preset, SpeakerInfo

__all__ = [
    "MAX_BODY_BYTES",
    "SpeakerBodyError",
    "parse_clock",
    "parse_info",
    "parse_presets",
    "parse_radio_ready",
    "parse_wedged",
]

#: Far above any real answer (a /presets body with six buttons is about 3 KB).
MAX_BODY_BYTES = 262_144


class SpeakerBodyError(ValueError):
    """A speaker answered with something that is not the document asked for."""


def parse_info(body: bytes) -> SpeakerInfo:
    """Read ``/info``: identity, the account the speaker reports, and its ``margeURL``."""
    root = _parse(body, "info")
    return SpeakerInfo(
        device_id=root.get("deviceID", ""),
        name=(root.findtext("name") or "").strip(),
        account=(root.findtext("margeAccountUUID") or "").strip(),
        marge_url=(root.findtext("margeURL") or "").strip(),
    )


def parse_presets(body: bytes) -> tuple[Preset, ...]:
    """Read ``/presets``: one ``Preset`` per button that holds something, ordered by button."""
    found: list[Preset] = []
    for element in _parse(body, "presets").iter("preset"):
        item = element.find("ContentItem")
        slot_text = element.get("id", "")
        if item is None or not slot_text.isdigit():
            continue
        location = item.get("location", "")
        found.append(
            Preset(
                slot=int(slot_text),
                name=(item.findtext("itemName") or "").strip(),
                source=item.get("source", ""),
                location=location,
                stream=decode_stream(location),
            )
        )
    return tuple(sorted(found, key=lambda preset: preset.slot))


def parse_radio_ready(body: bytes) -> bool:
    """Read ``/sources``: is the internet-radio source mounted?

    The entries are self-closing tags whose status is an attribute; matching a text label finds
    nothing and reports every source missing.
    """
    root = _parse(body, "sources")
    return any(item.get("source") == RADIO_SOURCE and item.get("status") == "READY" for item in root.iter("sourceItem"))


def parse_wedged(body: bytes) -> bool:
    """Read ``/now_playing``: is the state machine stuck in setup?

    Two shapes, both from the owner's journal: ``source="SETUP"`` before anyone touched the box,
    and ``EVENT_IN_WRONG_STATE`` (sent with HTTP 500) once a button was pressed.
    """
    if b"EVENT_IN_WRONG_STATE" in body:
        return True
    return _parse(body, "nowPlaying").get("source") == "SETUP"


def parse_clock(body: bytes) -> int | None:
    """Read ``/clockTime``: the speaker's UTC clock in epoch seconds, or None if it gives none."""
    value = _parse(body, "clockTime").get("utcTime", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


# No return annotation: the type is lxml's _Element, which types-lxml declares private, so
# naming it trips pyright's reportPrivateUsage. Inferred, it stays fully typed without a
# suppression, which is also why no function here takes an element as a parameter.
def _parse(body: bytes, expected: str):
    if len(body) > MAX_BODY_BYTES:
        raise SpeakerBodyError(f"refusing a {len(body)} bytes body (limit {MAX_BODY_BYTES})")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(body, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise SpeakerBodyError(f"not XML: {exc}") from exc
    if root.tag != expected:
        raise SpeakerBodyError(f"expected <{expected}>, got <{root.tag}>")
    return root
```


- [ ] **Step 4: Implement `adapters/speaker/reader.py`**

```python
"""Read one speaker over its local HTTP API."""

from __future__ import annotations

import httpx2

from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerReading

from .parse import SpeakerBodyError, parse_clock, parse_info, parse_presets, parse_radio_ready, parse_wedged

__all__ = ["SPEAKER_PORT", "HttpSpeakerReader"]

SPEAKER_PORT = 8090


class HttpSpeakerReader:
    """Reads a speaker with five sequential GETs; see Task 7 for why they are sequential."""

    def __init__(self, client: httpx2.Client, *, port: int = SPEAKER_PORT) -> None:
        """Keep the client; its timeout bounds every request."""
        self._client = client
        self._port = port

    def read(self, device: DeviceRef) -> SpeakerReading:
        """Read one speaker. Anything that did not answer, or answered garbage, is unreachable.

        Unanswered is never short: a speaker that did not answer says nothing about its presets.
        """
        try:
            info = parse_info(self._get(device, "/info"))
            presets = parse_presets(self._get(device, "/presets"))
            radio_ready = parse_radio_ready(self._get(device, "/sources"))
            wedged = parse_wedged(self._get(device, "/now_playing", keep_error_body=True))
        except (httpx2.HTTPError, SpeakerBodyError) as exc:
            return SpeakerReading(device=device, reachable=False, error=f"{type(exc).__name__}: {exc}")
        return SpeakerReading(
            device=device,
            reachable=True,
            info=info,
            presets=presets,
            radio_ready=radio_ready,
            wedged=wedged,
            clock_epoch=self._clock(device),
        )

    def _clock(self, device: DeviceRef) -> int | None:
        try:
            return parse_clock(self._get(device, "/clockTime"))
        except httpx2.HTTPError, SpeakerBodyError:
            return None

    def _get(self, device: DeviceRef, path: str, *, keep_error_body: bool = False) -> bytes:
        response = self._client.get(f"http://{device.ip}:{self._port}{path}")
        if response.is_error and not keep_error_body:
            response.raise_for_status()
        return response.content
```

`adapters/speaker/__init__.py`: a one-line docstring and
`from .reader import SPEAKER_PORT, HttpSpeakerReader` with the matching `__all__`.

- [ ] **Step 5: Run the tests** - `.venv/bin/python -m pytest tests/test_speaker_adapter.py -v`: PASS.
- [ ] **Step 6: Prove the hardening test can fail** - copy `parse.py` aside, change
`resolve_entities=False` to `resolve_entities=True` and `no_network=True` stays; run
`test_an_external_entity_is_never_resolved` on Linux; expect FAIL (the name holds `/etc/passwd`
text), restore from the copy. (On Windows the path does not exist; this RED step is Linux-only,
the test itself is valid everywhere.)
- [ ] **Step 7: Gate and commit** - `make test`; commit `Read a speaker over its local HTTP API`.

---

### Task 8: AfterTouch service adapter (read-only)

Reads the service through its UNGATED endpoints only, so the watchdog needs no admin credentials
for a pass: `/health` (liveness), `/api/control/devices` (the player's device list, keyed by IP)
and `/api/control/devices/{ip}/stored-presets/` (the service's stored ROWS). The version comes
from `/api/setup/version`, which is admin-gated when `admin_area_auth` is on; it is optional, so a
401 there yields an empty version, never a failed pass.

**Files:**
- Create: `src/soundtouch_watchdog/adapters/aftertouch/__init__.py`
- Create: `src/soundtouch_watchdog/adapters/aftertouch/models.py`
- Create: `src/soundtouch_watchdog/adapters/aftertouch/client.py`
- Test: `tests/test_aftertouch_adapter.py`

**Interfaces:**
- Consumes: Task 5 `DeviceRef`, `StoredRow`, `RowVerdict`, `ServiceUnavailableError`,
  `ServiceAuthRequiredError`; Task 3 fixtures under `tests/fixtures/service/`.
- Produces: `AfterTouchClient(client: httpx2.Client, *, base_url: str, auth: tuple[str, str] | None = None)`
  with `liveness() -> None`, `version() -> str`, `devices() -> tuple[DeviceRef, ...]`,
  `stored_rows(ip: str) -> tuple[StoredRow, ...] | None`; `MAX_SERVICE_BODY_BYTES = 4_194_304`.

`stored_rows` returns `None` when the player does not know the IP (404: a speaker whose DHCP
address changed since the player last saw it) or reports `available: false`. That is "could not
compare", never `service-down` and never a stored-copy finding.

**Out of scope:**
- `/setup/health`: never polled (12 s, SSH into every speaker, admin-gated, unversioned text,
  and false faults at a healthy site - see "What the captures changed" item 6).
- The stored-presets `repair` and `adopt` POSTs: M3.

**STOP conditions:**
- `/api/control/devices` in a capture holds a key that is not an IP address, or an entry without
  `info` (then the device-list rule needs deciding, not guessing).

- [ ] **Step 1: Write the failing tests**

```python
"""AfterTouch adapter: parse the real service bodies and map every failure to a typed error."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.aftertouch.client import MAX_SERVICE_BODY_BYTES, AfterTouchClient
from soundtouch_watchdog.domain.errors import ServiceAuthRequiredError, ServiceUnavailableError
from soundtouch_watchdog.domain.readings import RowVerdict

if TYPE_CHECKING:
    from collections.abc import Callable

FIXTURES = Path(__file__).parent / "fixtures" / "service"
BASE = "http://192.0.2.10:8000"


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _client(
    handle: Callable[[httpx2.Request], httpx2.Response], *, auth: tuple[str, str] | None = None
) -> AfterTouchClient:
    return AfterTouchClient(httpx2.Client(transport=httpx2.MockTransport(handle)), base_url=BASE, auth=auth)


def _routes(routes: dict[str, tuple[int, bytes]]) -> AfterTouchClient:
    def handle(request: httpx2.Request) -> httpx2.Response:
        status, body = routes.get(request.url.path, (404, b'{"success":false}'))
        return httpx2.Response(status, content=body)

    return _client(handle)


def test_liveness_accepts_the_real_health_body() -> None:
    _routes({"/health": (200, _body("health.json"))}).liveness()


def test_liveness_raises_when_the_service_refuses() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    with pytest.raises(ServiceUnavailableError, match="refused"):
        _client(refuse).liveness()


def test_version_comes_from_the_setup_endpoint() -> None:
    assert _routes({"/api/setup/version": (200, _body("version.json"))}).version() == "v0.137.1"


@pytest.mark.parametrize("status", [401, 404, 500])
def test_an_unreadable_version_is_empty_not_an_error(status: int) -> None:
    assert _routes({"/api/setup/version": (status, b"")}).version() == ""


def test_the_player_device_list_is_keyed_by_ip() -> None:
    devices = _routes({"/api/control/devices": (200, _body("control_devices_home.json"))}).devices()
    assert len(devices) == 6
    assert all(d.ip.startswith("192.0.2.") for d in devices)
    assert all(d.device_id.startswith("F0F0") for d in devices)
    assert all(d.name.startswith("Speaker ") for d in devices)


def test_a_401_on_the_device_list_is_an_auth_error() -> None:
    with pytest.raises(ServiceAuthRequiredError):
        _routes({"/api/control/devices": (401, b"")}).devices()


def test_an_unexpected_body_names_the_endpoint_not_the_validator() -> None:
    with pytest.raises(ServiceUnavailableError, match=r"^GET /api/control/devices: unexpected body") as caught:
        _routes({"/api/control/devices": (200, b'{"success":true,"data":[1,2]}')}).devices()
    assert "pydantic" not in str(caught.value)


def test_an_oversized_body_is_refused() -> None:
    huge = b'{"success":true,"data":{}' + b" " * MAX_SERVICE_BODY_BYTES + b"}"
    with pytest.raises(ServiceUnavailableError, match="bytes"):
        _routes({"/api/control/devices": (200, huge)}).devices()


def test_stored_rows_of_an_agreeing_speaker() -> None:
    rows = _routes({"/api/control/devices/192.0.2.11/stored-presets/": (200, _body("stored_agrees.json"))}).stored_rows(
        "192.0.2.11"
    )
    assert rows is not None
    assert [(r.slot, r.verdict) for r in rows] == [(s, RowVerdict.OK) for s in range(1, 7)]


def test_stored_rows_keep_a_no_slot_row() -> None:
    rows = _routes(
        {"/api/control/devices/192.0.2.11/stored-presets/": (200, _body("stored_no_slot_row.json"))}
    ).stored_rows("192.0.2.11")
    assert rows is not None
    assert rows[-1].verdict is RowVerdict.NO_SLOT
    assert rows[-1].slot == 0


def test_the_firmware_20_capture_has_no_rows() -> None:
    rows = _routes(
        {"/api/control/devices/192.0.2.12/stored-presets/": (200, _body("stored_fw20_rows_empty.json"))}
    ).stored_rows("192.0.2.12")
    assert rows == ()


def test_an_ip_the_player_does_not_know_is_not_comparable() -> None:
    assert _routes({}).stored_rows("192.0.2.99") is None


def test_basic_auth_is_sent_when_configured() -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx2.Response(200, content=_body("version.json"))

    _client(handle, auth=("admin", "secret")).version()
    assert seen == ["Basic YWRtaW46c2VjcmV0"]
```

- [ ] **Step 2: Run to see them fail** - expected: import error.

- [ ] **Step 3: Implement `adapters/aftertouch/models.py`**

```python
"""Boundary models for the AfterTouch service's JSON (v0.137.1).

Only the fields the watchdog reads are declared; ``extra="ignore"`` lets the rest of each body
change upstream without breaking a pass. Field names follow the wire.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

__all__ = [
    "ControlDevice",
    "ControlDevicesBody",
    "ControlInfo",
    "HealthBody",
    "StoredPresetsBody",
    "StoredRowBody",
    "VersionBody",
]


class HealthBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /health``. Its ``version`` field is NOT the release (it reads 0.0.1 on v0.137.1)."""

    status: str


class VersionBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/setup/version``."""

    version: str = ""


class ControlInfo(BaseModel, frozen=True, extra="ignore"):
    """The ``info`` block of one entry of ``GET /api/control/devices``."""

    device_id: str = ""
    name: str = ""


class ControlDevice(BaseModel, frozen=True, extra="ignore"):
    """One entry of ``GET /api/control/devices``, keyed by IP in the enclosing map."""

    info: ControlInfo | None = None


class ControlDevicesBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/control/devices``."""

    success: bool
    data: dict[str, ControlDevice] = Field(default_factory=dict[str, ControlDevice])


class StoredRowBody(BaseModel, frozen=True, extra="ignore"):
    """One row of ``GET /api/control/devices/{ip}/stored-presets/``."""

    index: int
    slot: int = 0
    location: str = ""
    name: str = ""
    verdict: str = ""


class StoredPresetsData(BaseModel, frozen=True, extra="ignore"):
    """The ``data`` block of a stored-presets answer. ``disagrees`` and ``slots`` are ignored:
    upstream computes them from the player's cached status (see Task 6, rule 7)."""

    available: bool
    rows: list[StoredRowBody] = Field(default_factory=list[StoredRowBody])


class StoredPresetsBody(BaseModel, frozen=True, extra="ignore"):
    """``GET /api/control/devices/{ip}/stored-presets/``."""

    success: bool
    data: StoredPresetsData
```

Add `"StoredPresetsData"` to `__all__` as well. `default_factory=dict[str, ControlDevice]` (a
parameterised builtin as the factory) is what keeps pyright strict from inferring
`dict[Unknown, Unknown]`; a bare `dict` factory does not.

- [ ] **Step 4: Implement `adapters/aftertouch/client.py`**

```python
"""Read the AfterTouch service over its ungated HTTP endpoints."""

from __future__ import annotations

from http import HTTPStatus
from typing import TypeVar

import httpx2
from pydantic import BaseModel, ValidationError

from soundtouch_watchdog.domain.errors import ServiceAuthRequiredError, ServiceUnavailableError
from soundtouch_watchdog.domain.readings import DeviceRef, RowVerdict, StoredRow

from .models import ControlDevicesBody, HealthBody, StoredPresetsBody, VersionBody

__all__ = ["MAX_SERVICE_BODY_BYTES", "AfterTouchClient"]

#: The largest body a pass accepts. /api/control/devices is about 7 KB per speaker.
MAX_SERVICE_BODY_BYTES = 4_194_304

_Model = TypeVar("_Model", bound=BaseModel)


class _NotFoundError(ServiceUnavailableError):
    """404: the path, or the device in it, is unknown to the service."""


class AfterTouchClient:
    """One service, reached at ``base_url`` from the watchdog's host."""

    def __init__(self, client: httpx2.Client, *, base_url: str, auth: tuple[str, str] | None = None) -> None:
        """Keep the client and the optional Basic credentials for admin-gated endpoints."""
        self._client = client
        self._base = base_url.rstrip("/")
        self._auth = auth

    def liveness(self) -> None:
        """Raise ServiceUnavailableError unless ``/health`` answers ``up``."""
        body = self._get("/health", HealthBody)
        if body.status != "up":
            raise ServiceUnavailableError(f"GET /health: status {body.status!r}")

    def version(self) -> str:
        """The service's release, or ``""`` when it cannot be read (gated, missing, broken)."""
        try:
            return self._get("/api/setup/version", VersionBody).version
        except ServiceUnavailableError:
            return ""

    def devices(self) -> tuple[DeviceRef, ...]:
        """The speakers the service's player holds, keyed by IP."""
        body = self._get("/api/control/devices", ControlDevicesBody)
        return tuple(
            DeviceRef(
                ip=ip,
                device_id=(entry.info.device_id if entry.info else "") or ip,
                name=(entry.info.name if entry.info else "") or ip,
            )
            for ip, entry in sorted(body.data.items())
        )

    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None:
        """The rows the service stores for one speaker, or None when they cannot be compared."""
        try:
            body = self._get(f"/api/control/devices/{ip}/stored-presets/", StoredPresetsBody)
        except _NotFoundError:
            return None
        if not body.data.available:
            return None
        return tuple(
            StoredRow(
                index=row.index,
                slot=row.slot,
                verdict=RowVerdict.parse(row.verdict),
                location=row.location,
                name=row.name,
            )
            for row in body.data.rows
        )

    def _get(self, path: str, model: type[_Model]) -> _Model:
        try:
            response = self._client.get(self._base + path, auth=self._auth)
        except httpx2.HTTPError as exc:
            raise ServiceUnavailableError(f"GET {path}: {exc}") from exc
        _raise_for_status(path, response.status_code)
        if len(response.content) > MAX_SERVICE_BODY_BYTES:
            raise ServiceUnavailableError(f"GET {path}: refusing a {len(response.content)} bytes body")
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:3])
            raise ServiceUnavailableError(f"GET {path}: unexpected body ({problems})") from exc


def _raise_for_status(path: str, status: int) -> None:
    if status == HTTPStatus.UNAUTHORIZED:
        raise ServiceAuthRequiredError(f"GET {path}: 401, the admin area needs credentials (watchdog.admin)")
    if status == HTTPStatus.NOT_FOUND:
        raise _NotFoundError(f"GET {path}: 404")
    if status >= HTTPStatus.BAD_REQUEST:
        raise ServiceUnavailableError(f"GET {path}: HTTP {status}")
```

`adapters/aftertouch/__init__.py`: docstring plus `from .client import AfterTouchClient` and `__all__`.

- [ ] **Step 5: Run the tests** - PASS.
- [ ] **Step 6: Gate and commit** - `make test`; commit `Read the AfterTouch service over its ungated endpoints`.

---

### Task 9: Station probe

Probes each distinct stream the presets hold. The service does NOT fetch streams on the
speakers' behalf (upstream `bmx.go:75-97` only decodes the blob), so this answers "does the
stream still exist and serve audio", measured from the watchdog's host. A stream that passes here
can still fail on the speaker's older TLS stack; the `station-dead` fix text says so (Task 5).

**Files:**
- Create: `src/soundtouch_watchdog/domain/streams.py`
- Create: `src/soundtouch_watchdog/adapters/stream/__init__.py`
- Create: `src/soundtouch_watchdog/adapters/stream/prober.py`
- Test: `tests/test_streams.py`

**Interfaces:**
- Consumes: Task 5 `StreamVerdict`, `StreamProbe`.
- Produces:
  - `domain/streams.py`: `PLAYLIST_TYPES: tuple[str, ...]`,
    `classify_stream(status: int | None, content_type: str, head: str) -> StreamVerdict`,
    `playlist_targets(body: str) -> tuple[str, ...]`
  - `adapters/stream/prober.py`: `HttpStreamProber(client: httpx2.Client, *, max_bytes: int = 4096, budget_s: float = 15.0)`
    with `probe(url: str) -> StreamProbe`

**Out of scope:**
- Deciding when stations are probed (daily in `serve`, on request in `check --stations`).

**STOP conditions:**
- a real station at C1 reads DEAD while it plays on the speaker (an ICY status line that httpx2
  rejects is the suspect): report it with the URL; the fix is a C1 decision.

- [ ] **Step 1: Write the failing tests**

```python
"""Station probe: classify what a stream URL serves, follow one playlist level, bound the read."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.stream.prober import HttpStreamProber
from soundtouch_watchdog.domain.readings import StreamVerdict
from soundtouch_watchdog.domain.streams import classify_stream, playlist_targets

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@pytest.mark.parametrize(
    ("status", "ctype", "head", "verdict"),
    [
        (200, "audio/mpeg", "", StreamVerdict.AUDIO),
        (200, "audio/aacp", "", StreamVerdict.AUDIO),
        (200, "application/ogg", "", StreamVerdict.AUDIO),
        (200, "audio/x-mpegurl", "http://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "text/plain", "#EXTM3U\nhttp://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "text/plain", "[playlist]\nFile1=http://a.example/live.mp3\n", StreamVerdict.PLAYLIST),
        (200, "application/vnd.apple.mpegurl", "#EXTM3U\n#EXT-X-VERSION:3\n", StreamVerdict.HLS),
        (200, "text/html; charset=utf-8", "<html>", StreamVerdict.NOT_AUDIO),
        (404, "audio/mpeg", "", StreamVerdict.DEAD),
        (None, "", "", StreamVerdict.DEAD),
    ],
)
def test_classify_stream(status: int | None, ctype: str, head: str, verdict: StreamVerdict) -> None:
    assert classify_stream(status, ctype, head) is verdict


def test_playlist_targets_reads_m3u_and_pls_in_order_without_duplicates() -> None:
    body = "#EXTM3U\nhttp://a.example/1\n[playlist]\nFile1=http://a.example/2\nfile2=http://a.example/1\nnot-a-url\n"
    assert playlist_targets(body) == ("http://a.example/1", "http://a.example/2")


def _prober(handle: Callable[[httpx2.Request], httpx2.Response], *, max_bytes: int = 4096) -> HttpStreamProber:
    return HttpStreamProber(httpx2.Client(transport=httpx2.MockTransport(handle)), max_bytes=max_bytes)


def test_an_audio_stream_is_playable() -> None:
    probe = _prober(
        lambda r: httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=b"\xff\xfb" * 100)
    ).probe("https://a.example/live")
    assert probe.verdict is StreamVerdict.AUDIO
    assert probe.status == 200


def test_a_playlist_is_followed_exactly_one_level() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/list.m3u":
            return httpx2.Response(
                200, headers={"content-type": "audio/x-mpegurl"}, content=b"https://a.example/inner.m3u\n"
            )
        return httpx2.Response(200, headers={"content-type": "audio/x-mpegurl"}, content=b"https://a.example/live\n")

    probe = _prober(handle).probe("https://a.example/list.m3u")
    assert probe.verdict is StreamVerdict.PLAYLIST
    assert probe.resolved_to == "https://a.example/inner.m3u"


def test_a_refused_stream_is_dead() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    assert _prober(refuse).probe("https://a.example/live").verdict is StreamVerdict.DEAD


def test_a_non_http_url_is_dead_without_a_request() -> None:
    calls: list[str] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        calls.append(str(request.url))
        return httpx2.Response(200)

    probe = _prober(record).probe("file:///etc/passwd")
    assert probe.verdict is StreamVerdict.DEAD
    assert calls == []


def test_the_read_stops_at_max_bytes() -> None:
    sent: list[int] = []

    def stream() -> Iterator[bytes]:
        for _ in range(1000):
            sent.append(1)
            yield b"\x00" * 1024

    probe = _prober(
        lambda r: httpx2.Response(200, headers={"content-type": "audio/mpeg"}, content=stream()), max_bytes=4096
    ).probe("https://a.example/live")
    assert probe.verdict is StreamVerdict.AUDIO
    assert len(sent) < 10
```

If `httpx2.Response(content=<generator>)` is not accepted by `MockTransport` in httpx2 2.13
(the httpx 0.28 API accepts an iterator of bytes), STOP and report: the byte-cap test then needs
a different seam, and the cap is the part of this task that protects the watchdog from a stream
that never ends.

- [ ] **Step 2: Run to see them fail** - expected: import error.

- [ ] **Step 3: Implement `domain/streams.py`**

```python
"""Judge what a candidate stream URL returned. Ported from soundtouch-decloud's validate logic.

The content type alone is not enough, and trusting it is the trap: an .m3u playlist is served as
``audio/x-mpegurl``, so a check for ``audio/`` passes a text file that holds no audio, and a
preset built on it is accepted and never plays. HLS is separated because the speaker cannot play
a segment list, so resolving it gains nothing.
"""

from __future__ import annotations

from http import HTTPStatus

from .readings import StreamVerdict

__all__ = ["PLAYLIST_TYPES", "classify_stream", "playlist_targets"]

PLAYLIST_TYPES = (
    "audio/x-mpegurl",
    "audio/mpegurl",
    "application/x-mpegurl",
    "audio/x-scpls",
    "application/pls+xml",
    "audio/scpls",
)
_AUDIO_LIKE = ("application/ogg", "video/mp2t")


def classify_stream(status: int | None, content_type: str, head: str) -> StreamVerdict:
    """Classify one fetch of a stream URL.

    Examples:
        >>> classify_stream(200, "audio/mpeg", "").value
        'audio'
        >>> classify_stream(200, "audio/x-mpegurl", "http://x/y").value
        'playlist'
    """
    if status is None or status >= HTTPStatus.BAD_REQUEST:
        return StreamVerdict.DEAD
    ctype = content_type.split(";", 1)[0].strip().lower()
    if "#EXT-X-" in head:
        return StreamVerdict.HLS
    if ctype in PLAYLIST_TYPES or head.lstrip().startswith(("#EXTM3U", "[playlist]")):
        return StreamVerdict.PLAYLIST
    if ctype.startswith("audio/") or ctype in _AUDIO_LIKE:
        return StreamVerdict.AUDIO
    return StreamVerdict.NOT_AUDIO


def playlist_targets(body: str) -> tuple[str, ...]:
    """The http(s) stream URLs an .m3u or .pls body lists, in order, without duplicates."""
    found: list[str] = []
    for line in body.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        candidate = text.split("=", 1)[1].strip() if text.lower().startswith("file") and "=" in text else text
        if candidate.startswith(("http://", "https://")) and candidate not in found:
            found.append(candidate)
    return tuple(found)
```

- [ ] **Step 4: Implement `adapters/stream/prober.py`**

```python
"""Probe a stream URL: fetch its first bytes, classify them, follow a playlist one level."""

from __future__ import annotations

import time
from dataclasses import replace

import httpx2

from soundtouch_watchdog.domain.readings import StreamProbe, StreamVerdict
from soundtouch_watchdog.domain.streams import classify_stream, playlist_targets

__all__ = ["HttpStreamProber"]

# Some servers answer only a player-like request, and asking for ICY metadata is what the
# speaker's own player does; a bare client can be refused where the speaker is not.
_HEADERS = {"User-Agent": "SoundTouch", "Icy-MetaData": "1"}


class HttpStreamProber:
    """Reads at most ``max_bytes`` of a stream within ``budget_s`` seconds, then closes it."""

    def __init__(self, client: httpx2.Client, *, max_bytes: int = 4096, budget_s: float = 15.0) -> None:
        """Keep the client (its timeout bounds each read) and the per-probe limits."""
        self._client = client
        self._max_bytes = max_bytes
        self._budget_s = budget_s

    def probe(self, url: str) -> StreamProbe:
        """Probe one URL, following a playlist exactly one level (never walk the open web)."""
        first, head = self._fetch(url)
        if first.verdict is not StreamVerdict.PLAYLIST:
            return first
        targets = playlist_targets(head)
        if not targets:
            return first
        inner, _ = self._fetch(targets[0])
        return replace(inner, resolved_to=targets[0])

    def _fetch(self, url: str) -> tuple[StreamProbe, str]:
        if not url.startswith(("http://", "https://")):
            return StreamProbe(StreamVerdict.DEAD, None, ""), ""
        try:
            with self._client.stream("GET", url, headers=_HEADERS) as response:
                head = self._read_head(response)
                ctype = response.headers.get("content-type", "")
                return StreamProbe(
                    classify_stream(response.status_code, ctype, head), response.status_code, ctype
                ), head
        except httpx2.HTTPError:
            return StreamProbe(StreamVerdict.DEAD, None, ""), ""

    def _read_head(self, response: httpx2.Response) -> str:
        deadline = time.monotonic() + self._budget_s
        head = b""
        for chunk in response.iter_bytes():
            head += chunk
            if len(head) >= self._max_bytes or time.monotonic() > deadline:
                break
        return head[: self._max_bytes].decode("utf-8", "replace")
```

`adapters/stream/__init__.py`: docstring, `from .prober import HttpStreamProber`, `__all__`.

- [ ] **Step 5: Run the tests** - PASS. **Step 6: Gate and commit** -
`Probe station streams from the watchdog's host`.

---

### Task 10: Read a whole site, and the in-memory site for end-to-end tests

The application use case that reads the service, every speaker (parallel across speakers,
sequential within one) and optionally every station, plus `FakeSite`: an in-process AfterTouch
service and speakers served over `httpx2.MockTransport`, so tests drive the REAL adapters and the
real use case with no monkeypatching.

**Files:**
- Modify: `src/soundtouch_watchdog/application/ports.py` (add `ServiceReader`, `SpeakerReader`,
  `StreamProber`, `Clock`, `OpenSite`, `LoadWatchdogSettings`)
- Create: `src/soundtouch_watchdog/application/site.py` (`SiteAccess`, `read_site`)
- Create: `src/soundtouch_watchdog/application/check.py` (`CheckVerdict`, `CheckResult`, `run_check`)
- Create: `src/soundtouch_watchdog/adapters/config/watchdog.py` (`WatchdogSettings`, `load_watchdog_settings`)
- Create: `src/soundtouch_watchdog/adapters/site_access.py` (`SystemClock`, `site_opener`)
- Create: `src/soundtouch_watchdog/adapters/memory/site.py` (`FakeSite`, `FakeSpeaker`, `FakeStream`, `FixedClock`)
- Modify: `src/soundtouch_watchdog/adapters/memory/__init__.py` (export them)
- Modify: `src/soundtouch_watchdog/composition/__init__.py` (two new `AppServices` fields,
  conformance assertions, `build_testing(*, spy=None, site=None, now=None)`)
- Modify: `tests/conftest.py`, `tests/test_cli_env_file.py`, `tests/test_deploy_permissions.py`
  (the eight `AppServices(...)` constructions become `dataclasses.replace(build_production(), get_config=...)`)
- Modify: `tests/conftest.py` (add the `home_site` fixture)
- Test: `tests/test_read_site.py`

**Interfaces:**
- Consumes: Tasks 5-9.
- Produces:
  - `application/ports.py` (Protocols): `ServiceReader.liveness() -> None`, `.version() -> str`,
    `.devices() -> tuple[DeviceRef, ...]`, `.stored_rows(ip: str) -> tuple[StoredRow, ...] | None`;
    `SpeakerReader.read(device: DeviceRef) -> SpeakerReading`; `StreamProber.probe(url: str) -> StreamProbe`;
    `Clock.now() -> int`; `OpenSite.__call__(settings: WatchdogSettings) -> AbstractContextManager[SiteAccess]`;
    `LoadWatchdogSettings.__call__(config_dict: Mapping[str, Any]) -> WatchdogSettings`
  - `application/site.py`: `SiteAccess(service: ServiceReader, speakers: SpeakerReader, prober: StreamProber, clock: Clock)`,
    `read_site(access: SiteAccess, *, max_parallel: int, probe_stations: bool) -> SiteReading`
  - `application/check.py`: `CheckVerdict(IntEnum)`: `FINE=0`, `FINDINGS=1`, `UNKNOWN=2`;
    `CheckResult(site: SiteReading, findings: tuple[Finding, ...], verdict: CheckVerdict, checked_at: int)`;
    `run_check(access: SiteAccess, *, max_parallel: int, probe_stations: bool, clock_tolerance_s: int) -> CheckResult`
  - `adapters/config/watchdog.py`: `WatchdogSettings` (fields in Task 11's config file),
    `load_watchdog_settings(config_dict: Mapping[str, Any]) -> WatchdogSettings`
  - `adapters/site_access.py`: `SystemClock`, `site_opener(*, transport: httpx2.BaseTransport | None = None, clock: Clock | None = None) -> OpenSite`
  - `adapters/memory/site.py`: `FakeSite(service_base: str = "http://192.0.2.10:8000")` with
    attributes `service_up: bool`, `health: bytes`, `version: bytes`, `version_status: int`,
    `stored: dict[str, bytes]`, `speakers: dict[str, FakeSpeaker]`, `streams: dict[str, FakeStream]`,
    `requests: list[str]`, and methods `add_speaker(ip: str, speaker: FakeSpeaker) -> None`,
    `transport() -> httpx2.MockTransport`; `FakeSpeaker(device_id, name, info, presets, sources,
    now_playing, clock_time, now_playing_status=200, reachable=True)`; `FakeStream(status, content_type, body)`;
    `FixedClock(now: int)`
  - `AppServices` gains `load_watchdog_settings: LoadWatchdogSettings` and `open_site: OpenSite`.

`CheckVerdict` is `UNKNOWN` (exit 2, "could not tell") when the service is down: without its
device list there is nothing to read in M1. From M2 the last snapshot supplies the list and a
down service no longer blinds the pass (design step 1).

**Out of scope:**
- State, alert policy, notifiers, `serve`: M2.

**STOP conditions:**
- more or fewer than eight `AppServices(` constructions exist outside `composition/` (recount with
  `grep -rn "AppServices(" tests src`; the plan was written against eight);
- import-linter reports `application` importing `adapters` at runtime (the settings type is
  imported under `TYPE_CHECKING` only, as the template does for `EmailConfig`).

- [ ] **Step 1: Write the failing end-to-end tests**

The site is built from the Task 3 fixtures by a `home_site` fixture in `tests/conftest.py`:

```python
@pytest.fixture
def home_site() -> FakeSite:
    """Two speakers built from the captured bodies: a registered SoundTouch 30 and the
    firmware-20 adapter, both healthy, served by one in-process AfterTouch service."""
    speaker_dir = Path(__file__).parent / "fixtures" / "speaker"
    service_dir = Path(__file__).parent / "fixtures" / "service"

    def body(name: str) -> bytes:
        return (speaker_dir / name).read_bytes()

    site = FakeSite()
    site.add_speaker(
        "192.0.2.11",
        FakeSpeaker(
            device_id="F0F000000001",
            name="Speaker 1",
            info=body("info_st30.xml"),
            presets=body("presets_orion.xml"),
            sources=body("sources_ready.xml"),
            now_playing=body("now_playing_standby.xml"),
            clock_time=body("clock_time_ok.xml"),
        ),
    )
    site.add_speaker(
        "192.0.2.12",
        FakeSpeaker(
            device_id="F0F000000002",
            name="Speaker 2",
            info=body("info_fw20.xml"),
            presets=body("presets_fw20.xml"),
            sources=body("sources_fw20.xml"),
            now_playing=body("now_playing_standby.xml"),
            clock_time=body("clock_time_fw20.xml"),
        ),
    )
    site.stored["192.0.2.11"] = (service_dir / "stored_agrees.json").read_bytes()
    site.stored["192.0.2.12"] = (service_dir / "stored_fw20_rows_empty.json").read_bytes()
    site.version = (service_dir / "version.json").read_bytes()
    return site
```

(`Path` and `FakeSite`, `FakeSpeaker` are imported at the top of `conftest.py`.)

`tests/test_read_site.py`:

```python
"""Read a whole site end to end: real adapters, real use case, in-process service and speakers."""

from __future__ import annotations

from pathlib import Path

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeStream, FixedClock
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.application.check import CheckResult, CheckVerdict, run_check
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.readings import StreamVerdict

NOW = 1_790_519_120
SETTINGS = WatchdogSettings(service_url="http://192.0.2.10:8000")
SERVICE_FIXTURES = Path(__file__).parent / "fixtures" / "service"


def _check(site: FakeSite, *, stations: bool = False) -> CheckResult:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return run_check(access, max_parallel=4, probe_stations=stations, clock_tolerance_s=3600)


def test_the_captured_site_is_healthy(home_site: FakeSite) -> None:
    """Both real speakers read clean: the firmware-20 box is unregistered, which never alerts."""
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINE
    assert [f.kind for f in result.findings] == [FindingKind.UNREGISTERED]
    assert result.site.service.version == "v0.137.1"


def test_a_lost_service_copy_is_account_short_for_the_registered_speaker_only(home_site: FakeSite) -> None:
    home_site.stored["192.0.2.11"] = (SERVICE_FIXTURES / "stored_rows_empty.json").read_bytes()
    result = _check(home_site)
    assert result.verdict is CheckVerdict.FINDINGS
    assert {(f.subject, f.kind) for f in result.findings} == {
        ("F0F000000001", FindingKind.ACCOUNT_SHORT),
        ("F0F000000002", FindingKind.UNREGISTERED),
    }


def test_an_unreachable_speaker_is_unreachable_and_nothing_else(home_site: FakeSite) -> None:
    home_site.speakers["192.0.2.11"].reachable = False
    result = _check(home_site)
    kinds = {f.subject: f.kind for f in result.findings}
    assert kinds["F0F000000001"] is FindingKind.UNREACHABLE


def test_a_down_service_is_could_not_tell(home_site: FakeSite) -> None:
    home_site.service_up = False
    result = _check(home_site)
    assert result.verdict is CheckVerdict.UNKNOWN
    assert [f.kind for f in result.findings] == [FindingKind.SERVICE_DOWN]


def test_each_speaker_is_read_one_request_at_a_time_and_every_endpoint_once(home_site: FakeSite) -> None:
    _check(home_site)
    speaker_one = [r for r in home_site.requests if "192.0.2.11:8090" in r]
    assert [r.rsplit("/", 1)[1] for r in speaker_one] == ["info", "presets", "sources", "now_playing", "clockTime"]


def test_stations_are_probed_once_per_distinct_stream(home_site: FakeSite) -> None:
    for stream in _all_streams(home_site):
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    result = _check(home_site, stations=True)
    assert result.verdict is CheckVerdict.FINE
    assert len(result.site.stations) == len(_all_streams(home_site))
    assert all(s.probe.verdict is StreamVerdict.AUDIO for s in result.site.stations)


def test_a_dead_station_names_every_speaker_holding_it(home_site: FakeSite) -> None:
    streams = _all_streams(home_site)
    for stream in streams:
        home_site.streams[stream] = FakeStream(200, "audio/mpeg", b"\xff\xfb" * 64)
    shared = "https://stream.radiotechnikum.at/CITYJAZZ"
    assert shared in streams
    home_site.streams[shared] = FakeStream(404, "text/html", b"gone")
    result = _check(home_site, stations=True)
    dead = [f for f in result.findings if f.kind is FindingKind.STATION_DEAD]
    assert len(dead) == 1
    assert "Speaker 1 button 2" in dead[0].detail
    assert "Speaker 2 button 6" in dead[0].detail


def _all_streams(site: FakeSite) -> set[str]:
    opener = site_opener(transport=site.transport(), clock=FixedClock(NOW))
    with opener(SETTINGS) as access:
        return {p.stream for d in access.service.devices() for p in access.speakers.read(d).presets if p.stream}
```

- [ ] **Step 2: Run to see them fail** - expected: import errors.

- [ ] **Step 3: Implement the ports** - append to `application/ports.py` (keep its style: each
Protocol one method; types under `TYPE_CHECKING`):

```python
class ServiceReader(Protocol):
    """The AfterTouch service, read-only."""

    def liveness(self) -> None: ...
    def version(self) -> str: ...
    def devices(self) -> tuple[DeviceRef, ...]: ...
    def stored_rows(self, ip: str) -> tuple[StoredRow, ...] | None: ...


class SpeakerReader(Protocol):
    """One speaker, read-only."""

    def read(self, device: DeviceRef) -> SpeakerReading: ...


class StreamProber(Protocol):
    """Probe one stream URL."""

    def probe(self, url: str) -> StreamProbe: ...


class Clock(Protocol):
    """The watchdog's clock, epoch seconds."""

    def now(self) -> int: ...


class OpenSite(Protocol):
    """Open the connections one pass needs, and close them afterwards."""

    def __call__(self, settings: WatchdogSettings) -> AbstractContextManager[SiteAccess]: ...


class LoadWatchdogSettings(Protocol):
    """Parse the ``[watchdog]`` section of the layered configuration."""

    def __call__(self, config_dict: Mapping[str, Any]) -> WatchdogSettings: ...
```

with, under `TYPE_CHECKING`: `from contextlib import AbstractContextManager`,
`from ..adapters.config.watchdog import WatchdogSettings`, `from ..domain.readings import DeviceRef,
SpeakerReading, StoredRow, StreamProbe`, `from .site import SiteAccess`; and the six names added
to `__all__`. The Protocol methods with more than one line in a class body need the blank line
ruff's formatter puts between them; run `ruff format` rather than hand-aligning.

- [ ] **Step 4: Implement `application/site.py`**

```python
"""Read a whole site: the service, then every speaker, then (optionally) every station."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..domain.errors import ServiceUnavailableError
from ..domain.readings import (
    DeviceRef,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerReading,
    StationHolder,
    StationReading,
)

if TYPE_CHECKING:
    from .ports import Clock, ServiceReader, SpeakerReader, StreamProber

__all__ = ["SiteAccess", "read_site"]


@dataclass(frozen=True, slots=True)
class SiteAccess:
    """The open connections of one pass."""

    service: ServiceReader
    speakers: SpeakerReader
    prober: StreamProber
    clock: Clock


def read_site(access: SiteAccess, *, max_parallel: int, probe_stations: bool) -> SiteReading:
    """Read everything one pass needs.

    Speakers are read in parallel, at most ``max_parallel`` at once, each with its own requests in
    sequence. The service's stored rows are asked for only for a speaker that answered, and only
    while the service is up.

    Args:
        access: Open connections for this pass.
        max_parallel: Most speakers (or streams) read at once.
        probe_stations: Also probe every distinct preset stream.

    Returns:
        The site reading; with the service down it holds no speakers (M1 has no stored device list).
    """
    service, devices = _read_service(access.service)
    up = service.status is ServiceStatus.UP

    def read_one(device: DeviceRef) -> SpeakerReading:
        return _read_speaker(access, device, service_up=up)

    workers = max(1, min(max_parallel, len(devices) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        speakers = tuple(pool.map(read_one, devices))
    stations = _probe_stations(access.prober, speakers, workers=max_parallel) if probe_stations else ()
    return SiteReading(service=service, speakers=speakers, stations=stations)


def _read_service(service: ServiceReader) -> tuple[ServiceReading, tuple[DeviceRef, ...]]:
    try:
        service.liveness()
        devices = service.devices()
    except ServiceUnavailableError as exc:
        return ServiceReading(ServiceStatus.DOWN, error=str(exc)), ()
    return ServiceReading(ServiceStatus.UP, version=service.version()), devices


def _read_speaker(access: SiteAccess, device: DeviceRef, *, service_up: bool) -> SpeakerReading:
    reading = access.speakers.read(device)
    if not (reading.reachable and service_up):
        return reading
    try:
        rows = access.service.stored_rows(device.ip)
    except ServiceUnavailableError:
        rows = None
    return replace(reading, stored_rows=rows)


def _probe_stations(
    prober: StreamProber, speakers: tuple[SpeakerReading, ...], *, workers: int
) -> tuple[StationReading, ...]:
    holders: dict[str, list[StationHolder]] = {}
    for reading in speakers:
        for preset in reading.presets:
            if preset.stream:
                holders.setdefault(preset.stream, []).append(
                    StationHolder(reading.device.name, preset.slot, preset.name)
                )
    streams = sorted(holders)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(streams) or 1))) as pool:
        probes = list(pool.map(prober.probe, streams))
    return tuple(
        StationReading(stream, probe, tuple(holders[stream])) for stream, probe in zip(streams, probes, strict=True)
    )
```

- [ ] **Step 5: Implement `application/check.py`**

```python
"""One read-only check: read the site, classify it, and say what the exit code should be."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING

from ..domain.classify import classify_site
from ..domain.readings import ServiceStatus, SiteReading
from .site import read_site

if TYPE_CHECKING:
    from ..domain.findings import Finding
    from .site import SiteAccess

__all__ = ["CheckResult", "CheckVerdict", "run_check"]


class CheckVerdict(IntEnum):
    """The design's exit codes: 0 fine, 1 findings, 2 could not tell."""

    FINE = 0
    FINDINGS = 1
    UNKNOWN = 2


@dataclass(frozen=True, slots=True)
class CheckResult:
    """What one check read, found, and concluded."""

    site: SiteReading
    findings: tuple[Finding, ...]
    verdict: CheckVerdict
    checked_at: int


def run_check(access: SiteAccess, *, max_parallel: int, probe_stations: bool, clock_tolerance_s: int) -> CheckResult:
    """Read and classify one site once, read-only."""
    site = read_site(access, max_parallel=max_parallel, probe_stations=probe_stations)
    now = access.clock.now()
    findings = classify_site(site, now=now, clock_tolerance_s=clock_tolerance_s)
    return CheckResult(site=site, findings=findings, verdict=_verdict(site, findings), checked_at=now)


def _verdict(site: SiteReading, findings: tuple[Finding, ...]) -> CheckVerdict:
    if site.service.status is ServiceStatus.DOWN and not site.speakers:
        return CheckVerdict.UNKNOWN
    return CheckVerdict.FINDINGS if any(f.kind.alerts for f in findings) else CheckVerdict.FINE
```

`Finding` is used in a dataclass field annotation; with `from __future__ import annotations` the
dataclass does not evaluate it, so a `TYPE_CHECKING` import is correct here.

- [ ] **Step 6: Implement `adapters/config/watchdog.py`**

```python
"""The ``[watchdog]`` configuration section, parsed once at the boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, SecretStr, field_validator

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["AdminCredentials", "Timeouts", "WatchdogSettings", "load_watchdog_settings"]


class Timeouts(BaseModel, frozen=True, extra="forbid"):
    """Every external call is bounded; these are the bounds."""

    speaker_s: float = Field(default=8.0, gt=0, le=120)
    service_s: float = Field(default=15.0, gt=0, le=300)
    stream_s: float = Field(default=10.0, gt=0, le=120)
    stream_max_bytes: int = Field(default=4096, ge=512, le=1_048_576)
    max_parallel: int = Field(default=8, ge=1, le=64)


class AdminCredentials(BaseModel, frozen=True, extra="forbid"):
    """Management API credentials, only needed to read the service version when the admin area
    is gated. Set the password through the environment or a 0600 file, never on a command line."""

    username: str = ""
    password: SecretStr = SecretStr("")

    def basic_auth(self) -> tuple[str, str] | None:
        """The pair to send, or None when no username is configured."""
        return (self.username, self.password.get_secret_value()) if self.username else None


class WatchdogSettings(BaseModel, frozen=True, extra="forbid"):
    """Everything a pass needs to know about the site."""

    service_url: str = ""
    clock_tolerance_s: int = Field(default=3600, ge=60)
    timeouts: Timeouts = Field(default_factory=Timeouts)
    admin: AdminCredentials = Field(default_factory=AdminCredentials)

    @field_validator("service_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if cleaned and not cleaned.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return cleaned


def load_watchdog_settings(config_dict: Mapping[str, Any]) -> WatchdogSettings:
    """Parse the ``watchdog`` section; a missing section gives the defaults (and an empty URL).

    Examples:
        >>> load_watchdog_settings({"watchdog": {"service_url": "http://192.0.2.10:8000/"}}).service_url
        'http://192.0.2.10:8000'
    """
    section = config_dict.get("watchdog", {})
    return WatchdogSettings.model_validate(section)
```

`extra="forbid"` is deliberate: a misspelt key in an owner's config file fails loudly instead of
silently using the default.

- [ ] **Step 7: Implement `adapters/site_access.py`**

```python
"""Open the HTTP clients one pass uses, wired to the real adapters."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

import httpx2

from ..application.site import SiteAccess
from .aftertouch.client import AfterTouchClient
from .speaker.reader import HttpSpeakerReader
from .stream.prober import HttpStreamProber

if TYPE_CHECKING:
    from collections.abc import Generator

    from ..application.ports import Clock, OpenSite
    from .config.watchdog import WatchdogSettings

__all__ = ["SystemClock", "site_opener"]


class SystemClock:
    """The host's clock."""

    def now(self) -> int:
        """Epoch seconds."""
        return int(time.time())


def site_opener(*, transport: httpx2.BaseTransport | None = None, clock: Clock | None = None) -> OpenSite:
    """Build the ``open_site`` port. Tests pass a ``FakeSite`` transport and a fixed clock.

    Streams follow redirects (stations move their endpoints); the service and speakers do not
    (neither redirects, and following one there would hide a misconfiguration).
    """
    real_clock: Clock = clock if clock is not None else SystemClock()

    # Generator, not Iterator: typeshed marks @contextmanager deprecated on an Iterator return.
    @contextmanager
    def open_site(settings: WatchdogSettings) -> Generator[SiteAccess, None, None]:
        limits = settings.timeouts
        with (
            httpx2.Client(timeout=limits.service_s, transport=transport) as service_http,
            httpx2.Client(timeout=limits.speaker_s, transport=transport) as speaker_http,
            httpx2.Client(timeout=limits.stream_s, transport=transport, follow_redirects=True) as stream_http,
        ):
            yield SiteAccess(
                service=AfterTouchClient(service_http, base_url=settings.service_url, auth=settings.admin.basic_auth()),
                speakers=HttpSpeakerReader(speaker_http),
                prober=HttpStreamProber(stream_http, max_bytes=limits.stream_max_bytes),
                clock=real_clock,
            )

    return open_site
```

Parenthesised context managers need Python 3.10's parser: they are fine on the 3.10 floor. If
ruff's target-version py310 formatter rewrites them, accept its output.

- [ ] **Step 8: Implement `adapters/memory/site.py`**

```python
"""An in-process AfterTouch service and speakers, served over httpx2.MockTransport.

Test support that lives in ``src`` by ADR 0001. It serves the captured bodies through the real
HTTP adapters, so an end-to-end test exercises parsing, error mapping and the use case together.
Every request is recorded in ``requests`` as ``"GET http://host:port/path"``.
"""

from __future__ import annotations

import json

import httpx2

from ..speaker.reader import SPEAKER_PORT

__all__ = ["FakeSite", "FakeSpeaker", "FakeStream", "FixedClock"]

_SPEAKER_PATHS = {"/info": "info", "/presets": "presets", "/sources": "sources", "/clockTime": "clock_time"}


class FakeSpeaker:
    """One speaker's bodies. Set ``reachable = False`` to make every request to it refuse."""

    def __init__(
        self,
        *,
        device_id: str,
        name: str,
        info: bytes,
        presets: bytes,
        sources: bytes,
        now_playing: bytes,
        clock_time: bytes,
        now_playing_status: int = 200,
        reachable: bool = True,
    ) -> None:
        """Hold the bodies each endpoint answers with."""
        self.device_id = device_id
        self.name = name
        self.info = info
        self.presets = presets
        self.sources = sources
        self.now_playing = now_playing
        self.clock_time = clock_time
        self.now_playing_status = now_playing_status
        self.reachable = reachable


class FakeStream:
    """What one stream URL answers."""

    def __init__(self, status: int, content_type: str, body: bytes) -> None:
        """Hold the answer."""
        self.status = status
        self.content_type = content_type
        self.body = body


class FixedClock:
    """A clock that says one time."""

    def __init__(self, now: int) -> None:
        """Keep the time."""
        self._now = now

    def now(self) -> int:
        """The fixed time."""
        return self._now


class FakeSite:
    """The service at ``service_base`` plus speakers on port 8090 of their own IPs."""

    def __init__(self, service_base: str = "http://192.0.2.10:8000") -> None:
        """Start with a healthy, empty service."""
        self.service_base = service_base.rstrip("/")
        self.service_up = True
        self.health = b'{"status":"up","version":"0.0.1"}'
        self.version = b'{"version":"v0.137.1"}'
        self.version_status = 200
        self.stored: dict[str, bytes] = {}
        self.speakers: dict[str, FakeSpeaker] = {}
        self.streams: dict[str, FakeStream] = {}
        self.requests: list[str] = []

    def add_speaker(self, ip: str, speaker: FakeSpeaker) -> None:
        """Register a speaker; it appears in the player's device list under its IP."""
        self.speakers[ip] = speaker

    def transport(self) -> httpx2.MockTransport:
        """The transport to give every httpx2 client of a pass."""
        return httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        self.requests.append(f"{request.method} {url}")
        if url.startswith(self.service_base + "/"):
            return self._service(request)
        if request.url.port == SPEAKER_PORT:
            return self._speaker(request)
        stream = self.streams.get(url)
        if stream is None:
            raise httpx2.ConnectError("no such stream", request=request)
        return httpx2.Response(stream.status, headers={"content-type": stream.content_type}, content=stream.body)

    def _service(self, request: httpx2.Request) -> httpx2.Response:
        if not self.service_up:
            raise httpx2.ConnectError("connection refused", request=request)
        path = request.url.path
        if path == "/health":
            return httpx2.Response(200, content=self.health)
        if path == "/api/setup/version":
            return httpx2.Response(self.version_status, content=self.version)
        if path.rstrip("/") == "/api/control/devices":
            return httpx2.Response(200, content=self._device_list())
        ip = path.removeprefix("/api/control/devices/").removesuffix("/stored-presets/")
        if path.endswith("/stored-presets/") and ip in self.stored:
            return httpx2.Response(200, content=self.stored[ip])
        return httpx2.Response(404, content=b'{"success":false,"error":"Device not found"}')

    def _speaker(self, request: httpx2.Request) -> httpx2.Response:
        speaker = self.speakers.get(request.url.host)
        if speaker is None or not speaker.reachable:
            raise httpx2.ConnectError("connection refused", request=request)
        if request.url.path == "/now_playing":
            return httpx2.Response(speaker.now_playing_status, content=speaker.now_playing)
        attribute = _SPEAKER_PATHS.get(request.url.path)
        if attribute is None:
            return httpx2.Response(404)
        body: bytes = getattr(speaker, attribute)
        return httpx2.Response(200, content=body)

    def _device_list(self) -> bytes:
        data = {ip: {"info": {"device_id": s.device_id, "name": s.name}} for ip, s in self.speakers.items()}
        return json.dumps({"success": True, "data": data}).encode()
```

`str.removeprefix` / `removesuffix` exist from Python 3.9: fine on the 3.10 floor.

- [ ] **Step 9: Wire the composition root**

In `composition/__init__.py`: import `load_watchdog_settings` and `site_opener`; add the two
fields to `AppServices`; add the conformance assertions
`_assert_load_watchdog_settings: LoadWatchdogSettings = load_watchdog_settings` and
`_assert_site_opener: OpenSite = site_opener()` under `TYPE_CHECKING`; in `build_production` pass
`load_watchdog_settings=load_watchdog_settings, open_site=site_opener()`; change `build_testing` to

```python
def build_testing(
    *, spy: EmailSpy | None = None, site: FakeSite | None = None, now: int = 1_790_519_120
) -> AppServices:
```

and pass `open_site=site_opener(transport=(site or FakeSite()).transport(), clock=FixedClock(now))`
plus `load_watchdog_settings=load_watchdog_settings` (parsing is pure; the real function is the
test double). Update the docstring's Args. Export `FakeSite`, `FakeSpeaker`, `FakeStream`,
`FixedClock` from `adapters/memory/__init__.py`.

- [ ] **Step 10: Close the eight hand-built `AppServices` constructions**

Each of them lists every field and swaps one. Rewrite each as

```python
test_services = dataclasses.replace(build_production(), get_config=_fake_get_config)
```

(keeping whatever function name that site uses), adding `import dataclasses` where missing. This
is not cosmetic: every new port would otherwise break all eight again, and a site that forgets a
field fails with a TypeError far from the change. After the edit:

Run: `grep -rn "AppServices(" tests`
Expected: no hits.

- [ ] **Step 11: Run the tests** - `.venv/bin/python -m pytest tests/test_read_site.py -v`: PASS;
then the whole suite through the gate.

- [ ] **Step 12: Prove the "one request at a time" test can fail** - copy `application/site.py`
aside; in `_read_speaker` read `stored_rows` BEFORE `access.speakers.read(device)`; the order test
must still pass (stored rows go to the service, not the speaker) - that is the control. Then in
`HttpSpeakerReader.read` swap the `/presets` and `/sources` reads; the test must FAIL. Restore
both from the copies.

- [ ] **Step 13: Gate and commit** - `make test`; commit `Read a whole site; in-process site for end-to-end tests`.

---

### Task 11: The `check` command and its configuration

`soundtouch-watchdog check` is the M1 deliverable: one read-only pass, a table or a JSON
envelope, and the design's exit codes. It is what checkpoint C1 runs at the owner's sites.

**Files:**
- Create: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/60-watchdog.toml`
- Create: `src/soundtouch_watchdog/adapters/cli/commands/check.py`
- Create: `src/soundtouch_watchdog/adapters/cli/render_check.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/__init__.py`, `adapters/cli/root.py`
  (register `cli_check`)
- Test: `tests/test_cli_check.py`

**Interfaces:**
- Consumes: Task 10 `run_check`, `CheckResult`, `CheckVerdict`, `AppServices.open_site`,
  `AppServices.load_watchdog_settings`.
- Produces: the `check` command: `--json`, `--stations/--no-stations`; exit 0 / 1 / 2, and 78
  (`ExitCode.CONFIG_ERROR`) when `watchdog.service_url` is unset or the section is invalid.
  `render_json(result: CheckResult, *, stations_probed: bool) -> str`,
  `render_table(result: CheckResult) -> str`.

The JSON envelope follows the tree's CLI rule: `{"ok": bool, "command": "check", "data": {...},
"skipped": [...]}`; warnings go to stderr, never into the parsed stream. `ok` is true only for
`FINE`. `skipped` names `"stations"` when they were not probed.

**Out of scope:**
- `serve`, `accept`, `test-alert`, `install-service`: M2.

**STOP conditions:**
- the `[watchdog]` section does not appear in `config --format json` output after Step 3 (then
  the defaultconfig.d glob in `pyproject.toml`'s wheel includes needs checking first).

- [ ] **Step 1: Write the failing CLI tests**

```python
"""The check command end to end: real CLI, real adapters, in-process site."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

import orjson
from lib_layered_config import Config

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.composition import AppServices, build_testing

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from soundtouch_watchdog.adapters.memory.site import FakeSite

SERVICE = {"watchdog": {"service_url": "http://192.0.2.10:8000"}}


def _factory(site: FakeSite, data: dict[str, Any]) -> Callable[[], AppServices]:
    config = Config(data, {})

    def get_config(**_kwargs: Any) -> Config:
        return config

    return lambda: dataclasses.replace(build_testing(site=site), get_config=get_config)


def test_a_healthy_site_exits_0_and_prints_one_line_per_speaker(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, SERVICE))
    assert result.exit_code == 0, result.output
    assert "Speaker 1" in result.output
    assert "Speaker 2" in result.output
    assert "unregistered" in result.output


def test_json_is_one_envelope_on_stdout(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    envelope = orjson.loads(result.stdout)
    assert result.exit_code == 0
    assert envelope["ok"] is True
    assert envelope["command"] == "check"
    assert envelope["skipped"] == ["stations"]
    assert {s["name"] for s in envelope["data"]["speakers"]} == {"Speaker 1", "Speaker 2"}
    assert [f["kind"] for f in envelope["data"]["findings"]] == ["unregistered"]
    assert envelope["data"]["service"]["version"] == "v0.137.1"


def test_findings_exit_1_and_name_the_fix(cli_runner: CliRunner, home_site: FakeSite) -> None:
    home_site.speakers["192.0.2.11"].reachable = False
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, SERVICE))
    assert result.exit_code == 1
    assert "unreachable" in result.output
    assert "power and network" in result.output


def test_a_down_service_exits_2(cli_runner: CliRunner, home_site: FakeSite) -> None:
    home_site.service_up = False
    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, SERVICE))
    assert result.exit_code == 2
    assert orjson.loads(result.stdout)["data"]["verdict"] == "unknown"


def test_an_unset_service_url_is_a_config_error(cli_runner: CliRunner, home_site: FakeSite) -> None:
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, {}))
    assert result.exit_code == 78
    assert "watchdog.service_url" in result.stderr


def test_a_misspelt_setting_is_a_config_error_naming_the_key(cli_runner: CliRunner, home_site: FakeSite) -> None:
    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "timeout": {"speaker_s": 3}}}
    result = cli_runner.invoke(cli_mod.cli, ["check"], obj=_factory(home_site, data))
    assert result.exit_code == 78
    assert "timeout" in result.stderr
    assert "pydantic" not in result.stderr
```

`cli_runner` is the existing conftest fixture; on click 8.5 (the version the gate resolves)
`result.stdout` and `result.stderr` are always separate, which is what lets the JSON test parse
stdout while warnings and errors go to stderr.

- [ ] **Step 2: Run to see them fail** - expected: `No such command 'check'`.

- [ ] **Step 3: Add `defaultconfig.d/60-watchdog.toml`** in the style of `50-mail.toml` (a header
block explaining precedence and the env-var spelling), with:

```toml
[watchdog]

# Purpose: Base URL of the AfterTouch service, as THIS host reaches it
# Type: string, http:// or https://; required
# Environment Variable: SOUNDTOUCH_WATCHDOG___WATCHDOG__SERVICE_URL=http://aftertouch.lan:8000
# .env: WATCHDOG__SERVICE_URL=http://aftertouch.lan:8000
service_url = ""

# Purpose: Largest speaker clock offset, in seconds, that is not reported as a reset
# Type: integer >= 60
clock_tolerance_s = 3600

[watchdog.timeouts]
speaker_s = 8.0
service_s = 15.0
stream_s = 10.0
stream_max_bytes = 4096
max_parallel = 8

[watchdog.admin]
# Only needed when AfterTouch's admin area is gated (admin_area_auth enabled); used to read the
# service version and nothing else. Put the password in the environment or a 0600 file:
#   SOUNDTOUCH_WATCHDOG___WATCHDOG__ADMIN__PASSWORD=...
username = ""
password = ""
```

Run: `.venv/bin/soundtouch-watchdog config --format json --section watchdog`
Expected: the section above as JSON, `password` redacted by the display adapter if it redacts
secrets (check; if it prints the empty string, that is fine while it is empty).

- [ ] **Step 4: Implement `render_check.py`**

```python
"""Render a check result as a table for people or one JSON envelope for machines."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import orjson

from soundtouch_watchdog.application.check import CheckVerdict

if TYPE_CHECKING:
    from soundtouch_watchdog.application.check import CheckResult
    from soundtouch_watchdog.domain.findings import Finding
    from soundtouch_watchdog.domain.readings import SpeakerReading

__all__ = ["render_json", "render_table"]

_VERDICT_NAMES = {CheckVerdict.FINE: "fine", CheckVerdict.FINDINGS: "findings", CheckVerdict.UNKNOWN: "unknown"}


def render_json(result: CheckResult, *, stations_probed: bool) -> str:
    """The envelope ``{ok, command, data, skipped}``; enum members are rendered by ``.value``."""
    data: dict[str, Any] = {
        "verdict": _VERDICT_NAMES[result.verdict],
        "checked_at": result.checked_at,
        "service": {
            "status": result.site.service.status.value,
            "version": result.site.service.version,
            "error": result.site.service.error,
        },
        "speakers": [_speaker_json(r, result.findings) for r in result.site.speakers],
        "findings": [_finding_json(f) for f in result.findings],
    }
    envelope = {
        "ok": result.verdict is CheckVerdict.FINE,
        "command": "check",
        "data": data,
        "skipped": [] if stations_probed else ["stations"],
    }
    return orjson.dumps(envelope, option=orjson.OPT_INDENT_2).decode()


def render_table(result: CheckResult) -> str:
    """One line per speaker, then each finding with its fix."""
    service = result.site.service
    lines = [f"service  {service.status.value}  {service.version or 'version unknown'}"]
    for reading in result.site.speakers:
        kinds = ", ".join(f.kind.value for f in result.findings if f.subject == reading.device.device_id) or "ok"
        lines.append(f"{reading.device.name:<24} {reading.device.ip:<16} {kinds}")
    for finding in result.findings:
        lines.extend(
            ("", f"[{finding.kind.value}] {finding.subject_name}: {finding.detail}", f"    fix: {finding.kind.fix}")
        )
    return "\n".join(lines)


def _speaker_json(reading: SpeakerReading, findings: tuple[Finding, ...]) -> dict[str, Any]:
    return {
        "name": reading.device.name,
        "ip": reading.device.ip,
        "device_id": reading.device.device_id,
        "reachable": reading.reachable,
        "presets": len(reading.presets),
        "radio_ready": reading.radio_ready,
        "findings": [f.kind.value for f in findings if f.subject == reading.device.device_id],
    }


def _finding_json(finding: Finding) -> dict[str, Any]:
    return {
        "kind": finding.kind.value,
        "subject": finding.subject,
        "subject_name": finding.subject_name,
        "detail": finding.detail,
        "fix": finding.kind.fix,
        "alerts": finding.kind.alerts,
    }
```

- [ ] **Step 5: Implement `commands/check.py`**

```python
"""The check command: one read-only pass over the site."""

from __future__ import annotations

import logging

from typing import TYPE_CHECKING

import lib_log_rich.runtime
import rich_click as click
from pydantic import ValidationError

from soundtouch_watchdog.application.check import run_check

from .. import safe_console
from ..constants import CLICK_CONTEXT_SETTINGS
from ..context import get_cli_context
from ..exit_codes import ExitCode
from ..render_check import render_json, render_table
from ..typed_click import option

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings

    from ..context import CLIContext

logger = logging.getLogger(__name__)

__all__ = ["cli_check"]


@click.command("check", context_settings=CLICK_CONTEXT_SETTINGS)
@option("--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope instead of the table.")
@option("--stations/--no-stations", default=False, help="Also probe every preset's stream (slow; serve does it daily).")
@click.pass_context
def cli_check(ctx: click.Context, as_json: bool, stations: bool) -> None:
    """Read the service and every speaker once, report what is wrong, never write anything.

    Exit codes: 0 fine, 1 findings, 2 could not tell (the service did not answer), 78 configuration.
    """
    cli_ctx = get_cli_context(ctx)
    settings = _settings_or_exit(cli_ctx)
    with lib_log_rich.runtime.bind(job_id="cli-check", extra={"command": "check"}):
        with cli_ctx.services.open_site(settings) as access:
            result = run_check(
                access,
                max_parallel=settings.timeouts.max_parallel,
                probe_stations=stations,
                clock_tolerance_s=settings.clock_tolerance_s,
            )
        logger.info("check finished", extra={"verdict": int(result.verdict), "findings": len(result.findings)})
    safe_console.echo(render_json(result, stations_probed=stations) if as_json else render_table(result))
    raise SystemExit(int(result.verdict))


def _settings_or_exit(cli_ctx: CLIContext) -> WatchdogSettings:
    try:
        settings = cli_ctx.services.load_watchdog_settings(cli_ctx.config.as_dict())
    except ValidationError as exc:
        for error in exc.errors():
            key = ".".join(str(part) for part in ("watchdog", *error["loc"]))
            safe_console.echo(f"Error: {key}: {error['msg']}", err=True)
        raise SystemExit(ExitCode.CONFIG_ERROR) from exc
    if not settings.service_url:
        safe_console.echo("Error: watchdog.service_url is not set (the AfterTouch service's base URL).", err=True)
        raise SystemExit(ExitCode.CONFIG_ERROR)
    return settings
```

Register `cli_check` in `commands/__init__.py` (`__all__` and import) and in `root.py`'s
`_register_commands` tuple.

- [ ] **Step 6: Run the tests** - `.venv/bin/python -m pytest tests/test_cli_check.py -v`: PASS.

- [ ] **Step 7: Run it for real, read-only, at one site** (needs the owner's host access; skip in
CI). From a host on the site's LAN:

```bash
SOUNDTOUCH_WATCHDOG___WATCHDOG__SERVICE_URL=http://<service>:8000 .venv/bin/soundtouch-watchdog check --json > /tmp/check.json; echo "rc=$?"
```

Expected: rc 0 or 1, one entry per speaker the player holds, and no finding that the owner's
existing guard does not also report. Anything else is a C1 input, not something to fix inside
this task.

- [ ] **Step 8: Gate and commit** - `make test`; commit `Add the read-only check command`.

---

## Checkpoint C1: decide before M2 is written

Run, read-only, at each of the owner's three sites (the site list is in the private context
file), from a host on that site's LAN:

```bash
SOUNDTOUCH_WATCHDOG___WATCHDOG__SERVICE_URL=http://<service>:8000 soundtouch-watchdog check --json --stations > check-<site>.json; echo "rc=$?"
```

Compare each result with that site's existing guard for the same minutes (its journal, or a
manual `soundtouch_presets.py check`). What C1 must establish, and what each answer changes:

| Question                                                                             | If yes                                                          | If no                                                                                   |
|--------------------------------------------------------------------------------------|-----------------------------------------------------------------|-----------------------------------------------------------------------------------------|
| Every speaker the guard knows is in the player's device list, none extra             | M2 keeps `/api/control/devices` as the list                     | M2 adds the setup list as a second source; the placeholder rule of item 5 comes back    |
| Every finding the watchdog reports, the guard also reports (or it is `unregistered`) | classification stands                                           | the rule that produced the extra finding is fixed before M2, with the body as a fixture |
| Every station the speakers play probes `audio`                                       | the prober stands                                               | add an ICY-status fallback (Task 9 STOP condition), with the failing URL as a fixture   |
| A speaker's clock reads within an hour of the host                                   | `clock_tolerance_s = 3600` stands                               | measure the real spread and set the default from it                                     |
| A wedged speaker was captured during the week                                        | replace the synthetic `now_playing_setup.xml` with the real one | keep it, still marked synthetic in the fixtures README                                  |

**Decisions for the owner at C1** (asked one at a time, each with a recommendation):

1. **Is version 1 released after M2 (alerting, read-only) with repair as a later minor, or only
   after M3?** Recommendation: release after M2. The owner's own history is 18.7 days, 11692
   runs and one real write, and the one repair incident was self-inflicted; alerting is the part
   that is missing today, repair is the part that can hurt.
2. **Heartbeat.** An outside dead-man ping (for example an ntfy topic the owner's phone expects
   hourly), a "watchdog started after N hours down" message on start, or both. Recommendation:
   the start message in M2 (free), the outside ping as an opt-in setting.
3. **`install-service` as a command, or a documented unit file.** Recommendation: the command,
   because the tree's rule for scheduled jobs is to set run identity and file modes explicitly and
   verify as the target user, and a command can do that check where a copied file cannot.
4. **The corrections in "What the captures and the review changed"**: confirm, or say which to
   revisit.

Record each answer in `EXECUTION-USER-REVIEW.md` (git-ignored, repo root) under the user
decisions section, then write the M2 tasks against them.

---

## Self-review (run against the design, after writing this plan)

**Spec coverage.** Design section -> where it lands:

| Design                                                            | Plan                                                                      |
|-------------------------------------------------------------------|---------------------------------------------------------------------------|
| Stations going off the air                                        | Task 9 (probe), Task 6 (`station-dead`), M2 daily interval                |
| Restore versus repair                                             | Task 6 `compare_stored` (which side lacks what), M3                       |
| The speaker that falls off after an upgrade                       | Task 6 `fell-off`, M2 last-known-good diff and service version change     |
| Installable service plus skill                                    | M2 install paths, M4 skill                                                |
| Email AND ntfy                                                    | M2 notifiers                                                              |
| Reference: service copy plus last-known-good                      | Task 6 (service rows), M2 (last-known-good per speaker)                   |
| One watchdog per service, speakers from the service               | Task 8 `devices()`, Task 10 `read_site`                                   |
| One `serve` loop, per-check intervals                             | M2                                                                        |
| Finding kinds table                                               | Task 5 (all but `service-upgraded`, moved into alert text; see HIGH plan) |
| Alert policy (streak, threshold, cooldown, recovery)              | M2                                                                        |
| One pass, steps 1-7                                               | steps 1-2 Task 10; 3, 4, 5, 7 M2; 6 M3                                    |
| Facts: two location forms                                         | Task 4, Task 7, Task 6 legacy-agrees test                                 |
| Facts: adapters answer the same JSON                              | not needed: the watchdog never calls the adapters (item 7)                |
| Facts: sharing is account-wide                                    | Correction 9, M3 per-account window                                       |
| Facts: the player caches its view                                 | Correction 4 (rows only), M3 verify-after-write                           |
| Facts: stored-presets API                                         | Task 8                                                                    |
| Facts: firmware 20 reports no account                             | Task 6 rule 6, Task 10 end-to-end test                                    |
| Facts: admin gate                                                 | Task 8 (ungated reads, optional version, Basic auth)                      |
| Facts: clock                                                      | Correction 3, Task 7 `/clockTime`                                         |
| Facts: radio source mounts late                                   | Task 6 rule 4                                                             |
| Error handling: bounded calls                                     | Tasks 7-9 (timeouts, byte caps, budgets), Task 10 `max_parallel`          |
| Absent is not broken                                              | Task 6 rule 1, M2 hold semantics                                          |
| Repair guards                                                     | M3                                                                        |
| Nothing silent; `--json`; exit 0/1/2                              | Task 11                                                                   |
| State survives restarts, atomic, corrupt file replaced            | M2 `StateStore`                                                           |
| Secrets from env or 0600 file; scrubber                           | Task 10 `AdminCredentials` (`SecretStr`), Task 11 config comments         |
| Testing: real bodies as fixtures, one producing and one not       | Task 3, Tasks 6-10                                                        |
| Testing: inject at the ports, no monkeypatching of our code       | Task 10 `FakeSite` over `MockTransport`                                   |
| Testing: replay against real journals                             | M2                                                                        |
| Testing: repair RED-first per guard                               | M3                                                                        |
| Testing: live read-only days, then one repair                     | C1, C2, C3                                                                |
| Release                                                           | M4                                                                        |
| Open questions: ntfy public topic, `wedged` repair, template docs | M2 (skill warning), cut (HIGH plan), M4                                   |

**Placeholder scan.** No TBD or "fill in"; every code step carries its code. The M2-M4 tasks are
deliberately not written (see the top of the detailed plan); their components are in the MID plan.

**Type consistency.** Checked across tasks: `SpeakerReading.stored_rows` (Tasks 5, 6, 7, 10),
`StoredRow` / `RowVerdict.parse` (5, 8), `FakeSpeaker` keyword arguments (10 conftest, 10 site),
`build_testing(*, spy, site, now)` (10, 11), `CheckVerdict` values against the design's exit
codes (10, 11), `WatchdogSettings` fields against `60-watchdog.toml` (10, 11).

**Verified while writing.** The code of Tasks 3-11 was extracted from this plan and run: pytest
on Python 3.10 (all passing), pyright strict (0 errors), and ruff under this repo's config with
the file at its repo path. Task 3's leak test was also run on the raw captures, where it must
fail and did (19 failures). What was NOT run: the `check` command module and Task 2's edits, which
need the template's CLI around them; their tests are written and run inside their tasks.
