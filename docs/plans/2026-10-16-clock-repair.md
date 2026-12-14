# Clock-reset repair over ssh: implementation plan (OPEN-WORK rank 29)

> **For Claude:** carry this out task by task with bitranox:process-agents-subagent-driven-development.
> Steps are checkboxes.

**Goal:** `clock-reset` becomes repairable and opt-in. The watchdog runs
`ssh root@<ip> ntpd -q -n -p <source>` and checks the result with a fresh `/clockTime` read.
Every attempt is reported.

**Owner decision:** 2026-10-16, "Move it into watchdog now" (EXECUTION-USER-REVIEW.md, user
decisions). The design and M3 amendments are in e9b19c3.

**Architecture:**

- The planner and the verdict are pure, in `domain/clock_repair.py`.
- The `ClockSetter` port has an ssh adapter.
- The repair step runs inside `run_pass`, under the lock, after the read and before `_judge`.
- Each attempt is recorded per speaker in state. The record is written before the first ssh call.
- The report goes out under a new message part, `repairs`. It stays owed until a notifier
  carries it.

**Global constraints:** the same as `docs/plans/2026-10-12-message-switches.md`: Python 3.10, no
StrEnum, pyright strict, ruff, lint-imports, ASCII text, functions of about 20 lines, `__all__`,
RED first, a mutation arm per guard, test doubles in `adapters/memory/`, no monkeypatching of
our own code.

Run the gate with `make test`. bmk rewrites floors in `Makefile` and `pyproject.toml`. Before
committing that churn, check each new floor's Requires-Python against >=3.10. If a third-party
release breaks the gate, fix it on main in its own worktree, then rebase this branch.

Commit messages are written to a file and committed with `git commit -F` and explicit paths. No
AI attribution line.

**Facts measured 2026-10-16:**

- The speakers' OpenSSH 6.6 accepts root with auth method `none` (probed as the
  `soundtouch-watchdog` account in the home site's service container).
- `ConnectTimeout` covers only the connect and the banner. An ssh to a speaker on flaky Wi-Fi hung
  the per-site keeper until systemd killed it. Every ssh call therefore needs a subprocess
  `timeout=` plus `ServerAliveInterval=5` and `ServerAliveCountMax=2`.

---

### Task 1: Judge the clock against the time it was read - DONE (cce8883)

`SpeakerReading.clock_read_at`, the reader's `now=` seam, the `site_opener` wiring and the
`classify._clock` judgement. Tests cover the reader, classify, the wiring and `run_pass`; six
mutation arms were killed.

### Task 2: Domain - clock-reset is repairable, plus a pure planner

**Files:**

- `domain/findings.py:80-90,124,153`
- `domain/repair.py:200`
- `domain/repair_types.py` (add `RefusalReason.NO_TIME`)
- new `domain/clock_repair.py`
- `tests/test_findings.py:34`, `tests/test_repair_plan.py`, new `tests/test_clock_repair_plan.py`

**Consumers of `repairable`:**

- `repair.py:200` `_account_of`: once clock-reset is repairable it would fall through to
  `_slots_to_adopt` and refuse with `PLAN_STALE`. Add a module constant
  `_PRESET_KINDS = frozenset({ACCOUNT_SHORT})` and refuse every other kind with
  `KIND_NOT_ENABLED`.
- `watchdog.py:463`: handled in Task 3.
- `tests/test_findings.py:37`: update.

**Types in `clock_repair.py`:**

- `ClockReading(epoch: int | None, read_at: int)`
- `ClockSetAttempt(source, returncode, detail, fix=None)`, with `ok` meaning returncode 0; `fix` is
  what the owner can run to clear the failure, kept apart from `detail` (Task 7, owner 2026-10-18)
- `ClockRepairResult` (str, Enum): `held`, `did-not-hold`, `not-verified`, `no-source-answered`,
  `not-connected`, `in-progress`, `interrupted`, `dry-run`, `no-time`. `not-connected` means ssh
  itself failed (rc 255, the timeout 124, or an ssh binary that could not start: 126, or is
  missing: 127) on every source, so ntpd never ran.
  `no-source-answered` means ssh got in at least once, but ntpd failed everywhere.
- `ClockRepairRecord(at, result, clock_before, source, clock_after, detail, reported: bool,
  fix=None)`: `fix` is the first fix an attempt named; the state stores it as an optional field, so
  a record saved without it loads with `None`
- `ClockRepairPolicy(enabled, dry_run, kinds, window_s, tolerance_s, threshold)`
- `ClockPlan(finding, dry_run, clock_before)`: built WITHOUT `ip` (Task 2, 57ff1c5). The
  caller (Task 6) takes the address from the finding's `DeviceRef`, never from the plan.

**Functions in `clock_repair.py`:**

- `clock_candidates(findings)`: every clock-reset finding of this pass, sorted by subject. The
  design repairs the FIRST faulty reading (design, "Repair is OPT-IN, repair-once"; Q1).
- `plan_clock_repair(finding, reading, *, record, policy, now) -> ClockPlan | Refusal`. It checks
  in this order:
  1. `DISABLED`
  2. `KIND_NOT_ENABLED`
  3. `IN_WINDOW`: `record.at + window_s > now`, for every result except `not-connected`, dry runs
     included (Q4: an attempt where ssh never got in starts no window). A budget stop starts a
     window only when ntpd ran on some source (`no-time`); a stop after only ssh failures is
     `not-connected`, and a speaker the budget never reached has no record (Task 6, owner
     2026-10-16).
  4. `REPORT_OWED`: the last record is not reported yet (an `in-progress` one never counts). The
     speaker waits until a notifier took the report; a report no notifier carries is settled at
     once, so it never holds anything (Task 7, owner 2026-10-16, "Wait for the report").

  The READY and confirmed checks are deliberately absent (design, "Repair guards").
- `precondition(plan, fresh: ClockReading, *, tolerance_s) -> Refusal | None`: `NOT_ANSWERING`
  when the epoch is None, `STATE_MOVED` when the clock is already inside tolerance.
- `judge_clock(attempts, verify, *, tolerance_s) -> ClockRepairResult`
- `interrupt_stale(records)`: turns `IN_PROGRESS` into `INTERRUPTED`.

**New fix text:** "The watchdog sets the clock over ssh when [watchdog.repair] kinds lists
clock-reset; by hand: the soundtouch-decloud clock step. HTTPS stations fail until then."

**RED tests:**

- [ ] `test_repairable_kinds_are_account_short_and_clock_reset`
- [ ] `test_a_clock_reset_finding_is_never_planned_as_an_adopt`: kills a missing `_PRESET_KINDS`
  check.
- [ ] `test_each_refusal_in_order`: parametrised DISABLED, KIND_NOT_ENABLED, IN_WINDOW and
  REPORT_OWED (Task 7), at
  `window_s - 1` against none at `window_s`.
- [ ] `test_a_dry_run_is_planned_and_marked`
- [ ] `test_a_clock_already_right_on_the_re_read_is_state_moved`
- [ ] `test_an_unread_re_read_is_not_answering`
- [ ] `test_judge` (held, did-not-hold, not-verified, no-source-answered, not-connected)
- [ ] `test_a_not_connected_record_starts_no_window`: kills counting `not-connected` as a repair.
- [ ] `test_interrupt_stale_keeps_the_window`
- [ ] `test_every_clock_reset_of_the_pass_is_a_candidate`

**Commit:** `feat(domain): clock-reset is repairable; pure clock repair planner (rank 29, task 2)`.

### Task 3: Config - `[watchdog.repair.clock]`

**Files:**

- `adapters/config/watchdog.py:428-521,708-731,1077`
- `defaultconfig.d/60-watchdog.toml:205-262`
- `tests/test_repair_settings.py`
- `tests/test_watchdog_settings.py`, which pins the TOML to the model
- `CONFIG.md`

**Model:** `ClockRepairSettings`, frozen, with `extra="forbid"`:

- `ntp_servers: tuple[str, ...] = ()`: each entry is an IP literal or a hostname matching
  `[A-Za-z0-9][A-Za-z0-9.-]{0,252}`, never with a leading `-`. The value is pasted into a remote
  shell command, so this validation is the injection guard.
- `ssh_timeout_s: int = Field(30, ge=5, le=120)`
- `ssh_user = "root"`, under the same pattern
- `ssh_binary = "ssh"`

It is added as `RepairSettings.clock`. `_account_short_only` becomes `_repairable_only`. `kinds`
keeps its default `["account-short"]`, so the clock repair stays off until a site opts in.

**RED tests:**

- [ ] clock-reset may be enabled for repair
- [ ] disagrees is still refused
- [ ] an injecting `ntp_servers` entry is refused (`"a;reboot"`, `"-x"`, `"a b"`)
- [ ] the shipped TOML matches the model's defaults
- [ ] a clock-only repair needs no `speaker_service_url` and no confirm hold (Q2, owner
  2026-10-16); adding `account-short` brings both refusals back; `pass_deadline_s` still binds a
  clock-only repair. One test per arm.

The TOML block gets `# Purpose:` and `# Type:` comments, and says that `clock_tolerance_s = 60`
matches the old soundtouch-clock keeper.

**Commit:** `feat(config): [watchdog.repair.clock]; clock-reset accepted in repair kinds (rank 29, task 3)`.

### Task 4: `ClockSetter` port and `SshClockSetter`

**Files:**

- `application/ports.py`:
  - a `ClockSetter` Protocol with `sources() -> tuple[str, ...]`,
    `set_from(ip, source) -> ClockSetAttempt` and `call_budget_s`
  - `SpeakerReader.read_clock(device) -> ClockReading`
- `adapters/speaker/reader.py`: `read_clock` makes one GET under its own deadline and stamps it
  with `self._now()`.
- new `adapters/process.py`: `run_command`, `NOT_FOUND` and `TIMED_OUT` move here from
  `adapters/systemd/host.py`, which keeps a re-export. This is a pure move in its own commit.
- new `adapters/speaker/ssh_clock.py`
- new `adapters/memory/clock.py`, holding `RecordingClockSetter`

**`SshClockSetter`:** its argv is

```text
<binary> -F /dev/null -o HostKeyAlgorithms=+ssh-rsa -o PubkeyAcceptedAlgorithms=+ssh-rsa
  -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2
  -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=<state dir>/known_hosts
  -o LogLevel=ERROR <user>@<ip> "ntpd -q -n -p <source>"
```

It runs with `timeout_s=ssh_timeout_s`.

**`sources()`:** the configured `ntp_servers`, then the default gateway, then `pool.ntp.org`,
with duplicates removed. The gateway comes from `ip route show default` (5 s timeout, regex
`default via (\d+\.\d+\.\d+\.\d+)`). A non-zero rc means no gateway.

**Changed host key:** when stderr says "REMOTE HOST IDENTIFICATION HAS CHANGED", the attempt's
detail says briefly `ssh host key changed`, and its `fix` is the sentence naming the command:
`the speaker's ssh host key changed; if it was reset, run: ssh-keygen -R <ip> -f <known_hosts>`.

**RED tests (`tests/test_ssh_clock.py`):**

- [ ] the exact argv list
- [ ] rc 0 is ok
- [ ] rc 255 is a failed attempt, with the tail of stderr
- [ ] a timeout gives rc 124
- [ ] the gateway is parsed and de-duplicated
- [ ] no `ip` binary skips the gateway
- [ ] a stalled ssh is cut by the timeout: a real `tmp_path/ssh` whose body is
  `#!/bin/sh` / `exec sleep 60`, with the timeout set short through `model_construct`. Skipped
  on win32.
- [ ] `read_clock` reads only `/clockTime`

**Commits:** `refactor(adapters): run_command moves to adapters/process.py`, then
`feat(speaker): ClockSetter port and ssh adapter (rank 29, task 4)`.

### Task 5: State - per-speaker clock repair records

**Files:** `application/state.py`, `adapters/state/document.py`, `tests/test_state_store.py`.

`StoredState.clock_repairs: Mapping[str, ClockRepairRecord]`, where `fresh()` gives `{}`. Schema
v1 grows the documented way: `clock_repairs: dict[str, ClockRepairDoc] =
Field(default_factory=dict)`, with strict fields and the result stored by its value.

**RED tests:**

- [ ] a state file without the field loads with its default
- [ ] a record survives a round trip
- [ ] an unknown result is corrupt

**Commit:** `feat(state): per-speaker clock repair records (rank 29, task 5)`.

### Task 6: The repair step in a pass, and its composition

**Files:**

- new `application/clock_repair.py`
- `application/watch_pass.py`
- `application/serve.py`
- `adapters/config/watchdog.py`: `pass_config` builds the `ClockRepairPolicy`
- `composition/__init__.py`
- new `tests/test_clock_repair_pass.py`

**Order inside `run_pass`, under the lock:**

1. `interrupt_stale`
2. `read_site`
3. a preliminary `classify_site`
4. `clock_candidates`
5. `repair_clocks`
6. the site reading is patched with each held speaker's verify read
7. `_judge`
8. save

A clock that held raises no `clock-reset`. One that did not hold keeps its finding, and the
ordinary alert follows.

**`repair_clocks`, per speaker:**

1. Plan.
2. Check the remaining repair budget covers one clock read, re-read with `read_clock`, then check
   the precondition.
3. A dry run writes a `DRY_RUN` record ("would run ..."). Its window starts too.
4. A live run first checks the remaining repair budget covers the gateway lookup, one call and
   the verify read. If a check before a speaker's first call fails, the speaker gets no record (no
   write-ahead either), the step logs one warning and stops; it and the speakers after it are
   planned again on the next pass. Otherwise it writes ahead: it saves an `IN_PROGRESS` record
   before the first ssh call.
5. It tries the sources in order, and the first rc 0 wins. Before each further try it checks the
   remaining repair budget covers one more call and the verify read. When the budget is spent the
   step stops: after attempts where ssh never got in (rc 255, 124, 126 or 127) it records
   `NOT_CONNECTED` (no window, retried next pass); after one where ntpd ran it records `NO_TIME`,
   whose window starts (owner 2026-10-16, "Follow Q4").
6. Verify with `read_clock`, and judge the result.
7. Write the record with `reported=False`, and log one structured line.

**Budget:** `Deadline.after(repair_budget_s)` on monotonic time, wall time from the step's start:
every read, lookup and call is checked against what is left before it starts, at its own bound,
a dry run's reads included. The pass deadline reserves this budget on top of one slow pass, and a
live clock repair's budget must cover one speaker (2 x `speaker_budget_s` + 5 s + `ssh_timeout_s`).

**Several speakers per pass:** allowed. A power cut resets every speaker at once, and a write
touches one speaker only. The budget bounds the step, and the per-speaker window is the brake.
There is no site latch: a failed ntpd leaves the clock as wrong as it was.

**Wiring:** `ServePorts.clock_setter: ClockSetter | None = None`. Composition builds
`SshClockSetter` only when `enabled`, not `dry_run`, and `CLOCK_RESET` is in `kinds` (the G29
rule). `check` and `accept` never repair.

**RED tests (`run_pass`, FakeSite, the real FileStateStore, FakeClock, `RecordingClockSetter`):**

- [ ] a reset clock is set, verified, and raises no alert
- [ ] the first source that answers wins
- [ ] when every source fails, the record says no-source-answered and the alert stands
- [ ] when ssh never gets in, the record says not-connected and the next pass tries again (Q4)
- [ ] inside the window nothing is sent (`window_s - 1` against `window_s`)
- [ ] a clock already right on the re-read is not touched
- [ ] a dry run sends nothing and records once per window
- [ ] disabled, or the kind off: nothing is sent
- [ ] the write-ahead record survives a kill (`SimulatedKill`); the next pass marks it
  `INTERRUPTED` and sends nothing
- [ ] three reset speakers are all repaired in one pass
- [ ] the budget stops further speakers
- [ ] nothing on the read path can set a clock

Until Task 7 is merged, no site puts `clock-reset` into `kinds`.

**Commit:** `feat(serve): clock repair step inside the pass (rank 29, task 6)`.

### Task 7: The repair report message

**Files:**

- `domain/routing.py`
- new `domain/clock_report.py`
- `adapters/config/watchdog.py`
- `defaultconfig.d/64-watchdog-messages.toml`
- `application/watch_pass.py`
- `application/serve.py`
- `tests/test_routing.py`, `tests/test_serve_loop.py`

**Routing:**

- Add `MessagePart.REPAIRS = "repairs"`, switched per notifier by the key `repairs = true`.
- `Routed.repairs` is keyed by (device id, at).
- A record with `reported=False` rides in every message until a carrier takes it. A duplicate is
  possible, a loss is not.
- `recorded_state` marks the carried records `reported=True` by compare-and-mark.
- When no notifier carries the part, it is settled at once and a warning is logged.

**Each report says:**

- the speaker
- the clock before, in UTC and as an offset
- every source tried, with its rc
- the fix, on a `Fix:` line of its own after `Tried:`, when an attempt named one (none otherwise):
  its own field, so it is whole however many sources the `Tried:` rc entries fill (owner
  2026-10-18, "Own 'Fix:' line")
- the source used
- the verified clock after
- the result
- when the window ends

Every field goes through `strip_control_characters` and `clip`.

**RED tests:**

- [ ] the report's content
- [ ] the switch leaves the part out
- [ ] an undelivered report is resent
- [ ] a delivered report is marked and not resent
- [ ] reports no notifier carries settle at once

**Commit:** `feat(messages): every clock repair is reported, switch repairs (rank 29, task 7)`.

### Task 8: self-check, packaging, docs

**self-check** (`application/self_check.py`): `ProblemKind.SSH_MISSING`, through a `which`
port. It is checked only when the composition rule would build the setter.

**Docs:**

- `docs/examples/compose.yaml`: clock repair needs a derived image with `openssh-client`,
  `iproute2` and a passwd entry for UID 10001 (Q3).
- README.
- CONFIG.md: the clock table, the opt-in steps, resetting `known_hosts`, and that
  `clock_tolerance_s = 60` matches the old keeper.
- INSTALL.md: retire soundtouch-clock.service only after a live dry-run week.
- CHANGELOG, Unreleased.

**RED tests:**

- [ ] ssh-missing is reported only when the clock repair is live (three arms)

**Commit:** `feat(self-check): ssh-missing when clock repair is on; docs (rank 29, task 8)`.

---

## Open questions for the owner (asked one at a time, before the task that needs each)

1. **When to repair.** SETTLED by the design: the first faulty reading ("Repair is OPT-IN,
   repair-once"), without the confirm hold. The fresh re-read is the confirmation.
2. **Clock-only repair settings.** ANSWERED 2026-10-16, "Only with account-short":
   `speaker_service_url` and `alerts.confirm_hold_s > 0` are required only when `kinds` contains
   `account-short`. The `pass_deadline_s` rule binds every enabled repair, because the clock repair
   also spends `repair_budget_s` inside the pass.
3. **Compose** (Task 8). The uv image has no ssh, and its bare UID 10001 has no passwd entry.
   Recommended: support clock repair on the systemd route in this release, and document the
   derived image for compose.
4. **A failed connect.** ANSWERED 2026-10-16, "No, retry next pass": only an attempt where ssh
   got in and ntpd actually ran starts the 6 h window. ssh's own failures (rc 255) or the timeout
   on every source are recorded as `not-connected` and retried on the next site pass.
