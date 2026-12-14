# soundtouch-watchdog M3 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development (recommended) or bitranox:process-plan-executor to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An opt-in repair-once: with `repair.enabled`, a repairable fault that has stood through
the confirm hold and a quiet period is put right once per account per window, verified across
every speaker of the account, mailed every time, and latched off after any repair that did not
hold or could not finish. Every guard is written RED-first. M3 ends at checkpoint C3 (one
supervised repair at the home site) and ships as a minor release (1.1.0) after version 1 (C1
decision 1).

**Architecture:** The M1/M2 layering stays. A pure domain decides WHAT to repair and whether it
held (`domain/repair.py`: plan, refusal, window, latch, judgement); an application use case
performs it over a new `RepairWriter` port (`application/repair.py`: re-read, write, settle,
verify); one adapter writes (`AfterTouchWriter.adopt`, the service's per-slot adopt; no speaker
is ever written, Task 1 row 2); the M2 pass (`run_pass`) calls the use
case at most once per pass, inside the state lock, before the policy fold, and records the
repair's window in the state file BEFORE the first request leaves. Tests drive the real adapters
through `FakeSite`, which learns to accept writes, to change a speaker between two reads or at a
time on the fake clock, and to share a preset across the speakers of one account the way the
service does.

**Tech Stack:** as M2 (Python 3.10-3.14, uv, bmk, rich-click, lib_layered_config, lib_log_rich,
pydantic 2, httpx2, lxml, orjson, btx_lib_mail, filelock, platformdirs, tzdata, pytest, pyright
strict, ruff, import-linter). A task takes the best, most modern library for its job; a dependency is never
avoided for its own sake (owner, 2026-09-28).

## Global Constraints

Everything under "Global Constraints" in `docs/plans/2026-09-27-soundtouch-watchdog-implementation.md`
and in `docs/plans/2026-09-28-soundtouch-watchdog-m2.md` still binds, verbatim, EXCEPT that M3 is the
one milestone allowed to write, and only as below. The M4 plan's Global Constraints bind every
push this milestone makes. M3 adds:

- Read-only unless `watchdog.repair.enabled = true` AND `watchdog.repair.dry_run = false`. With
  `enabled` false, composition wires a `RefusingRepairWriter` (every method raises); with
  `dry_run` true, it wires a `RecordingRepairWriter` (records what it was asked, sends nothing).
  Neither can send a request even through a bug in the layers above it; the live
  `HttpRepairWriter` is wired only when both switches say live. Tests run a whole `serve` loop on
  `FakeSite` in each mode and assert zero write requests. No object reachable from the read path
  (`SiteAccess`, which every pass builds) has a write method: the service's adopt lives on a
  separate `AfterTouchWriter` that composition builds only when both switches say live (G29), so
  the barrier is a runtime one, not only the read-only `ServiceReader` type.
- Amended 2026-10-16 (owner: "Move it into watchdog now", OPEN-WORK rank 29): a SECOND write
  exists, the speaker clock over ssh (`ntpd -q -n -p <source>`) for `clock-reset`. It is per
  speaker, has its own `ClockSetter` port and per-speaker window, and does not go through the
  adopt machinery below; the rest of this list still holds for preset repair.
- Exactly one PRESET write exists: the service's `POST /api/control/devices/<ip>/stored-presets/adopt`
  with `{"slot": n}` (for `account-short`). Never a speaker write (the speaker's `/storePreset`
  was cut with `short` repair at Task 1, C2 row 2), never the POWER key, never
  `/stored-presets/repair` (drop), never a DELETE, never anything under `/api/setup/`.
- Only an Orion location reaches the service's copy: the relative form `/station?data=...`, or
  the absolute form whose host:port is the configured `watchdog.repair.speaker_service_url`;
  never the legacy `custom/v1/playback` form, never an absolute location at a loopback,
  link-local, Bose or other host. Adopt copies the speaker's location byte for byte into the
  account's copy, and sharing then writes it to every speaker of the account. A relative location
  resolves against the Orion base URL the service's BMX registry advertises, so repair also
  refuses unless that registry, as this pass read it, puts the Orion base URL at
  `speaker_service_url`'s host:port (Task 1, C2 row 6).
- No write races a person's change: a fault is repaired only after M2's confirm hold has
  confirmed its key, every slot the repair would write has itself been seen faulty for at least
  that hold (a slot that joins an already confirmed key has passed no hold of its own), AND the
  account's readings stood unchanged for the quiet period (`watchdog.repair.quiet_s`), which is
  longer than the sharing and cache window, measured from the persisted account view (decision
  3) to the precondition re-read immediately before the first request, with `now` from the
  `Clock` port.
- At most one repair per pass for the whole site, and at most one per account per
  `watchdog.repair.window_s` (default 21600 s). Any request sent starts the window, and the window
  is written to the state file (write-ahead) BEFORE the first request; a repair that was
  interrupted (a crash, a kill, the pass deadline) is found on the next load and latches.
- Every attempted repair is mailed (never silent), and every repair message names account-wide
  preset sharing and every speaker of the account it was checked on.
- A repair that did not hold, that left any other speaker of the account worse than before, or
  that was interrupted latches automatic repair off for the whole site until
  `soundtouch-watchdog repair-reset`. A state file that had to be replaced starts latched while
  repair is enabled.
- Every guard has a test that fails when the guard is removed, proven by a mutation arm (compuse
  toolbox `mutation_arm`), not by reading.
- No live write without the owner's go-ahead for that write (C3). No other repairer the owner
  runs may repair the same account while the watchdog may (C3 prerequisite).
- No measured figure from the owner's sites enters a tracked file: C2 and C3 results (counts,
  durations, host:port values, account and speaker numbers, timings) go to the git-ignored
  `docs/plans/m3-site-results.local.md`; this plan records only the decision taken from them, and
  a changed default is committed with a message that names no site figure. Nor does a tracked
  file describe the owner's private monitoring (its rules, its behaviour, what it found) or its
  incidents (what happened, how long, how often): a tracked plan may say that a recorded incident
  spread one wrong write account-wide, and no more; the rest stays in the private context file.
- M3 ships as a minor release through the M4 release tasks; every outward step there stays an
  OWNER GATE, and every push is preceded by the private-data scan of the exact sha (M4 Task 9).

---

## Inputs, frozen

- Branch `watchdog-plans` from `watchdog-m2` at `155b144` (M2 Tasks 1-11 built and reviewed).
  M2 Tasks 12-17 are being built; their outline rows in the M2 plan are the interfaces this plan
  builds on (`StateStore` schema v1 with `schema_version: Literal[1]`, `Notifier` and `deliver`,
  `run_pass`, the `serve` loop with `Clock` and `Sleeper`, the confirm hold, `accept`,
  `self-check`, `install-service`, the compose example).
- The design, `docs/plans/2026-09-27-soundtouch-watchdog-design.md` ("Repair guards", "One pass"
  step 6, the facts on sharing and the player's cache).
- The M1 plan's HIGH and MID sections (M3 row: guards; C3: one deliberate repair on one speaker)
  and correction 9 (one window per ACCOUNT, `disagrees` never automatic, `account-short`
  service-side through the player's per-slot adopt, `short` from last-known-good).
- The C1 decisions in `EXECUTION-USER-REVIEW.md` (git-ignored): decision 1 (version 1 ships
  after M2; repair later as a minor) and decision 4 (the ten corrections confirmed; correction 9
  is revisited at C2 before any repair code).
- The owner's private monitoring, read in the private context file (git-ignored) for its rules.
  What this plan takes from it is stated below as this plan's own decisions and guards, with its
  own reasons; nothing about that system (its rules, files, figures or behaviour) is recorded in
  this public repo. A recorded incident spread one wrong write account-wide; that is the shape
  every guard below is built against.
- Upstream AfterTouch source at `v0.137.1`, read 2026-09-28: `POST .../stored-presets/adopt`
  takes `{"slot": n}` (1 to the button count), asks the speaker again itself rather than trusting
  the cached status, answers 409 when the speaker holds nothing in that slot, and returns the
  stored-presets payload; `POST .../stored-presets/repair` drops rows by position (not used);
  `POST .../preset/{slot}` stores a ContentItem through the player (not used, decision 9).
  Re-read at the tag deployed at the home site (Task 1 Step 4; the tag is in the local results
  file): the adopt handler and the routes are
  unchanged; the relative Orion form is now the canonical one (upstream issue 769: a speaker
  resolves `/station?data=...` against the registry's Orion base URL, and preset sharing compares
  locations in canonical form); the stored-presets GET refreshes a stale speaker status first.
- `.bitranox/sdd/final-review-triage.md` (git-ignored): no row is deferred to M3 by verdict. Row 7
  (one button can give `account-short` AND `disagrees`) was closed in M2 Task 4 and matters here:
  a button that is in both is refused by decision 1 (see the guard table).
- The code as built: `FindingKind.repairable` (`domain/findings.py`) still returns `short`,
  `account-short` AND `disagrees`, and `tests/test_findings.py::test_repairable_kinds_are_the_three_the_design_names`
  pins those three, contradicting correction 9. Task 3 fixes it RED-first (to `account-short`
  only, since Task 1 cut `short`). `Finding` carries no
  slot numbers; `compare_stored` (`domain/classify.py`) is what yields them.
- The M4 plan (released first as 1.0.0): its Global Constraints, Task 9 (pre-push proof) and
  Tasks 10, 13 and 14 are how this milestone reaches the public repo, PyPI and the central mirror.

## What C2 must confirm before M3 is built

The M1 plan wanted M3 written after C2 (the read-only week of `serve` at the home site). This plan
is written now, against the C1 answers, so every value below is an assumption until C2 answers it.
Task 1 walks this list with the C2 journal and records each answer in the git-ignored
`docs/plans/m3-site-results.local.md`; this table then gets a "C2 decision" column holding only
the decision ("kept", "cut `short`", "streak 2"), never a figure. A "no" amends the named task
before any code is written.

| #  | Assumption                                                                                                                                                | How C2 answers it                                                                                         | If C2 says otherwise                                                                                                                                                       | C2 decision                                                                                       |
|----|-----------------------------------------------------------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------|
| 1  | `account-short` is the fault worth repairing: it occurs, and never spuriously                                                                             | count `account-short` keys in the week and their causes; the owner compares them with his private sources | spurious ones: Task 4 requires the finding on two consecutive passes before planning; none at all: keep, it is the latent cause of the preset loss the design exists for   | kept                                                                                              |
| 2  | a speaker-only `short` (speaker lost a button the account copy still holds) occurs often enough to earn a speaker write                                   | count `short` findings whose cause is the service copy (not `accept_may_fix`) in the C2 week              | none: cut `short` repair (Task 6 speaker writer, Task 3 store planning); M3 ships `account-short` only; Task 2 drops `store_gap_s`                                         | cut `short` repair (owner, Task 1)                                                                |
| 3  | a fault that survived the confirm hold and the quiet period is not a transient                                                                            | whether any `short` or `account-short` in the week cleared by itself after its confirm hold               | any self-clearing one after the hold: Task 4 `choose_repair` waits for the key's streak to reach 2                                                                         | kept: no repairable fault in the week, so no evidence either way                                  |
| 4  | the window is per ACCOUNT, 6 h (correction 9, confirmed by C1 decision 4)                                                                                 | how many accounts, speakers per account, and whether any speaker changed account in the week              | a speaker seen under two accounts: the owner is asked (OQ-M3-1); a different length: Task 2 default only                                                                   | kept: per account; OQ-M3-1 not asked                                                              |
| 5  | a both-sides loss (button gone from speaker AND the service copy) is NOT repaired, because it is indistinguishable from a deliberate delete in the player | whether the week holds a deliberate preset change and how `accept` handled it                             | the owner asks for it: a new decision with its own guard (refuse while any `accept` ran in the last window) goes to the owner before Task 3; not assumed here              | kept: no deliberate change in the week                                                            |
| 6  | every Orion preset at the site names ONE service host:port that the speakers reach, and it is not loopback                                                | read-only: decode every speaker's `/presets` in the C2 snapshot; list distinct host:port values           | several: Task 2 accepts a list; loopback or none: `short` repair is cut (as row 2); legacy form only: adopt can never act there (Task 3 refuses legacy), so tell the owner | amended (owner, Task 1): the relative form is the safe form; the host check moves to the registry |
| 7  | the AfterTouch version at the home site still has `/stored-presets/adopt` with body `{"slot": n}`                                                         | the version in the C2 journal (every alert carries it); re-read upstream source at that tag               | changed: Task 6 follows the new shape with a new fixture; gone: `account-short` repair is cut and M3 is re-scoped with the owner                                           | kept: adopt and routes unchanged at the deployed tag                                              |
| 8  | account-wide sharing (v0.137.0+) still spreads one write to every speaker of the account within about 10 s, and the player's cache lags about 60 s        | C2 is read-only and cannot measure a write; it only confirms the version did not change                   | `quiet_s`, `settle_s` and `verify_after_s` (Task 2) are settings with provisional defaults; C3 measures them and sets the defaults                                         | kept: provisional defaults, C3 measures                                                           |
| 9  | a pass at the home site finishes well inside the M2 pass deadline, leaving room for a repair phase                                                        | the per-pass log line's duration over the week (max and 99th percentile)                                  | little headroom: Task 2 refuses `repair.enabled` with the default deadline and names the minimum; the owner raises the deadline                                            | kept                                                                                              |
| 10 | radio source not READY is a boot window, never a steady state at a repairable moment                                                                      | how long `unreachable` keys with the not-READY detail lasted                                              | long not-READY stretches: no change (the guard refuses to write then); only the message wording names it                                                                   | kept                                                                                              |
| 11 | no speaker at the home site reports no account                                                                                                            | `unregistered` keys in the week                                                                           | one does: no change, repair refuses such a speaker (decision 1); noted because no firmware-20 speaker has been watched live by this code                                   | kept                                                                                              |
| 12 | any other repairer the owner runs is observe-only for C3 and after                                                                                        | owner confirms at Task 1 (OQ-M3-2)                                                                        | it cannot: the watchdog's repair stays disabled at the home site; C3 moves to the owner's choice of site or waits                                                          | observe-only for C3 and after (OQ-M3-2 (a))                                                       |

The first M3 task is gated on C2: it does not start until the C2 week is over and recorded,
including the owner's comparison with his private sources (M2 plan: "Checkpoint C2 follows Task
17").

## Elephants in the room (checked before writing)

- **Scope for one builder.** Eleven tasks plus C3, about the size of M2 Tasks 12-17. The risk is
  concentrated in Tasks 6-10 (the first code in this repo that writes, and the CLI that can
  trigger it); Tasks 2-5 are pure and cheap. One builder, test-first, one review per task, as M2
  (owner's build process A).
- **Riskiest assumption 1: what adopt does to the other speakers of the account.** Upstream
  source says adopt takes the speaker's side for one slot into the account's stored copy; it does
  not say whether the service then pushes that to the other speakers. Nothing read-only can
  measure it. Answered by decision 7 (verify EVERY speaker of the account after any write, latch
  on any speaker left worse), by decision 4 (adopt only when every speaker of the account holds
  the same station in that slot, so a push can change nothing), and by C3, which measures it on
  one account under supervision.
- **Riskiest assumption 2: a speaker-only `short` barely exists.** The preset loss the design
  exists for begins on the service side: the account's stored copy loses a row
  (`account-short`), and a later account sync carries the gap to the speakers. So the fault that
  earns a repair is `account-short`, and it is repaired with NO speaker write at all. `short`
  repair was to be built only if C2 row 2 showed it occurs; it did not, and Task 1 cut it.
- **Riskiest assumption 3: the location a speaker can follow.** The watchdog may reach the service
  at `127.0.0.1` (compose beside AfterTouch with host networking); an Orion location with that host
  resolves to the speaker itself and never plays. Decision 5 makes the speaker-reachable URL
  explicit. A relative Orion location (the form the player writes, and the only one C2 found)
  names no host: the speaker resolves it against the registry's Orion base URL. So decision 4
  checks the registry against that URL, and an absolute location against it directly.
- **Riskiest assumption 4: two repairers.** The owner may run another repairer on the same
  speakers. Two repairers racing on one account is how a wrong write spreads. C2 row 12 and the C3
  prerequisites make any other repairer observe-only first. The watchdog's own `repair` command is
  a second repairer too; decision 14 binds it to the same lock, window, latch, write-ahead and
  deadline.
- **Riskiest assumption 5: a repair survives the process.** A pass can end inside its repair
  phase (the pass deadline's exit 70, `docker stop`, systemd's stop timeout, an OOM kill). If the
  window lived only in the end-of-pass state write, the restarted watchdog would repeat the write.
  Answered by the write-ahead record (decision 2) and the stop timeouts (decision 11).
- **Adopt versus rebuild.** Adopt: upstream's own per-slot adopt (the service's store write and
  its locking are upstream's, and it re-asks the speaker itself); M2's lock, confirm hold, fold,
  digest, notifiers and `FakeSite`. Rebuild: the repair logic itself, because no public code does
  it, and this design's sources (the account's own copy and last-known-good, never a hand-kept
  preset set) and its per-account window are its own.
- **Is the real problem solved?** The service-side loss (`account-short`) is repaired once
  confirmed, service-side, with no speaker write. A wrong write spreading account-wide (the
  recorded incident's shape) is closed by construction: `disagrees` is never repaired, only empty
  slots are ever written, only an Orion location that resolves to the configured host (relative,
  with the registry pointing there, or absolute at that host), adopt only where every
  speaker of the account already agrees, every write is verified on every speaker of the account,
  and one bad or interrupted outcome turns repair off until a person looks.

## Decisions this plan takes (autonomous; logged in EXECUTION-USER-REVIEW.md)

1. **Repairable kinds.** Amended 2026-10-16 (rank 29): `clock-reset` is repairable too, through
   the ssh clock write above; everything below is about preset repair.
   `account-short` only, for each slot where the speaker's preset equals its
   last-known-good. Never: `short` (cut at Task 1 because C2 row 2 saw no speaker-only loss; it is
   alerted with its fix line, and a speaker write would be the riskiest write in the design),
   `disagrees` (correction 9: a person's choice, and a wrong write there spreads account-wide),
   a button that is in both `account-short` and
   `disagrees` (triage row 7), a both-sides loss (indistinguishable from a deliberate delete in the
   player; the alert and its `accept` hint stay), `wedged` (POWER is a toggle; design), any kind
   no write can fix, a speaker reporting no account or `unregistered` (preset sharing skips it and
   its effect was never measured). `FindingKind.repairable` is narrowed to `account-short`
   RED-first (Task 3), and its docstring states this rule instead of pointing at a checkpoint. `plan_repair` re-derives the slots from the reading with `compare_stored`, since a
   `Finding` carries none, and a test pins that the planned slots equal the buttons the finding's
   detail names.
2. **The window is per account** for preset repair, and per speaker for `clock-reset` (rank 29) (`window_key(account)`; C1 decision 4 confirmed correction 9,
   M1 plan correction 9), 6 h by default, plus at most one repair per pass for the whole site. A
   repair that may send a request records its window first: after the precondition re-read passes
   and before the first request, the pass saves (through `StateStore`, under the held lock) a
   `RepairRecord` with result `IN_PROGRESS` for the account, then replaces it with the outcome. A
   record found `IN_PROGRESS` by a holder of the state lock, right after its load, means
   "interrupted" (`interrupt_stale`, Task 4): the window stands, the latch is set
   (`INTERRUPTED`), and the start message names it. Only a lock holder converts: a reader without
   the lock (`self-check`, the `repair` command's first read before its quiet wait) may be looking
   at the running pass's own record during its repair phase, so it leaves the record as it is and
   shows "repair in progress (the next pass decides whether it was interrupted)"; the `repair`
   command judges windows and the latch only after it holds the lock (decision 14(c)). A refusal
   sends nothing and starts nothing; a
   crash between the write-ahead and the first request latches although nothing was sent, which
   fails closed and costs one `repair-reset`.
3. **Repair waits for the confirm hold and a quiet period, then acts before the fold.** This plan
   never repairs on the first faulty reading, because a first reading can land in the 10-70 s
   window in which a deliberate delete in the player has reached the account's copy but not yet
   every speaker (sharing about 10 s, the player's cache about 60 s: design), which reads as
   `account-short` with the speaker still equal to last-known-good, and adopting then would revert
   the delete on every speaker. So:
   - **Confirmed** is decided exactly as M2's fold decides it, by one shared predicate:
     `is_confirmed(prior: KeyState | None, finding: Finding, *, now: int, policy: AlertPolicy)
     -> bool` is true when this pass's fold, as built, would make the key's alert due (its
     streak reaches the threshold and, where the kind has a confirm hold, `prior.confirm_at is not None and now
     >= prior.confirm_at`), or when `prior.alerted` is true and the fault is found again on this
     pass (the case the `repair` command meets after a dry-run `serve` already alerted). Task 4
     extracts the predicate from `_arm` in `domain/policy.py` without changing behaviour (M2's
     policy tests stay green) so the fold and `choose_repair`, which runs BEFORE the fold, cannot
     disagree. `choose_repair` plans only for a confirmed key (`NOT_CONFIRMED` otherwise); the
     hold is `alerts.confirm_hold_s`, 5 min by default (M2 decision 12), and the settings refuse
     `repair.enabled` while it is 0 (G3d), since the hold is one of the layers below.
   - **Confirmed per slot as well as per key.** A key is kind plus speaker (`Finding.subject`),
     and the slots live only in the detail, so a slot that turns faulty while its speaker's key
     already stands confirmed (a person deletes a second preset while the first slot's fault
     stands: after a refusal, a window or a latch, or when a dry-run site is switched live)
     would ride on the old confirmation. For that slot the quiet period would be the only layer,
     held up by one line (`observe_accounts` resetting `at`), whereas a key's first fault has the
     hold AND the quiet period. So repair confirms per slot too: the account view records, per
     speaker and slot, when each repairable slot was first seen faulty (`AccountView.slot_since`;
     a repairable slot is one `compare_stored` yields for a repairable finding, the same
     derivation `plan_repair` uses), and `choose_repair` refuses `SLOT_NOT_CONFIRMED`, naming the
     slot, unless every repairable slot of the target for the planned kind has been faulty for at
     least `confirm_hold_s`; a slot the pass reading shows faulty but the view has no time for (a
     recheck pass that did not read the account whole) counts as young. It refuses the whole plan rather than leaving the young slot out: a partial
     repair would start the account's window and leave the young slot to wait a whole window, and
     a young slot next to an old one is exactly the moment a person may be editing. The slot time
     is kept independently of `at` (below), so the per-slot hold and the quiet period are two
     layers for a joining slot (G18d, G18f), as the key's hold and the quiet period are for a
     first fault (G18c).
   - **Quiet** is measured against a persisted **account view**: `AccountView(at: int,
     presets: Mapping[str, tuple[Preset, ...]], stored: Mapping[str, tuple[StoredRow, ...]],
     slot_since: Mapping[str, Mapping[int, int]])`, every speaker of the account by device id,
     kept in `WatchState.account_views` under `window_key(account)` (Task 4 field, Task 5 schema
     v2). `observe_accounts` runs on every pass BEFORE `choose_repair`: for an account with a
     repairable finding on this pass whose every speaker (by `account_devices`, decision 4) this
     pass read (answered, stored copy readable), it takes the view when none exists and replaces
     its presets and stored rows (with `at = now`) when any speaker differs from it, keeping `at`
     when none does; independently of that, it keeps each repairable slot's `slot_since` while the
     slot stays faulty, sets `now` for a slot newly faulty and drops a slot no longer faulty; it
     drops the view of an account that this pass read whole and found no repairable fault in; an
     account the pass did not read whole keeps its view unchanged. `choose_repair` copies the view into the plan
     (`RepairPlan.quiet_view`); with no view it refuses `NOT_QUIET` ("account not read whole
     since the fault"). `precondition(plan, fresh, *, now, quiet_s)` refuses `NOT_QUIET` when
     `now - plan.quiet_view.at < quiet_s`, or when any speaker of the account in `fresh` differs
     from the view; `now` is `run_repair`'s `clock.now()` read after the fresh re-read.
     "Differs" compares per speaker and slot the decoded stream and the name of each preset, and
     each stored row's slot, verdict, decoded stream and name (never the raw location, so the
     same station respelt in another location form, relative or absolute, is not a change). A
     view that the precondition refused as changed
     is replaced by the fresh re-read (`run_pass` takes it from the outcome's `before`, which
     holds that re-read, and applies the slot rule above to its re-classification), so the quiet
     period restarts from the change.
   - The precondition re-read reads every speaker of the account itself, because a confirm-hold
     recheck pass may read only the held speakers. Its checks run in a fixed, documented order,
     and each refuses with its own reason, so a test can assert the exact reason and a mutation
     of one check shows up as a different reason rather than hiding behind the next check: (1) the
     target answered (`NOT_ANSWERING`); (2) every other speaker of the account answered, and
     every speaker of the account, the target included, has a readable stored copy
     (`ACCOUNT_NOT_READ`, because quiet cannot be judged on a speaker that was not read); (3) the
     target's radio source is READY (`RADIO_NOT_READY`); (4) the target still matches
     `planned_from` for every planned slot, its preset and its stored row for that slot
     (`PLAN_STALE`, G1, G9); (5) every speaker of the account holds the slot with the
     same decoded stream and name as the target (`ACCOUNT_DIVERGES`, decision 4(c)); (6) quiet
     (`NOT_QUIET`).
   - The `repair` command (decision 14) builds its view from its own first read of the account
     (`at` = the clock at that read; `slot_since` taken from the persisted view for a slot faulty
     in both, else the clock at that read) and waits `quiet_s`, or longer until every repairable
     slot of the target has stood for `confirm_hold_s`, before the lock; the same slot check in
     `choose_repair` and the same `precondition` then judge it.

   `quiet_s` defaults to 180 s (sharing plus the cache lag with margin). Both numbers are
   provisional: C2 row 3 confirms the hold is enough, C3.4 measures sharing and the cache lag and
   sets `quiet_s`; the settings refuse a `quiet_s` shorter than the last `verify_after_s`. On the
   confirming pass, repair still runs before the fold and before any message: a repair that held raises no alert, its "repaired"
   message replaces it, and a repair that did not hold is named in every later alert of that key
   (`KeyState.repair_note`). The outage a repair shortens is lengthened by the hold, not by a
   further pass.
4. **Source of truth for a write.** `account-short`: adopt, which takes the speaker's current
   preset, and only when (a) the target's preset equals its last-known-good on the decoded stream
   and name (else `SOURCES_DISAGREE`), (b) its location is the relative Orion form, or the
   absolute Orion form with the configured `speaker_service_url` host:port (else
   `FOREIGN_LOCATION`: an absolute location at a Bose, loopback, link-local or other host, and
   the legacy form, which the Global Constraints never write), (b2) the service's BMX registry,
   as this pass read it, advertises its Orion service (base URL ending in
   `/core02/svc-bmx-adapter-orion/prod/orion`) at `speaker_service_url`'s host:port (else
   `HOST_MISMATCH`, also when the registry could not be read or names no Orion service: a
   relative location resolves wherever the registry points, so this is what covers the speakers'
   side; in AfterTouch's DNS mode the registry advertises a Bose host, and repair then refuses,
   which fails closed), and
   (c) every speaker of the account answers (else `ACCOUNT_NOT_READ`) and every one of them holds
   that slot with the same decoded stream and name as the target (else `ACCOUNT_DIVERGES`: sharing
   is account-wide, so adopting one speaker's station where a peer holds another or none would
   overwrite the peer). (c) is checked twice: by `plan_repair` on every peer the pass read, and by
   `precondition` on the fresh account-wide re-read, which covers the peers a recheck pass did not
   read. "Every speaker of the account" is `account_devices`, which `choose_repair` computes from
   the pass's readings (`info.account`) AND from every `Baseline.account` in the state: a peer
   that does not answer has no `info` and so no account of its own, and is known only by its
   last-known-good; leaving it out would let a sleeping peer pass (c) unseen. `plan_repair`
   takes `account_devices` and refuses `ACCOUNT_NOT_READ` for a member missing from, or not
   answering in, `account_readings`. Without a last-known-good for the speaker (a first run)
   nothing is planned (`NO_SOURCE`): the first pass is the one that takes it.
5. **The speaker-reachable service URL is explicit.** `watchdog.repair.speaker_service_url` is
   required when repair is enabled; the settings refuse (exit 78) a non-http URL, a literal
   loopback, link-local or unspecified address, `localhost` and any name under `.localhost`, a
   Bose host, and a name that resolves (once, at load, bounded) to any loopback, link-local or
   unspecified address or does not resolve at all. Loopback is decided with
   `ipaddress.ip_address(a).is_loopback`, which covers the whole of 127.0.0.0/8 and `::1`, never
   a comparison with `127.0.0.1`: a Debian host maps its own name to 127.0.1.1, which must fail
   closed. The load-time resolution is a sanity check on the watchdog's own host, not proof that
   the speakers resolve the name the same way; the registry check (decision 4 (b2),
   `HOST_MISMATCH`) and, for an absolute location, the host comparison (`FOREIGN_LOCATION`) are
   what cover the speakers' side.
6. **Minimal writes.** Only a slot the account's stored copy lacks is adopted; a slot it holds is
   never written (a different station there is `disagrees`, a person's decision, and a button in
   both kinds is refused by decision 1). The adopts of one plan are sent one at a time.
7. **Verify across the account, then latch.** After writing and a settle, every speaker of the
   account (the target and every speaker whose last reading or last-known-good names that account)
   is re-read on the `verify_after_s` schedule (default 10 s, then 70 s: sharing about 10 s, the
   player's cache about 60 s; provisional until C3). HELD: every speaker of the account's re-read
   stored rows have an OK row for each adopted slot with the adopted stream, AND no speaker of the
   account lost or changed a slot it held before the write, judged by decoded stream and name
   (never by raw location, so the same station respelt in another location form by sharing is
   not a change). A re-read
   with `stored_rows is None` on any speaker of the account, or a speaker that did not answer,
   gives NOT_VERIFIED: the speakers not verified are kept in the record
   (`RepairRecord.pending_verify`, with their `before` presets) and judged on the next pass that
   reads them; until then the account's window does not expire, and a later SPREAD or DID-NOT-HOLD
   latches. DID-NOT-HOLD, SPREAD or INTERRUPTED latches automatic repair off for the whole site
   until `repair-reset`. The latch is shown in every digest and the start message.
8. **A dry run exists, and it cannot write.** `watchdog.repair.dry_run = true` plans every repair,
   refuses nothing it would not refuse live, runs the precondition re-read, and puts "would
   write ..." into the pass's digest (not a separate mail) without sending a request. Two layers:
   `run_repair` sends nothing in dry run, and composition wires the `RecordingRepairWriter` rather
   than the HTTP writer. A dry-run plan is recorded per account (result `DRY_RUN`) and suppresses
   the same "would write" line for `window_s`, so a standing fault does not repeat it every pass;
   a `DRY_RUN` record never delays a live repair (`repair_due` ignores it). In dry run
   `run_repair` calls neither the writer nor `RepairJournal.begin`: nothing is sent, so nothing
   can be interrupted, and a dry-run pass that is killed leaves no `IN_PROGRESS` record and never
   latches; the `DRY_RUN` record is written by the end-of-pass state write like any other. The
   `RecordingRepairWriter` returns `()` from `adopt`: no judgement reads a writer's return value
   (`judge_repair` takes only the before and after re-reads), so the recorder needs no rows it
   cannot know when composition builds it. Dry run is the C3 prerequisite and the first thing an
   owner switches on.
9. **Write adapters.** No speaker is written (the speaker's `/storePreset` went with `short`
   repair at Task 1); the player's `/preset/{slot}` is not used either, because its location form
   and its sharing are upstream's choice and change with upstream.
   `account-short` uses the service's adopt through `AfterTouchWriter`, a write-only adapter with
   its own HTTP client that composition builds only when repair is live; the read client
   `AfterTouchClient`, which every pass builds and hands out through `SiteAccess`, gets no write
   method (G29). A write is never retried inside a pass; the next pass, the window and the latch
   are the retry policy.
10. **State schema v2 reads v1.** The released v1.0.x writes schema v1; M3 adds `repairs` (per
    window key: `at`, `result`, `pending_verify`), `repair_latch` and `account_views` (decision
    3) as optional fields, bumps
    `schema_version` to 2, reads 1 and 2, writes 2. A downgrade to 1.0.x moves the v2 file aside
    as corrupt (M2 decision 7) and last-known-good starts over; the CHANGELOG says so. The latch
    is fail-closed across that: a state that had to be replaced (corrupt, or a v1 file next to a
    moved-aside v2 file) starts latched while `repair.enabled` is true, until `repair-reset`. If M2
    Task 12 as built refuses unknown fields differently, Task 5 follows what was built.
11. **Repair is its own pass phase** with `repair_budget_s` (default 150 s: writes, settle, two
    verify rounds); the settings refuse `repair.enabled` when the pass deadline cannot cover the
    read phase, the repair phase and delivery (C2 row 9). The phase's waits use a clock-checked wait that a
    stop request does not cut short (SIGTERM is honoured after the phase), so a stop never makes a
    verify read early. `install-service` writes `TimeoutStopSec=` and the compose example sets
    `stop_grace_period:` above the pass deadline, so neither systemd (90 s default) nor docker
    (10 s default) kills a repair phase in progress.

    **The deadline never runs during a lock wait, and every lock wait is bounded.** A `serve` pass
    takes the lock twice (M2 decision 5): once for the pass, and again briefly after delivering
    its messages to record the delivery. The pass deadline is a budget of the pass's working time:
    armed when the pass first holds the lock, running through the read, repair and delivery
    phases, cancelled before the delivery re-lock wait and re-armed with the remaining budget
    once the re-lock is held, and cancelled in a `finally` however the pass ends. So a `repair`
    command holding the lock, before either acquisition, cannot push `serve` into exit 70, while
    a hung DNS lookup in delivery still ends the process. Both waits use one bound: the pass
    deadline plus 30 s, derived rather than configured, since the longest a single bounded holder keeps the lock is a `repair` command
    under the pass deadline (decision 14(e)), and the gap between the pass's two holds is exactly
    where such a command is most likely to take it. Past the bound on the first wait, the pass
    raises `StateLockBusyError` without reading or writing anything, and M2 decision 8 treats it
    like any pass that raises (logged; three in a row send the self-report; no heartbeat for a
    pass that did not complete). Past the bound on the delivery re-lock, the pass logs that its
    delivery was not recorded, sends no heartbeat, and ends without raising; the delivery is not
    marked in the state file, so the next pass that holds the lock treats those messages as
    undelivered (M2 decision 9) and sends them again: a duplicate, never a loss, and never an
    exit 70 (the self-report's delivery is recorded the same way). The
    bound covers one holder: holders queue (a `repair` command, then an `accept` or a
    `repair-reset` waiting behind it) and `flock` is not fair, so a queue can outlast the bound;
    that costs a skipped pass or a re-sent message by design, never a hang. These mechanics live
    in M2 Task 15a's deadline and lock seams (Interfaces); M3 relies on them and Task 9 pins them
    (G25, G25b, G28, G28b).
12. **Every repair message** (`compose_repair_message`) states: the account (shortened, M2
    decision 13), that preset sharing is account-wide, what was written (slot, station name,
    stream) or adopted, per speaker of the account its before and after, the outcome, the window's
    end, and whether repair is now latched. Every interpolated field goes through
    `strip_control_characters` and the 300-character clip (M2 Task 10). A standing refusal
    (`FOREIGN_LOCATION`, `ACCOUNT_DIVERGES`, `HOST_MISMATCH`, `NO_SOURCE`) is written once into the
    key's `repair_note`, so the ordinary alert for that key says why repair did not act; the
    per-pass refusals otherwise go to the log line only.
13. **RED-first per guard, then a mutation audit** (Task 11): each guard's removal must fail its
    named test, run with the compuse toolbox `mutation_arm` jig from the project's `.venv`.
14. **The `repair` command is bound like `serve`.** `repair --speaker <id|ip>` runs the same
    `choose_repair` restricted to that speaker's account and the same composition wiring: (a) it
    refuses (exit 78) unless `repair.enabled` is true and `dry_run` false, while `--dry-run` runs
    whatever the config says and always wires the `RecordingRepairWriter`; (b) it refuses when the
    state file does not exist, and prints the path it uses (M2 decision 6: only `serve` creates it);
    (c) it does its first read and waits `quiet_s` WITHOUT the lock, then takes the state lock
    (waiting, and saying so, like `accept`), reloads the state, applies `interrupt_stale`, reads
    the window and the latch and refuses inside them; (d) it re-reads the precondition, writes the write-ahead record, sends, verifies and
    latches exactly as the pass does; (e) it runs under the same wall-clock deadline mechanism as
    a pass (M2 Task 15a: a timer that dumps tracebacks, then `os._exit(70)`), armed when it takes
    the lock, with the pass deadline as its length, so a hung DNS lookup or service call cannot
    hold the lock longer; the OS releases the flock when the process ends, and a write-ahead
    record left behind latches as `INTERRUPTED` on the next load under the lock. Its quiet wait
    happens before the lock and is not under that deadline; the command takes the lock once and
    cancels its timer in a `finally` however it ends (G25b).
15. **`repair-reset` is bound to the state lock too.** It refuses (exit 78) when the state file
    does not exist; it takes the state lock (waiting, and saying so, like `accept`) and runs under
    the same deadline as decision 14(e); like every lock holder it first applies
    `interrupt_stale`, so an interrupted record it finds is named in its output and keeps its
    window; it clears ONLY `repair_latch` (recording who and when in
    the log line and the next digest) and never removes or shortens a `repairs` record, so an
    `INTERRUPTED` record's window and a record with `pending_verify` stand after a reset (a
    record's window still ends at `at + window_s`, and a `pending_verify` is still judged on the
    next pass that reads its speakers). Without the lock, a reset that loaded the state before a
    pass saved its write-ahead record would write its stale copy over that record, and the next
    load would plan the same write again.

## Owner gates and owner questions

The executor stops and asks at each of these; one decision per message, with options, upsides,
downsides and a recommendation; a previous yes never carries over.

| Gate    | Step                                                                                                                                     | Where   |
|---------|------------------------------------------------------------------------------------------------------------------------------------------|---------|
| OQ-M3-1 | only if C2 row 4 shows a speaker under two accounts: the window scope (per account stays the decision otherwise)                         | Task 1  |
| OQ-M3-2 | any other repairer the owner runs, observe-only for C3 and after - C2 row 12                                                             | Task 1  |
| OG-M3-1 | switch the home site's watchdog to the M3 build with repair dry run                                                                      | C3.1    |
| OG-M3-2 | the fault: the owner makes it himself; OQ-M3-3 is the method                                                                             | C3.2    |
| OG-M3-3 | the live repair                                                                                                                          | C3.3    |
| OG-M3-4 | cut at Task 1 (C2 row 2: no `short` repair, so no `short` step at C3)                                                                    | -       |
| OG-M3-5 | release 1.1.0: M4 Task 9 (scan of the exact sha, liveness pair first, owner sign-off = OG-1) THEN M4's OG-3, OG-6, OG-7, each asked anew | Task 12 |

Owner questions (asked at the step named, as OWNER GATES; the recommendation is the executor's
proposal, not a decision):

- **OQ-M3-2 (Task 1): any other repairer during C3 and after.** Options: (a) observe-only for C3
  and after; upside: one repairer per account, so no two writes race; downside: until the
  watchdog's repair is enabled live, a real `account-short` at the home site is only alerted, not
  repaired. (b) observe-only for C3 only, repairing again afterwards; upside: the other repairer
  stays on; downside: two repairers on one account from then on, which is how a wrong write
  spreads, and the watchdog's repair must then stay dry run there. (c) leave it repairing; upside:
  nothing changes; downside: C3 cannot run at the home site. Recommendation: (a), because every
  write is account-wide and the watchdog's window, latch and write-ahead cannot see another
  repairer's writes.
- **OQ-M3-3 (C3.2): how the fault is made.** Options: (a) remove ONE slot's row from the account's
  stored preset copy on the service host; upside: one slot is exposed, exactly one adopt is
  exercised, and a sync fired by accident can empty only that slot; downside: needs the copy's
  format by hand. (b) move the account's whole stored copy aside; upside: it is the fullest form
  of the fault; downside: while it is aside, any preset edit in the player or on a
  speaker can fire an account sync that empties every speaker of the account. Recommendation: (a),
  because it exercises the same code path with one slot at risk instead of all of them. Either
  way the fault is confirmed read-only (a stored-presets GET shows the thin row) before C3.3,
  because the service may hold the copy in memory and not notice a changed file.
- **OQ-M3-1 (Task 1, conditional).** Asked only when C2 row 4 shows a speaker under two accounts
  in the week (a case correction 9 did not consider). Options: (a) keep per account; upside:
  a second account never waits on the first's window; downside: a speaker that moves between
  accounts could be written under each within six hours. (b) per site; upside: at most one repair
  per six hours anywhere; downside: a second account's fault waits up to six hours. Recommendation
  then: (b) until the account move is understood, because it is the more conservative bound.

## Guards and the test that must fail without each

Every test that drives `precondition` asserts the exact refusal reason, and decision 3 fixes the
order of its checks, so a mutation of one check turns into a different reason (red) instead of
hiding behind the next check. Where a guard is layered with another and an end-to-end test cannot
tell which layer held, its row names the other layer and uses a whole-stack mutation, next to a
lower-level test for each layer alone. Unless quiet or confirmation is what a test is about, its
account view is older than `quiet_s` and unchanged, every repairable slot's `slot_since` is older
than the confirm hold, and its key is confirmed and outside any window, so those checks stand
aside and cannot be what keeps it green under its mutation. Every test that arms a deadline or
raises `SimulatedKill` runs with M2 Task 15a's timer factory and exit function injected
(Interfaces), so no real `threading.Timer` is ever started under pytest and none can call
`os._exit(70)` in the middle of the suite.

| Guard                                                             | Test (in `tests/`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | Mutation that must turn it red                                                                                                                                                                                                                                                         |
|-------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| G1 re-read the precondition in the same pass                      | `test_repair.py::test_refuses_when_the_speaker_changed_between_the_reading_and_the_re_read` (ADOPT, the one action since Task 1: the target holds another station at the re-read while its peers still hold the planned one; driven on a regular pass that read the whole account, so the pass readings a mutation substitutes still cover every speaker and check (2) cannot hide it; asserts zero requests AND reason `PLAN_STALE`)                                                                                                                                                                                                                      | skip the re-read in `run_repair` (the pass readings are judged instead); and separately: drop check (4) in `precondition` (the exact reason then turns into `ACCOUNT_DIVERGES` or `NOT_QUIET`, so the reason assertion goes red)                                                       |
| G2 never write while the radio source is not READY                | `test_repair.py::test_never_writes_while_the_radio_source_is_not_ready` (READY at the pass read, not READY at the re-read with presets and stored rows unchanged, so checks (4)-(6) pass; asserts reason `RADIO_NOT_READY`)                                                                                                                                                                                                                                                                                                                                                                                                                                | drop the `radio_ready` check in `precondition`                                                                                                                                                                                                                                         |
| G3 adopt the relative form and the configured host                | `test_repair_plan.py::test_adopts_the_relative_form_and_the_configured_host_only` (the registry advertises the Orion base URL at the configured host, so (b2) passes; a relative `/station?data=...` location plans an adopt, and an absolute one at the configured host:port plans one too; these are the controls of G3c)                                                                                                                                                                                                                                                                                                                                | accept only the absolute form at the configured host (the relative arm goes red: the strict rule Task 1 replaced)                                                                                                                                                                      |
| G3b never a host the speaker cannot follow (settings)             | `test_repair_settings.py::test_refuses_a_speaker_service_url_the_speakers_cannot_follow` (parametrized: literal `127.0.0.1`, literal `127.0.1.1`, `::1`, `localhost`, `x.localhost`, link-local, unspecified, Bose host, non-http, a name an injected resolver maps to 127.0.1.1, a name that does not resolve)                                                                                                                                                                                                                                                                                                                                            | remove the host check in the validator; and separately: compare with `127.0.0.1` instead of `is_loopback` (the 127.0.1.1 arms go red)                                                                                                                                                  |
| G3d repair never runs without a confirm hold                      | `test_repair_settings.py::test_refuses_repair_while_the_confirm_hold_is_zero` (`repair.enabled = true` with `alerts.confirm_hold_s = 0` is refused with exit 78 naming both settings; the same config with the default hold loads, as the control)                                                                                                                                                                                                                                                                                                                                                                                                         | drop the hold check in the validator                                                                                                                                                                                                                                                   |
| G3c never adopt a location the account must not share             | `test_repair_plan.py::test_never_adopts_a_foreign_location` (parametrized: absolute Orion at a Bose host, at loopback, at another host, and the legacy form; the registry points at the configured host, so (b2) cannot be what refuses; asserts reason `FOREIGN_LOCATION`)                                                                                                                                                                                                                                                                                                                                                                                | drop the location check for ADOPT in `plan_repair`                                                                                                                                                                                                                                     |
| G3e never adopt unless the registry points at the configured host | `test_repair_plan.py::test_never_adopts_unless_the_registry_points_at_the_configured_host` (a relative location, so (b) passes; parametrized: the registry's Orion base URL at another host, at a Bose host, a registry with no Orion service, and an unreadable registry (`None`); asserts reason `HOST_MISMATCH`; G3's relative arm is the control)                                                                                                                                                                                                                                                                                                      | drop the registry check in `plan_repair`; and separately: let an unreadable registry pass (the `None` arm goes red)                                                                                                                                                                    |
| G4b an adopt the service does not keep did not hold               | `test_repair.py::test_an_adopt_the_service_does_not_keep_did_not_hold` (`FakeSite` service ignores the adopt)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | judge an adopt by the speakers' presets only                                                                                                                                                                                                                                           |
| G4c an unreadable stored copy at verify is not HELD               | `test_repair.py::test_an_unreadable_stored_copy_at_verify_is_not_verified`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 | treat `stored_rows is None` as complete                                                                                                                                                                                                                                                |
| G5 name account-wide sharing in every repair message              | `test_repair_message.py::test_every_outcome_names_account_wide_sharing`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | drop the sharing line for one outcome                                                                                                                                                                                                                                                  |
| G6 one repair per account per window                              | `test_repair_window.py::test_second_fault_in_the_window_raises_the_ordinary_alert`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | `repair_due` ignores `window_s`                                                                                                                                                                                                                                                        |
| G7 at most one repair per pass                                    | `test_repair_pass.py::test_one_repair_per_pass_with_two_faulty_accounts` (both outside their windows, both confirmed and quiet; writes reach one account only)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | repeat the repair phase in `run_pass` until `choose_repair` plans nothing                                                                                                                                                                                                              |
| G7b the account not chosen is reported                            | `test_repair_window.py::test_the_second_faulty_account_is_refused_one_per_pass`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | drop the `ONE_PER_PASS` refusal in `choose_repair`                                                                                                                                                                                                                                     |
| G8 no other speaker of the account left worse                     | `test_repair.py::test_a_write_that_changes_another_speaker_latches`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | judge the target only                                                                                                                                                                                                                                                                  |
| G9 never adopt a slot the stored copy filled meanwhile            | `test_repair.py::test_never_adopts_a_slot_the_stored_copy_filled_before_the_re_read` (calls `precondition` directly: the planned slot is empty in the target's stored rows at the pass read and holds another station at the re-read, the speakers' presets unchanged; asserts reason `PLAN_STALE`; quiet, check (6), would refuse it too, so the exact reason is what turns red)                                                                                                                                                                                                                                                                          | check (4) compares the target's presets only, not its stored row for each planned slot                                                                                                                                                                                                 |
| G10 adopt only what last-known-good agrees with                   | `test_repair_plan.py::test_never_adopts_when_the_speaker_differs_from_last_known_good` (the target holds a station in the slot that its last-known-good names differently, every peer holding the same as the target and the registry pointing at the configured host; asserts reason `SOURCES_DISAGREE`)                                                                                                                                                                                                                                                                                                                                                  | skip the last-known-good comparison for ADOPT in `plan_repair`                                                                                                                                                                                                                         |
| G11 never a speaker reporting no account                          | `test_repair_plan.py::test_never_repairs_a_speaker_reporting_no_account` (calls `plan_repair` directly with a hand-built finding)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | drop the account check                                                                                                                                                                                                                                                                 |
| G12 only `account-short`, and a button in both kinds never        | `test_findings.py::test_repairable_kinds_are_account_short_only`, `test_repair_plan.py::test_disagrees_is_never_repaired` (both cases)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | add DISAGREES to `repairable`; and separately: add SHORT to `repairable`                                                                                                                                                                                                               |
| G13a disabled wires a writer that cannot write                    | `test_repair_composition.py::test_disabled_repair_wires_the_refusing_writer` (the composed writer, called against `FakeSite`, sends zero requests)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | wire the HTTP writer when disabled                                                                                                                                                                                                                                                     |
| G13b disabled refuses before any writer is touched                | `test_repair_pass.py::test_disabled_repair_sends_no_write_request` (whole serve loop, spy writer: zero calls; the config sets `enabled = false` AND `dry_run = false` explicitly, so the dry-run layer cannot hide the mutation)                                                                                                                                                                                                                                                                                                                                                                                                                           | drop the `enabled` check in `choose_repair`                                                                                                                                                                                                                                            |
| G14a dry run wires a writer that cannot write                     | `test_repair_composition.py::test_dry_run_wires_the_recording_writer`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | wire the HTTP writer when `dry_run`                                                                                                                                                                                                                                                    |
| G14b dry run sends nothing and puts the plan in the digest        | `test_repair_pass.py::test_dry_run_puts_the_plan_in_the_digest_and_calls_no_writer` (spy writer and spy journal: zero calls to either, the state file never holds an `IN_PROGRESS` record, and the digest holds the line)                                                                                                                                                                                                                                                                                                                                                                                                                                  | ignore `dry_run` in `run_repair`                                                                                                                                                                                                                                                       |
| G15 a latch refuses until `repair-reset`                          | `test_repair_window.py::test_latched_repair_refuses_until_reset`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | `repair_due` ignores the latch                                                                                                                                                                                                                                                         |
| G16 a speaker that did not answer is never touched                | `test_repair.py::test_never_touches_a_speaker_that_did_not_answer` (ADOPT; target answered at the pass read, not at the re-read; asserts zero requests AND reason `NOT_ANSWERING`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | drop check (1) in `precondition` (the reason then turns into `RADIO_NOT_READY` or `NOT_QUIET`)                                                                                                                                                                                         |
| G16b the same, end to end, for adopt                              | `test_repair_pass.py::test_an_adopt_never_goes_to_a_speaker_that_did_not_answer` (whole pass; the target answered at the pass read and not at the re-read; asserts zero requests only)                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | whole stack in one edit: `run_repair` substitutes the pass reading for any re-read that did not answer (an unanswered re-read treated as unchanged passes checks (1) to (6) at once, whereas dropping check (1) alone leaves (3) refusing, since an unanswered speaker is never READY) |
| G17 the window is written before the first request                | `test_repair_pass.py::test_an_interrupted_repair_latches_and_the_next_pass_sends_nothing` (`FakeSite` service ignores the adopt, so the fault still stands afterwards; a `RepairWait` double raises a test-only `SimulatedKill(BaseException)` during the settle, which no layer catches, so no end-of-pass write happens; then (i) a fresh `StateStore` loads the file and it holds the `IN_PROGRESS` record, and (ii) a fresh composition runs the next pass on the fake clock, inside the window and past the hold and the quiet period: zero requests, latch `INTERRUPTED`)                                                                            | skip the write-ahead before the first request (assertion (i) goes red directly; (ii) goes red because the next pass finds no window and adopts again)                                                                                                                                  |
| G18a no plan before the confirm hold                              | `test_repair_window.py::test_no_plan_before_the_confirm_hold` (calls `choose_repair` directly with a state that already holds an old-enough account view, slot times older than the hold and no window, so only the confirm check stands; refusal `NOT_CONFIRMED`)                                                                                                                                                                                                                                                                                                                                                                                         | `choose_repair` plans on the first faulty reading                                                                                                                                                                                                                                      |
| G18b no write before the quiet period                             | `test_repair.py::test_refuses_when_the_account_was_not_quiet_long_enough` (calls `precondition` directly with a hand-built `quiet_view`, `now` and `quiet_s`; parametrized: (i) unchanged but `now - at < quiet_s`, (ii) old enough but a peer changed a slot OTHER than the planned one, so checks (1)-(5) pass; asserts reason `NOT_QUIET`)                                                                                                                                                                                                                                                                                                              | drop check (6) in `precondition`                                                                                                                                                                                                                                                       |
| G18c a deliberate delete is never reverted (end to end)           | `test_repair_pass.py::test_a_deliberate_delete_in_the_player_is_never_reverted` (the account copy loses a slot; the speakers follow 10 s later on the fake clock; zero requests; the view exists from the first pass, because `observe_accounts` runs before `choose_repair`, so the no-view refusal is not what holds)                                                                                                                                                                                                                                                                                                                                    | the mutations of G18a, G18f and G18b at once (three layers: any one or two of them alone leave this test green)                                                                                                                                                                        |
| G18d a slot deleted beside a confirmed fault is never written     | `test_repair_pass.py::test_a_slot_deleted_beside_a_standing_confirmed_fault_is_never_written` (`kinds = ["account-short"]`; a standing, confirmed `account-short` on slot A: the key alerted and found again, a view and a slot time older than `quiet_s` and the hold, no window; the player deletes slot B from the account copy and the speakers follow 10 s later on the fake clock; the pass that first sees the delete sends zero requests and refuses `SLOT_NOT_CONFIRMED` naming B; over the following passes until past the hold and `quiet_s`, no request names slot B, and the one adopt, when it comes, names slot A only)                     | the mutations of G18e (keep the old `at`) and G18f (drop the slot check) at once (two layers: the first alone leaves this test green); and separately: the mutation of G18f alone (the exact reason turns into `NOT_QUIET`)                                                            |
| G18e the quiet period restarts on a change, and only on one       | `test_repair_window.py::test_observe_accounts_restarts_the_view_only_on_a_change` (`observe_accounts` directly: no view, taken with `at = now`; unchanged, `at` kept; a speaker changed, replaced with `at = now`; read whole with no repairable fault, dropped; not read whole, untouched; `slot_since` kept for a still-faulty slot across a replacement, `now` for a new slot, dropped for a cleared one)                                                                                                                                                                                                                                               | keep the old `at` when a view is replaced; and separately: a new slot takes the view's `at` instead of `now`                                                                                                                                                                           |
| G18f a slot younger than the hold refuses the whole plan          | `test_repair_window.py::test_a_slot_younger_than_the_hold_refuses_the_whole_plan` (`choose_repair` directly: the key confirmed, the view older than `quiet_s`, slot A older than the hold, slot B younger; refusal `SLOT_NOT_CONFIRMED` naming B, and no plan)                                                                                                                                                                                                                                                                                                                                                                                             | drop the slot check in `choose_repair`; and separately: leave the young slot out of the plan instead of refusing (a plan for A alone comes back)                                                                                                                                       |
| G19 adopt only where the whole account agrees                     | `test_repair_plan.py::test_never_adopts_while_a_peer_holds_another_station` and `::test_never_adopts_while_a_peer_did_not_answer` (calls `plan_repair` with `account_devices` naming the silent peer; asserts reason `ACCOUNT_NOT_READ`)                                                                                                                                                                                                                                                                                                                                                                                                                   | check the target speaker only                                                                                                                                                                                                                                                          |
| G19c a peer known only by its last-known-good is a member         | `test_repair_window.py::test_never_adopts_while_a_peer_known_only_by_its_baseline_did_not_answer` (drives `choose_repair`, which computes `account_devices`, with a state whose account view was taken while the peer still answered; the silent peer has no `info` in its reading, only a `Baseline.account`; asserts reason `ACCOUNT_NOT_READ`)                                                                                                                                                                                                                                                                                                          | `account_devices` reads the readings only, not the baselines                                                                                                                                                                                                                           |
| G19b the fresh re-read applies the same agreement                 | `test_repair.py::test_refuses_when_a_peer_diverges_at_the_re_read` (calls `precondition` directly with a plan whose `planned_from` read the target only; the peer's slot is EMPTY throughout, in its last-known-good, the view and the re-read: not a fault of its own, unchanged so quiet passes, and diverging; asserts reason `ACCOUNT_DIVERGES`)                                                                                                                                                                                                                                                                                                       | `precondition` checks the target speaker only                                                                                                                                                                                                                                          |
| G20 an unverified peer is judged later and can latch              | `test_repair_pass.py::test_an_unverified_peer_is_judged_on_the_next_pass_and_latches_on_spread`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | drop `pending_verify` when recording a NOT_VERIFIED outcome                                                                                                                                                                                                                            |
| G21 the `repair` command is bound like `serve`                    | `test_cli_repair.py::test_repair_command_refuses_when_repair_is_disabled` (asserts exit 78 exactly: `choose_repair`'s own `DISABLED` would give exit 1), `::test_repair_command_waits_for_the_state_lock` (a helper holds the lock; the command has not written or exited while it is held; bounded by a join timeout the command does not control), `::test_repair_command_honours_a_window_written_while_it_waited` (the helper writes a record for the account, then releases; the command refuses `IN_WINDOW`), `::test_repair_command_records_its_window_before_writing` (a `RepairWait` double raises `SimulatedKill`; the file holds `IN_PROGRESS`) | per test: drop the enabled check in the command; skip the lock; load the window and the latch before taking the lock; skip the write-ahead                                                                                                                                             |
| G22 a replaced state starts latched                               | `test_state_store.py::test_a_replaced_state_starts_latched_when_repair_is_enabled` (corrupt file, and a v1 file beside a moved-aside v2 file)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | a replaced state starts unlatched                                                                                                                                                                                                                                                      |
| G23 a dry-run record never delays a live repair                   | `test_repair_window.py::test_a_dry_run_record_does_not_delay_a_live_repair` and `::test_dry_run_repeats_a_plan_once_per_window`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | `repair_due` counts `DRY_RUN` records                                                                                                                                                                                                                                                  |
| G24 a stop request never cuts a repair phase's wait               | `test_repair_pass.py::test_a_stop_during_the_settle_still_verifies_on_schedule` (the stop event is set during the settle; `FakeSite` records the fake-clock time of every verify read; asserts those times equal the `settle_s` and `verify_after_s` schedule)                                                                                                                                                                                                                                                                                                                                                                                             | use the stop-aware sleeper in the repair phase                                                                                                                                                                                                                                         |
| G25 the pass deadline never runs during a lock wait               | `test_repair_pass.py::test_a_repair_command_holding_the_lock_does_not_trip_the_pass_deadline` (through M2 Task 15a's injected lock and deadline-timer factory, both logging to one event list, over a whole pass including its delivery re-lock: no timer runs during either lock wait, a timer is started only after each acquisition, the second with the remaining budget, and a lock wait longer than the deadline does not fire it)                                                                                                                                                                                                                   | start the pass deadline before taking the lock; and separately: keep the deadline running through the delivery re-lock wait                                                                                                                                                            |
| G25b no deadline outlives its pass or command                     | `test_repair_pass.py::test_no_deadline_outlives_the_pass` and `test_cli_repair.py::test_no_deadline_outlives_the_repair_command` (each ended by `SimulatedKill` from the `RepairWait` double, by an ordinary exception, and normally; through the injected timer factory, every timer started is cancelled once the call returns or raises, the exit function is never called, and after `SimulatedKill` the state file holds exactly what the write-ahead made: the `finally` cancels the timer and writes nothing, so it cannot hide G17)                                                                                                                | drop the `finally` that cancels the timer                                                                                                                                                                                                                                              |
| G26 `repair-reset` waits for the state lock                       | `test_cli_repair.py::test_repair_reset_waits_for_the_state_lock` (a helper holds the lock and, while holding it, saves an `IN_PROGRESS` record; the reset has not written or exited while the lock is held, bounded by a join timeout; afterwards the file holds the record and no latch)                                                                                                                                                                                                                                                                                                                                                                  | skip the lock in `repair-reset`                                                                                                                                                                                                                                                        |
| G26b `repair-reset` clears the latch only                         | `test_cli_repair.py::test_repair_reset_keeps_every_repair_record` (an `INTERRUPTED` record and a record with `pending_verify` both survive the reset; `repair_due` still refuses `IN_WINDOW`)                                                                                                                                                                                                                                                                                                                                                                                                                                                              | `reset_latch` also clears `repairs`                                                                                                                                                                                                                                                    |
| G27 a hung `repair` command cannot keep the lock                  | `test_cli_repair.py::test_a_hung_repair_command_ends_at_the_pass_deadline` (through the seam M2 Task 15a's deadline test uses: the injected timer and exit function; a writer double blocks on an event the test releases only after its own join timeout, so a missing deadline fails the test instead of hanging it; the exit function is called with 70)                                                                                                                                                                                                                                                                                                | do not arm the deadline in the `repair` command                                                                                                                                                                                                                                        |
| G28 `serve` never waits for the lock without a bound              | `test_repair_pass.py::test_serve_skips_a_pass_when_the_lock_is_held_past_its_bound` (the bound is a parameter of the serve loop that composition computes from the settings; the test passes 0.2 s while a helper thread holds the real lock; the pass raises `StateLockBusyError` having read nothing; the test's own join timeout of a few seconds, not the bound under test, ends a hang)                                                                                                                                                                                                                                                               | wait for the lock with no bound                                                                                                                                                                                                                                                        |
| G28b the delivery re-lock never hangs a pass or ends it           | `test_repair_pass.py::test_a_lock_held_across_the_delivery_re_lock_skips_the_record_not_the_pass` (a notifier double, on its send, lets a helper thread take the real lock and waits until it holds it; the bound is 0.2 s; the pass returns without raising, the injected exit function is not called, the log line says the delivery was not recorded and the state file still holds the message as due; after the helper releases, the next pass sends the same message again; the test's own join timeout, not the bound, ends a hang)                                                                                                                 | wait for the delivery re-lock with no bound; and separately: raise `StateLockBusyError` out of the pass when the re-lock bound passes (the pass then fails instead of returning)                                                                                                       |
| G29 nothing on the read path can write                            | `test_repair_composition.py::test_nothing_reachable_from_site_access_can_write` (for a composed `SiteAccess` in each mode, inspects it and every adapter it holds, one level down, which is where a write method would sit; none has `adopt`, and none is an `AfterTouchWriter`)                                                                                                                                                                                                                                                                                                                                                                           | add an `adopt` method to `AfterTouchClient`                                                                                                                                                                                                                                            |
| G30 `choose_repair` confirms exactly the keys the fold confirms   | `test_repair_window.py::test_choose_repair_confirms_the_key_the_fold_confirms` (a table of pass sequences with and without a confirm hold, including an alerted key found again, each with the confirmed keys per pass written out by hand as the oracle; for each pass, the keys `choose_repair` treats as confirmed AND the fold's due alerts plus the alerted keys found again both equal the oracle: the shared predicate cannot be checked against itself)                                                                                                                                                                                            | `is_confirmed` drops `now >= confirm_at` (both sides go red against the oracle); and separately: `choose_repair` tests `confirm_at is not None` itself instead of calling `is_confirmed`                                                                                               |
| G31 only a lock holder turns `IN_PROGRESS` into a latch           | `test_cli_repair.py::test_a_lock_free_reader_shows_a_repair_in_progress_not_a_latch` (a helper holds the lock and has saved an `IN_PROGRESS` record; `self-check --json` reports that account's repair as in progress and no latch, and the state file's bytes are unchanged; after the helper releases leaving the record, the next pass, a lock holder, latches `INTERRUPTED`: the control that the conversion still happens)                                                                                                                                                                                                                            | convert `IN_PROGRESS` in `StateStore.load` for every reader                                                                                                                                                                                                                            |

## Task outline

| #  | Task                                        | Delivers                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
|----|---------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| 1  | C2 gate (no code)                           | every row of "What C2 must confirm" answered (figures in `docs/plans/m3-site-results.local.md`, decisions in this plan); this plan amended; upstream write endpoints re-read at the deployed tag; OQ-M3-2 answered; after any amendment, every guard's named mutation re-checked against its test (Step 6)                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| 2  | Repair settings                             | `[watchdog.repair]`: `enabled`, `dry_run`, `kinds` (only `account-short` accepted), `window_s`, `speaker_service_url`, `quiet_s`, `settle_s`, `verify_after_s`, `repair_budget_s`; validators (G3b with `is_loopback` over 127.0.0.0/8, C2 row 9 with delivery in the deadline, `quiet_s` above the last verify, G3d no repair with a zero confirm hold); shipped `60-watchdog.toml` block                                                                                                                                                                                                                                                                                                                                                                                     |
| 3  | Repair types and plan (pure)                | DEFINES in `domain/repair_types.py` (imports nothing from `watch.py`, so `watch.py` and `repair.py` never import each other in a cycle) `RepairAction`, `RepairWrite`, `RefusalReason`, `Refusal`, `RepairResult`, `AccountView`; in `domain/repair.py` `RepairPlan`, `RepairOutcome` (types only) and `plan_repair` (with the registry check of decision 4 (b2)); `FindingKind.repairable` narrowed to `account-short` RED-first; G3, G3c, G3e, G10, G11, G12, G19 RED-first                                                                                                                                                                                                                                                                                                  |
| 4  | Window, latch, view and choice (pure)       | DEFINES `RepairRecord`, `RepairLatch`, `WatchState.repairs`, `WatchState.repair_latch`, `WatchState.account_views`, `KeyState.repair_note`, `window_key`, `repair_due`, `begin_repair`, `record_repair`, `latch_repair`, `reset_latch`, `observe_accounts` (view and `slot_since`), `interrupt_stale`, `account_devices`, `is_confirmed` (extracted from the fold without a behaviour change), `choose_repair` with the per-slot check; G6, G7b, G15, G18a, G18e, G18f, G19c, G23, G30 RED-first. First task in which everything `choose_repair` calls exists                                                                                                                                                                                                                  |
| 5  | State schema v2                             | `StateStore` reads v1 and v2, writes v2 (with `repairs`, `repair_latch`, `account_views`); v1 file from a 1.0.x install migrates; `load` returns an `IN_PROGRESS` record unchanged (only a lock holder converts it, through `interrupt_stale`); a replaced state starts latched (G22); an account view survives a reload with its `at` and `slot_since` unchanged (a test; a lost view only lengthens the wait, so it is not a guard); downgrade behaviour pinned                                                                                                                                                                                                                                                                                                              |
| 6  | Write adapters and a scriptable `FakeSite`  | `RepairWriter` port; `AfterTouchWriter.adopt` (write-only, its own HTTP client; `AfterTouchClient` stays read-only); `HttpRepairWriter`; `RefusingRepairWriter`; `RecordingRepairWriter`; `FakeSite` accepts adopts, records them with the fake-clock time of every read and write, shares per account, can ignore an adopt, changes a speaker after N reads or at a fake-clock time                                                                                                                                                                                                                                                                                                                                                                                           |
| 7  | Perform and judge a repair                  | DEFINES `precondition` (checks in decision 3's order, each with its own reason), `judge_repair`, `run_repair` with the `RepairJournal` port; precondition re-read, write-ahead, writes, settle, account-wide verify, HELD, `pending_verify`; no writer or journal call in dry run; G1, G2, G4b, G4c, G8, G9, G16, G18b, G19b RED-first                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| 8  | Repair message                              | `compose_repair_message(...) -> Message`; latch line in the digest and start message; `KeyState.repair_note` in later alerts, including standing refusals; dry-run lines in the digest; G5 RED-first                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| 9  | The repair phase of a pass                  | `run_pass` applies `interrupt_stale` right after its load under the lock, calls `observe_accounts`, then `choose_repair` then `run_repair` once, before the fold, inside the lock, saving the write-ahead through `StateStore`; re-classifies the re-read speakers; pending verifies judged; composition wiring per mode, `AfterTouchWriter` built only when live; `RepairWait` in the repair phase; the pass deadline paused over both lock waits and cancelled in a `finally`, the first wait bounded (`StateLockBusyError`) and the delivery re-lock bounded (delivery not recorded, sent again), through M2 Task 15a's seams; `TimeoutStopSec=` and `stop_grace_period:`; G7, G13a, G13b, G14a, G14b, G16b, G17, G18c, G18d, G20, G24, G25, G25b, G28, G28b, G29 RED-first |
| 10 | CLI: `repair`, `repair-reset`, `self-check` | `repair --speaker <id\|ip> [--dry-run] [--json]` bound as decision 14 (including its deadline), `repair-reset` bound as decision 15 (lock, deadline, clears the latch only, names who and when), `self-check` shows repair on/off/dry/latched, any pending verify, and an `IN_PROGRESS` record as in progress without converting it; G21, G25b (command), G26, G26b, G27, G31 RED-first                                                                                                                                                                                                                                                                                                                                                                                        |
| 11 | Guard audit, docs and the skill for 1.1.0   | mutation audit over the guard table; README/CONFIG repair section; CHANGELOG 1.1.0 (downgrade note, latch after a replaced state); skill section "switching repair on" rewritten (baseline first); central mirror re-synced locally only; no version bump here                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| C3 | Supervised repair at the home site          | one day of dry run with nothing planned on a healthy site; one owner-made `account-short` fault repaired and verified on every speaker of the account; `kinds` default = what C3 exercised; figures in the local results file                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| 12 | Release 1.1.0                               | `make bump-minor` (package and plugin together, so M4's version-equality test holds), committed by path; then OG-M3-5: M4 Task 9 on the exact sha, M4 Task 10's push, Task 13's release, Task 14's mirror (OWNER GATES)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |

Interfaces (new names only; M1/M2 names as built; the task that DEFINES each is named):

- `domain/repair_types.py` (Task 3; value types shared by `watch.py` and `repair.py`, importing
  neither)
  - `class RepairAction(str, Enum)`: `ADOPT = "adopt"` (the one action since Task 1; an enum
    still, because the log line, the message and the record name it).
  - `@dataclass(frozen=True, slots=True) class RepairWrite`: `action: RepairAction`,
    `device: DeviceRef`, `slot: int`, `location: str` (the speaker's own Orion location, relative or absolute),
    `name: str`, `stream: str`.
  - `class RefusalReason(str, Enum)`: `DISABLED`, `LATCHED`, `KIND_NOT_ENABLED`, `NO_ACCOUNT`,
    `RADIO_NOT_READY`, `WEDGED`, `NOT_ANSWERING`, `SOURCES_DISAGREE`,
    `NO_SOURCE`, `HOST_MISMATCH`, `FOREIGN_LOCATION`, `ACCOUNT_NOT_READ`, `ACCOUNT_DIVERGES`,
    `PLAN_STALE`, `NOT_CONFIRMED`, `SLOT_NOT_CONFIRMED`, `NOT_QUIET`, `IN_WINDOW`, `ONE_PER_PASS`, `STATE_MOVED`,
    `BOTH_KINDS`.
  - `@dataclass(frozen=True, slots=True) class Refusal`: `reason: RefusalReason`,
    `subject: str`, `detail: str`.
  - `class RepairResult(str, Enum)`: `HELD`, `DID_NOT_HOLD`, `SPREAD`, `NOT_VERIFIED`,
    `IN_PROGRESS`, `INTERRUPTED`, `REFUSED`, `DRY_RUN`.
  - `@dataclass(frozen=True, slots=True) class AccountView`: `at: int`,
    `presets: Mapping[str, tuple[Preset, ...]]`, `stored: Mapping[str, tuple[StoredRow, ...]]`,
    `slot_since: Mapping[str, Mapping[int, int]]` (every speaker of the account by device id; per
    speaker, each repairable slot and when it was first seen faulty; decision 3).
- `domain/repair.py`
  - Task 3: `@dataclass(frozen=True, slots=True) class RepairPlan`: `account: str`,
    `kind: FindingKind`, `target: DeviceRef`, `writes: tuple[RepairWrite, ...]`,
    `planned_from: SpeakerReading`, `account_devices: tuple[DeviceRef, ...]`,
    `quiet_view: AccountView`.
  - Task 3: `@dataclass(frozen=True, slots=True) class RepairOutcome`: `plan: RepairPlan | None`,
    `result: RepairResult`, `refusal: Refusal | None`, `sent: tuple[RepairWrite, ...]`,
    `before: Mapping[str, SpeakerReading]`, `after: Mapping[str, SpeakerReading]`,
    `unverified: tuple[str, ...]`, `at: int`, `detail: str`.
  - Task 3: `plan_repair(finding: Finding, reading: SpeakerReading, baseline: Baseline | None, *,
    account_devices: tuple[DeviceRef, ...], account_readings: Mapping[str, SpeakerReading],
    quiet_view: AccountView, registry: tuple[BmxService, ...] | None, settings: RepairSettings)
    -> RepairPlan | Refusal` (slots re-derived with `compare_stored`; `ACCOUNT_NOT_READ` for a
    member of `account_devices` missing from or not answering in `account_readings`; `registry`
    is the pass's `SiteReading.service.registry`, judged by decision 4 (b2), `HOST_MISMATCH`).
  - Task 4: `@dataclass(frozen=True, slots=True) class RepairChoice`: `plan: RepairPlan | None`,
    `refused: tuple[Refusal, ...]` (every repairable finding that was not planned, and why; they
    go into the pass's log line, and a standing one once into the key's `repair_note`, never a
    message of its own).
  - Task 4: `account_devices(account: str, site: SiteReading, state: WatchState)
    -> tuple[DeviceRef, ...]` (from the readings' `info.account` AND every `Baseline.account`).
  - Task 4: `observe_accounts(state: WatchState, findings: Sequence[Finding], site: SiteReading,
    *, now: int) -> WatchState` (takes, replaces or drops account views as decision 3 states,
    and keeps `slot_since` independently of `at`; `run_pass` calls it before `choose_repair`).
  - Task 4: `choose_repair(findings: Sequence[Finding], site: SiteReading, state: WatchState, *,
    settings: RepairSettings, policy: AlertPolicy, now: int, only_account: str | None = None)
    -> RepairChoice` (at most one plan; it calls `repair_due`,
    `is_confirmed`, `account_devices` and `plan_repair`, and copies the account's view into the
    plan, refusing `NOT_QUIET` when there is none and `SLOT_NOT_CONFIRMED` when any repairable
    slot of the target is younger than `policy.confirm_hold_s` by the view's `slot_since`; the
    quiet period itself is judged by `precondition`).
  - Task 4: `window_key(account: str) -> str`; `repair_due(state: WatchState, account: str, *,
    now: int, window_s: int) -> Refusal | None` (ignores `DRY_RUN` records; a record with
    `pending_verify` never expires); `begin_repair(state: WatchState, plan: RepairPlan, *,
    now: int) -> WatchState` (the `IN_PROGRESS` record); `record_repair(state: WatchState,
    outcome: RepairOutcome) -> WatchState`; `latch_repair(state: WatchState,
    outcome: RepairOutcome) -> WatchState`; `reset_latch(state: WatchState, *, by: str, now: int)
    -> WatchState` (clears `repair_latch` only; decision 15); `interrupt_stale(state:
    WatchState, *, now: int) -> WatchState` (every `IN_PROGRESS` record becomes `INTERRUPTED`
    with its `at` kept, and the latch is set; called only by a holder of the state lock right
    after its load: the pass, the `repair` command, `repair-reset`; decision 2, G31).
  - Task 7: `precondition(plan: RepairPlan, fresh: Mapping[str, SpeakerReading], *, now: int,
    quiet_s: int) -> Refusal | None` (checks (1)-(6) of decision 3 in that order: G16, G2, G1,
    G19b, G18b; every speaker of the account, not only the target; `fresh` is read by
    `run_repair` itself, whatever the pass read; `now` is `run_repair`'s clock after that read).
  - Task 7: `judge_repair(plan: RepairPlan, *, before: Mapping[str, SpeakerReading],
    after: Mapping[str, SpeakerReading]) -> tuple[RepairResult, tuple[str, ...]]` (the result and
    the unverified speakers).
- `domain/policy.py` (Task 4): `is_confirmed(prior: KeyState | None, finding: Finding, *,
  now: int, policy: AlertPolicy) -> bool`, extracted from `_arm` and called by the fold and by
  `choose_repair` (G30).
- `domain/watch.py` (Task 4): `RepairRecord(at: int, result: RepairResult,
  pending_verify: Mapping[str, tuple[Preset, ...]])`; `RepairLatch(since: int, result:
  RepairResult, detail: str)`; `WatchState.repairs: Mapping[str, RepairRecord]` (default empty),
  `WatchState.repair_latch: RepairLatch | None = None`, `WatchState.account_views:
  Mapping[str, AccountView]` (default empty, keyed by `window_key`); `KeyState.repair_note: str
  = ""`.
- `domain/digest.py` (Task 8): `compose_repair_message(outcome: RepairOutcome,
  context: DigestContext) -> Message`.
- `application/ports.py` (Task 6): `class RepairWriter(Protocol)`: `adopt(self,
  write: RepairWrite) -> tuple[StoredRow, ...]` (the
  return value is logged only; no judgement reads it). (Task 7): `class RepairJournal(Protocol)`:
  `begin(self, plan: RepairPlan, *, at: int) -> None` (the pass saves the write-ahead record
  through `StateStore`; a test double records the call order against the writer's).
- `application/repair.py` (Task 7): `run_repair(access: SiteAccess, writer: RepairWriter,
  journal: RepairJournal, wait: RepairWait, plan: RepairPlan, *, settings: RepairSettings,
  clock: Clock) -> RepairOutcome`; `RepairWait` waits until a clock time and ignores the stop
  event (G24, wired in Task 9).
- `application/pass.py` or wherever `run_pass` lives (Task 9): `StateLockBusyError` raised when
  the first lock wait passes its bound; a delivery re-lock past the same bound is logged as "not
  recorded" and does not raise (decision 11).
- M2 Task 15a, which M3 relies on and which is not built yet (its builder is asked to provide
  these): the pass deadline as a timer from an injectable factory with an injectable exit
  function (defaults `threading.Timer` with the traceback dump, and `os._exit(70)`); the state
  lock and the lock-wait bound as injectable parameters of the serve loop; the deadline paused
  over every lock wait (armed once the pass holds the lock, cancelled before the delivery re-lock
  wait and re-armed with the remaining budget once it is held, cancelled in a `finally` however
  the pass ends); and the delivery re-lock waiting no longer than the first acquisition's bound.
  G17, G21, G25, G25b, G27, G28 and G28b drive these seams. If 15a as built lacks any of them,
  Task 9 adds it before writing those guards, as decision 10 does for Task 12.
- `adapters/config/watchdog.py` (Task 2): `RepairSettings` (fields as Task 2), nested in
  `WatchdogSettings.repair`; the name check takes an injectable resolver.
- `adapters/aftertouch/writer.py` (Task 6): `AfterTouchWriter(http, *, base_url, auth,
  call_budget_s, clock)` with `adopt(ip: str, slot: int) -> tuple[StoredRow, ...]`; 409 raises
  `ServiceRefusedError(message)` (a refusal, not a service failure). `AfterTouchClient` gets no
  write method.
- `adapters/repair_writer.py` (Task 6): `HttpRepairWriter(service: AfterTouchWriter)`; `RefusingRepairWriter` (every method raises
  `RepairDisabledError`); `RecordingRepairWriter` (records each call, sends nothing, `adopt`
  returns `()`).
- `adapters/memory/site.py` (Task 6): `FakeSpeaker.then(after_reads: int, state: FakeSpeakerState)` (answers differently from its
  N-th read on), `FakeSite(..., share_presets: bool = True, account_of: Mapping[str, str] | None
  = None, keeps_adopts: bool = True, clock: FakeClock | None = None)`,
  `FakeSite.at(when: int, change: Callable[[FakeSite], None])` (applied once the fake clock passes
  `when`), `FakeSite.writes: list[RecordedWrite]`, `FakeSite.reads: list[RecordedRead]`,
  `RecordedWrite(ip: str, path: str, body: bytes, at: int)`, `RecordedRead(ip: str, path: str,
  at: int)`, `FakeSite.spread_to(ip: str, slot: int, preset_xml: bytes)` for a test that makes a
  peer worse.
- Tests (Task 7): `SimulatedKill(BaseException)` in the test helpers, raised by a `RepairWait`
  double to stand for a kill that no layer of the watchdog catches (G17, G21, G25b); every test
  that raises it injects M2 Task 15a's timer factory and exit function.
- CLI (Task 10): `adapters/cli/commands/repair.py` with `repair` and `repair-reset`; exit codes 0
  held or nothing to repair, 1 refused, did not hold or spread, 2 could not tell, 70 past the
  deadline, 78 configuration (including repair disabled for a live run and a missing state
  file).

---

## Detailed steps, up to the first checkpoint

The first checkpoint M3 meets is C2 itself, which gates Task 1. Tasks 2-11 stay at outline plus
interfaces, built test-first with one review each (owner's build process A); the one piece of
Task 3 that changes existing code and an existing test is written out below. C3 is written in
full because it is the only live write in the project so far.

### Task 1: C2 gate (no code)

**Files:**
- Modify: `docs/plans/2026-09-28-soundtouch-watchdog-m3.md` (this plan: decisions and amendments,
  never a figure)
- Create (git-ignored): `docs/plans/m3-site-results.local.md` (every figure C2 yields)
- Modify (git-ignored): `EXECUTION-USER-REVIEW.md` (the owner's answers, user decisions section)
- Modify (only if M4 Task 1 has not landed): `.gitignore` (the `docs/plans/*.local.md` line)

**Interfaces:** none produced; this task decides which of Tasks 2-11 exist and with which values.

**STOP conditions:**
- the C2 week is not over, or the owner's comparison with his private sources is not recorded;
- C2 found a false alert that M2 has not fixed yet (M2 comes first);
- the home site's AfterTouch version changed and upstream source for that tag cannot be read;
- `git check-ignore -v docs/plans/m3-site-results.local.md` does not name the tracked
  `.gitignore` as the source (Step 0).

- [x] **Step 0: Prove the results file cannot be committed.** If the tracked `.gitignore` lacks
  `docs/plans/*.local.md` (M4 Task 1 moves it there from `.git/info/exclude`, which a clone does
  not carry), add that one line and commit it by path first. Then run
  `git check-ignore -v docs/plans/m3-site-results.local.md`: expected a line naming `.gitignore`
  (not `info/exclude`) as the source. As a control, `git check-ignore -v docs/plans/control.md`
  must print nothing and exit 1.
- [x] **Step 1: Confirm C2 is closed.** Read the C2 record (OPEN-WORK and
  `EXECUTION-USER-REVIEW.md`): week dates, the owner's comparison with his private sources, and
  every false alert it found (must be none, or fixed in M2).
- [x] **Step 2: Answer rows 1, 2, 3, 4, 5, 9, 10, 11 from the C2 journal.** Read the watchdog's
  per-pass log lines and messages for the week (the journal of its unit; copy to the session
  scratchpad, never into the repo). Write each count, duration and number into
  `docs/plans/m3-site-results.local.md`; write only the resulting decision per row into this
  plan's table as a new column "C2 decision".
- [x] **Step 3: Answer row 6 read-only.** From the C2 state file's `last_seen` presets (or one
  `check --json` run), decode every location and list the distinct host:port values of the Orion
  ones and whether any preset is still in the legacy form. The values and counts go to the local
  results file; this plan gets the decision only.
- [x] **Step 4: Answer rows 7 and 8.** Read the service version from the week's messages. If it
  is not `0.137.1`, fetch upstream at that tag into the session scratchpad and re-read
  `pkg/service/soundtouchweb/handler_stored_presets.go` (adopt and repair handlers) and
  `mount.go` (routes); record body shape, status codes and whether adopt still re-asks the
  speaker.
- [x] **Step 5: Ask the owner OQ-M3-2, and OQ-M3-1 only if row 4 triggered it** (one decision at
  a time, as listed under "Owner questions"; wait between them).
- [x] **Step 6: Amend the plan.** For every "no", edit the named task's outline row and the
  interfaces above (for example: cut the speaker writer and `STORE_PRESET` if row 2 says no).
  Re-run this plan's self-review table against the amended outline, and re-check every row of
  the guard table: given every other layer still in place after the amendment, can the named
  mutation still turn the named test red? A cut that removes an action or a check can leave a
  test that only one remaining layer holds (for example, with `short` cut, every repair is an
  adopt, and a test pinned to STORE_PRESET no longer runs): re-point such a test to an action
  that exists, assert the exact refusal reason, or give it a whole-stack mutation, and record
  the change in the row. Before committing, grep this
  plan's diff for digits that are not row, slot, task or default-setting numbers, and for any
  host, account or speaker name: expected none.
- [ ] **Step 7: Commit** this plan file by path, message written to a file under `.bitranox/sdd/`
  and passed with `git commit -F`; the message names no site figure.

### Task 3, first piece: narrow `FindingKind.repairable` RED-first

- [ ] **Step 1: RED.** In `tests/test_findings.py`, replace
  `test_repairable_kinds_are_the_three_the_design_names` with
  `test_repairable_kinds_are_account_short_only`, asserting
  `{k for k in FindingKind if k.repairable} == {FindingKind.ACCOUNT_SHORT}`.
  Run `.venv/bin/python -m pytest tests/test_findings.py -v`: expected FAIL naming `disagrees` and
  `short` in the set difference (the code still returns three kinds).
- [ ] **Step 2: GREEN.** Reduce `_REPAIRABLE` in `domain/findings.py` to
  `FindingKind.ACCOUNT_SHORT`; rewrite the property's docstring to state the rule (which kind an
  opt-in repair may act on, why `disagrees` never is, and why `short` is alerted rather than
  repaired), with no plan or checkpoint reference. Run the
  test: PASS.
- [ ] **Step 3: Mutation.** With the `mutation_arm` jig, re-add `DISAGREES` to `_REPAIRABLE`,
  and in a second arm `SHORT`: the test must fail by name in each (G12). Then `make test`, and commit by path.

### Checkpoint C3: one supervised repair at the home site

Everything below is an OWNER GATE: the executor stops before each write-capable step, shows the
exact command and configuration, and waits for the owner's go-ahead for that step. A previous
yes never carries over. Every figure C3 yields goes to `docs/plans/m3-site-results.local.md`.

Prerequisites (each checked, not assumed):

- Tasks 2-11 merged, `make test` green, the mutation audit of Task 11 recorded.
- The per-pass structured fields reach the home site's journal (OPEN-WORK rank 40, the owner's
  Task 1 decision of 2026-10-11): one record read back with `journalctl -u soundtouch-watchdog -o
  json -n 1` carries the finding kinds and the pass duration, so C3's figures come from the
  watchdog's own record.
- Any other repairer at the home site runs observe-only (OQ-M3-2), confirmed from the running
  system, not from memory.
- A copy of the service's stored presets for the account and of every speaker's `/presets`
  taken read-only before anything (so a person can restore by hand), kept outside the repo.
- The M3 build reaches the home site as a dev-version wheel: `uv build` with a version that is
  not on PyPI (for example `1.1.0.dev1`), installed with `--no-cache` (uv reuses an unpacked
  archive at the same version), and the running process's LOADED version printed
  (`soundtouch-watchdog --version` from the unit's own interpreter, and the start message) before
  C3.1.

- [ ] **C3.1: dry run for one day.** Owner gate: switch the home site's watchdog to
  `repair.enabled = true`, `repair.dry_run = true`, `kinds = ["account-short"]`; confirm from the
  start message that the recording writer is wired. Expected: no "would write" line on a healthy
  site for a day. Any plan on a healthy site is a defect: stop, fix, repeat.
- [ ] **C3.2: the fault.** The owner makes it himself, by the method chosen at OQ-M3-3. Caution:
  while the copy is thin, any preset edit in the player or on a speaker can fire an account sync
  that empties speakers. Nobody edits presets during C3, and C3.2 and C3.3 run in one sitting.
  The copy stays thin for longer than it looks, so the restore deadline is computed BEFORE the
  fault is made, from the site's own configuration: up to one poll interval until a pass first
  sees the fault, plus the confirm hold (5 min), plus `max(0, quiet_s - hold)` until the dry-run
  line appears, plus the time the owner takes for C3.3's go-ahead, plus up to one more poll
  interval (after switching `dry_run = false` and restarting) or `quiet_s` (the `repair`
  command) until the live repair. The computed deadline goes into the local results file; past
  it, or if the owner withholds C3.3's go-ahead, he restores the copy by hand. Before C3.3, confirm the fault read-only: a stored-presets
  GET for the account's speakers shows the thin row. Expected: after the confirm hold and the
  quiet period, a pass puts "would adopt slot ... on <speaker>, preset sharing is account-wide"
  into its digest and nothing is sent (proven on `FakeSite` in Task 9; this proves it live).
- [ ] **C3.3: the live repair.** Owner gate: switch `dry_run = false`, or run
  `soundtouch-watchdog repair --speaker <id> --json` once with the owner watching (it waits the
  quiet period, then takes the lock). Expected: the write-ahead record in the state file before
  the request, one adopt request per planned slot, then the account-wide re-read; outcome HELD;
  the message names every speaker of the account with before and after; the service's copy is
  complete again; no speaker's presets changed.
- [ ] **C3.4: measure what the plan assumed.** From the outcome's timings: how long until the
  stored copy was complete, whether any other speaker's presets moved, the player's cache lag.
  Figures to the local results file. Update the `quiet_s`, `settle_s` and `verify_after_s`
  defaults if the measurement says so (Task 2 values, a new commit whose message names the
  setting and not the figure it came from).
- C3.5 (`short`) was cut at Task 1 with `short` repair (C2 row 2).
- [ ] **C3.6: record.** Figures in the local results file; the owner's answers in
  `EXECUTION-USER-REVIEW.md`; the default `kinds` set to exactly the kinds C3 exercised (a
  commit), then Task 12.

---

## Self-review (against the design, the MID plan and M2)

**Coverage.** Design and MID requirement -> where it lands:

| Requirement                                                                 | Plan                                                                |
|-----------------------------------------------------------------------------|---------------------------------------------------------------------|
| Repair is opt-in, read-only by default                                      | Global Constraints, Task 2 (`enabled` false), G13a, G13b            |
| First faulty reading repaired once, every repair mailed                     | Decision 3 (after the confirm hold and quiet period), Tasks 8-9, G5 |
| Re-read the precondition in the same pass, refuse if moved                  | G1, Task 7                                                          |
| Never write while the radio source is not READY                             | G2, Task 7                                                          |
| Adopt only a location that resolves to the configured host; read every form | G3, G3b, G3c, G3e, decisions 4-5, Task 3                            |
| Verify after writing; the player's cache lags about a minute                | G4b, G4c, decision 7 (`verify_after_s` 10, 70), C3.4                |
| Name account-wide sharing in every repair message                           | G5, decision 12                                                     |
| One repair per account per six hours, then the ordinary alert               | G6, decision 2, Task 4                                              |
| `disagrees` never automatic (correction 9)                                  | decision 1, G12 (Task 3 RED-first)                                  |
| `account-short` service-side through adopt (correction 9)                   | decisions 1, 4, 9, Task 6, G19                                      |
| `short` from last-known-good (correction 9)                                 | cut at Task 1 (C2 row 2): alerted, not repaired; decision 1         |
| `unregistered` never repaired (correction 1)                                | decision 1, G11                                                     |
| `wedged` repair out of version 1 (design)                                   | decision 1                                                          |
| At most one repair per pass (design step 6)                                 | G7, G7b, Task 9                                                     |
| Repair RED-first, one failing test per guard                                | guard table, Task 11 mutation audit                                 |
| One deliberate repair on one speaker with the owner's go-ahead (C3)         | C3                                                                  |
| State survives restarts (design); v1 files exist in the wild                | decisions 2, 10, Task 5, G17, G22                                   |
| No measured site data in tracked files (design, M1 constraints)             | Global Constraints, Task 1 Steps 0, 2, 3, 6; C3                     |
| Ships later as a minor (C1 decision 1)                                      | Task 12 through M4's Tasks 9, 10, 13, 14                            |

**Placeholder scan.** No TBD. Tasks 2-11 carry outline and interfaces only, by the owner's build
process A (as M2), except Task 3's first piece, which changes an existing test and is written
out; every guard has a named test and a named mutation that can be expressed against the code
the test drives. C3.2's method is an owner question on purpose: it is a live write on his site.

**Type consistency.** Checked: every type is defined by the task that first needs it (Task 3
before Task 4 before Task 7); the value types `watch.py` needs (`RepairResult`, `AccountView`)
live in `domain/repair_types.py`, which imports neither `watch.py` nor `repair.py`, so the two
never import each other; `RepairWrite` is what `RepairWriter` takes and what
`RepairOutcome.sent` holds; `Refusal` is returned by `plan_repair`, `choose_repair` (inside
`RepairChoice`), `precondition` and `repair_due`; `RepairResult` is shared by `judge_repair`,
`RepairRecord` and `RepairLatch`; `window_key(account)` is the key of `WatchState.repairs` and of
`WatchState.account_views`; `AccountView` is what `observe_accounts` stores, what
`RepairPlan.quiet_view` carries and what `precondition` compares against, and its `slot_since`
is what `choose_repair`'s per-slot check reads; `SLOT_NOT_CONFIRMED` is defined with the other
reasons in Task 3 before Task 4 uses it; `interrupt_stale` (Task 4) is what every lock holder
calls after its load, so `StateStore` (Task 5) never converts; `is_confirmed` is the
one predicate the fold and `choose_repair` share; `Sleeper` and `Clock` are M2's ports, not
redefined; `RepairWait` is separate from `Sleeper` because the stop event must not cut it;
`AfterTouchWriter` is the only holder of `adopt`, and `HttpRepairWriter` the only holder of an
`AfterTouchWriter`.

**Adversarial pass (run after the first draft; what it found and what changed):**

1. The first draft verified the TARGET speaker only, while one write reaches every speaker of
   the account. Fixed: decision 7 and G8 verify every speaker of the
   account.
2. The first draft kept the design's step order (deliver, then repair). With a threshold-1 kind
   and a five-minute hold that sends an alert AND a "repaired" message for one fault. Fixed:
   decision 3, repair on the confirming pass before its fold.
3. `FindingKind.repairable` as built (M1) includes `disagrees`, contradicting correction 9. Fixed:
   Task 3's first piece narrows it RED-first against the existing test that pins three kinds.
4. The first draft took the Orion host from the watchdog's own `service_url`. At a compose install
   beside AfterTouch that is loopback, and a loopback location never plays. Fixed: decision 5.
5. A both-sides loss looks like a real loss and like a deliberate delete in the player alike.
   The first draft repaired it; that would silently revert every deliberate delete made without
   `accept`. Fixed: decision 1 excludes it; C2 row 5 lets the owner reopen it with a guard.
6. The first draft let a refused plan start the window. A refusal sends nothing, so a stale view
   (G1) would have blocked the account for six hours with nothing done. Fixed: decision 2.
7. The M1 MID plan says "tasks written after C2"; this plan is written before. Fixed by the C2
   confirmation table and by gating Task 1 on C2, so nothing is built against an unconfirmed
   value.
8. `choose_repair` first returned one `Refusal`. With two accounts faulty and one inside its
   window, the other account's refusal reason was lost, and a refusal that mails every pass would
   be the alert fan-out M2 exists to avoid. Fixed: `RepairChoice` carries every refusal to the
   log line, and a standing one once into the key's `repair_note`.
9. C3's first proposed fault (the account copy moved aside) empties the whole stored copy: a
   preset edit during it could wipe every speaker for real. Fixed: OQ-M3-3 offers the one-slot
   fault as the recommendation, and C3.2 and C3.3 run in one sitting with a by-hand restore.
10. Without a last-known-good (a first run), decision 4 had no source and no stated outcome.
    Fixed: `NO_SOURCE`, nothing planned.

**Second adversarial pass (after the review in `.bitranox/sdd/plans-review.md`; new holes the
fixes opened, and what closed them):**

11. The write-ahead record is written after the precondition re-read, not before it, so a refused
    precondition leaves no `IN_PROGRESS` record behind and never latches for nothing; the one
    remaining false latch (a crash between the record and the first request) fails closed.
12. A `DRY_RUN` record that counted as a window would have blocked the live repair at C3.3 for up
    to six hours after C3.2's dry-run line. Fixed: `repair_due` ignores `DRY_RUN` (G23).
13. M2's sleeper is the stop event's `wait`: a SIGTERM during the settle would have returned at
    once and made the verify read inside the cache window, giving a false DID-NOT-HOLD (a false
    latch) or a false HELD. Fixed: the repair phase waits on `RepairWait` (G24), and stop is
    honoured after the phase; the stop timeouts leave room for it.
14. The `repair` command's quiet-period wait, if taken under the state lock, would hold the lock
    for minutes and push a waiting `serve` pass past its deadline into exit 70. Fixed: the wait
    happens before the lock, and the pass deadline starts when the pass holds the lock (G25).
15. Requiring every speaker of the account to agree (G19) means one sleeping speaker on the
    account blocks its repair; that is accepted (the ordinary alert still goes out, and the
    standing refusal is named in it), because adopting past an unread peer spreads one write
    account-wide unverified.
16. The results file had to be ignored before Task 1 writes it, and M4 Task 1 (which moves the
    rule into the tracked `.gitignore`) can land after Task 1 starts. Fixed: Task 1 Step 0 proves
    the source of the ignore with a control.
17. A replaced state could not know it had been latched, so a corrupt or downgraded state file
    re-armed repair after a SPREAD. Fixed: decision 10 and G22 start such a state latched.
18. The mutation for G7 in the first draft ("loop over every plan") could not be written against
    a `RepairChoice` that holds one plan. Fixed: G7's mutation repeats the repair phase in
    `run_pass`, where the one-per-pass property actually lives, and G7b pins the refusal in
    `choose_repair`.
19. The confirming pass of a confirm hold may be a recheck that reads only the held speakers, so
    a rule that needed every peer "read on the confirming pass" would have refused every repair
    (`ACCOUNT_NOT_READ`) or, worse, judged peers from a stale reading. Fixed: `precondition` reads
    every speaker of the account itself and applies the quiet-period and account-agreement checks
    to that fresh read.


**Third adversarial pass (after the re-review in `.bitranox/sdd/plans-rereview.md`; new holes the
fixes opened, and what closed them):**

20. `RepairRecord` in `watch.py` needs `RepairResult`, and `plan_repair` in `repair.py` needs
    `Baseline` from `watch.py`: an import cycle the first two drafts carried. Fixed: the shared
    value types live in `domain/repair_types.py`.
21. A view taken by the fold would not exist when `choose_repair` runs before the fold on the
    first faulty pass, so a "no view" refusal would silently become a third layer under G18c and
    keep it green under the two-mutation arm. Fixed: `observe_accounts` runs before
    `choose_repair`, and G18c's row says the no-view refusal is not what holds.
22. A quiet check that measured from a view which never moves would refuse forever after one
    change, and one that moved on every pass would never reach `quiet_s`. Fixed: the view is
    replaced only when the account differs from it, so the quiet period restarts from the last
    change and ends `quiet_s` after it.
23. Adding checks to `precondition` (answered, readable stored copy, quiet over every speaker)
    made several guard tests depend on which check fires first. Fixed: a fixed check order and
    exact-reason assertions, so a mutation of an earlier check surfaces as a later reason.
24. G13b's disabled config with the default `dry_run` would have let the dry-run layer hide the
    mutation. Fixed: the test sets both switches explicitly.
25. G17's interruption through a plain exception could be caught by a pass's error handling and
    followed by the end-of-pass write, which records the window and hides the missing write-ahead.
    Fixed: `SimulatedKill` is a `BaseException`, and the test reads the file directly.
26. G21's "skip `repair_due`" mutation was the same code as G6's; the command-specific risk is a
    window read before the lock. Fixed: the test writes the window while the command waits.
27. A `repair-reset` that cleared the whole repair record would have erased an `INTERRUPTED`
    window or a `pending_verify`. Fixed: decision 15 clears the latch only (G26b).
28. Bounding `serve`'s lock wait below a `repair` command's deadline would skip passes while a
    healthy command runs. Fixed: the bound is the pass deadline plus a margin, and the command's
    own deadline equals the pass deadline.
29. (Moot since Task 1 cut `short` repair; kept as the record of the pass.) `short` repair now also needs every peer of the account readable (the quiet check covers
    every speaker for both actions), so a sleeping peer blocks a `short` repair as it already
    blocked an adopt; accepted for the same reason as item 15.
30. A test that `choose_repair` and the fold agree cannot fail when both call one shared
    predicate and the mutation is in that predicate. Fixed: G30 compares both against a
    hand-written oracle, with a second mutation for `choose_repair` bypassing the predicate.
31. A test that calls `plan_repair` directly cannot see a defect in `account_devices`, which
    `choose_repair` computes, and `choose_repair` exists only from Task 4 while G19 is Task 3's.
    Fixed: G19c (Task 4) drives `choose_repair`, with a view taken while the peer answered so the
    no-view refusal cannot hide the mutation.
32. G1's "skip the re-read" mutation, run on a recheck pass, would judge readings that lack the
    peers and be refused by check (2) instead. Fixed: G1 runs on a regular pass.
33. The state lock is an OS lock that waits on the real clock, so a lock wait driven by the fake
    monotonic clock cannot be written. Fixed: G25 checks the event order through M2's injected
    lock and timer, and G28 injects a short real bound with a test-owned join timeout.
34. Dropping check (1) alone for a target that did not answer is caught by check (3), since an
    unanswered speaker is never READY, so a "drop (1) and (2)" whole-stack arm stays green.
    Fixed: G16 asserts the exact reason, and G16b's whole-stack arm substitutes the pass reading
    for the unanswered re-read, which passes every check at once.

**Fourth adversarial pass (after the re-review in `.bitranox/sdd/plans-rereview-2.md`; new holes
the fixes opened, and what closed them):**

35. Per-slot confirmation adds a third layer under G18c, so its "G18a and G18b at once" arm stayed
    green: the slot check still refused the first sighting of the delete. Fixed: G18c's arm now
    removes all three layers, and G18d, which has two layers, names both in one arm plus the slot
    check alone through its exact reason.
36. The `repair` command builds its own view; had it stamped every slot with its own first read,
    a slot would always be younger than the hold after the `quiet_s` wait, and the command could
    never act. Fixed: it carries `slot_since` from the persisted view and waits until the hold
    has passed; a slot not in the persisted view gets the command's first read, which fails slow.
37. The hold is a setting that M2 accepts at 0, which would remove the key's hold and the slot's
    hold at once and leave decision 3's layers false without any test noticing. Fixed: G3d
    refuses repair while the hold is 0.
38. A `finally` that cancels the deadline could grow into one that also saves state, which would
    write the window at the end of a killed pass and hide a missing write-ahead from G17. Fixed:
    G25b asserts the file after `SimulatedKill` holds exactly what the write-ahead made.
39. With the conversion of `IN_PROGRESS` moved out of `StateStore.load`, a pass that forgot to call
    `interrupt_stale` would never latch an interrupted repair while the window alone still kept
    the next pass from sending. Checked rather than changed: G17 (ii) already asserts the latch
    `INTERRUPTED`, not only zero requests, so it goes red; Task 9 now names the call, and G31's
    control arm asserts the same from the pass side.
40. A delivery re-lock that gives up must not be read as a failed pass: counted as one, three
    re-lock timeouts behind a busy `repair` command would send the self-report for a watchdog
    that works. Fixed: decision 11 ends the pass without raising, and G28b's second mutation
    (raise on the re-lock timeout) turns it red.

**Task 1 amendment (C2 answered; owner decisions of 2026-10-11 in `EXECUTION-USER-REVIEW.md`):**

41. C2 row 2 saw no speaker-only loss, so `short` repair is cut as pre-registered: no speaker
    write, no `HttpSpeakerWriter`, no `STORE_PRESET`, no `store_gap_s`, no C3.5 and no OG-M3-4;
    `FindingKind.repairable` narrows to `account-short` alone (G12 gains a second arm). G4a,
    which judged a store-preset, is gone; G1 and G16 keep their ADOPT arms.
42. C2 row 6 found every preset in the relative Orion form, which names no host, while
    decisions 4 and 5 compared a host the presets were assumed to carry: as written, every
    repair at the home site would have been refused. The owner chose to treat the relative form
    as the safe one and to check the registry instead: decision 4 (b) accepts the relative form
    or the configured host, and the new (b2) refuses `HOST_MISMATCH` unless the pass's registry
    advertises the Orion base URL at `speaker_service_url`. G3 now pins that the relative form
    is accepted (its mutation is the strict rule Task 1 replaced), G3c keeps the foreign forms
    out with the registry pinned correct so (b2) cannot hide it, and G3e pins (b2). In DNS mode
    the registry advertises a Bose host and repair refuses; that fails closed.
43. With `short` gone, the old G9 (never overwrite an occupied slot) had no filter left to
    mutate, since `compare_stored` yields only slots the stored copy lacks. The way an adopt
    could still overwrite is a slot the stored copy fills between the pass read and the re-read,
    so G9 now pins that check (4) covers the target's stored row; quiet would refuse it too, and
    the exact reason is what turns red. G10 moves from the service row to decision 4 (a), which
    had no guard of its own.
44. C2's journal held counts, not kinds or durations (the shipped logging keeps structured
    fields out of the journal), so the C3 prerequisites now require one record read back with
    the finding kinds and the pass duration in it.

## Review findings not taken, and why

- **I5, for G7 only (move G7's mutation into `choose_repair`).** The review is right that "loop
  over every plan in `run_pass`" cannot be written against a `RepairChoice` that holds one plan.
  But the one-per-pass property lives in `run_pass` calling the repair phase once: after one
  repair, the state holds that account's window and a second `choose_repair` call would plan the
  next account. So this plan keeps G7 in `run_pass` with a mutation that can be written
  ("repeat the repair phase until `choose_repair` plans nothing") and adds G7b in `choose_repair`
  for the refusal that names the account not chosen. Both halves are pinned; the review's
  placement alone would have left the property that actually bounds writes per pass without a mutation.
- **m3, in part ("any name").** Refusing every host name, so that only literal addresses pass,
  would reject the common case of a service host reached by its DNS name. Decision 5 instead
  refuses `localhost` and `.localhost` names outright and resolves any other name once at load,
  refusing it when any address it resolves to is loopback, link-local or unspecified, or when it
  does not resolve; the resolver is injectable, so G3b tests the name path without the network.
- **m-h, in part (the recording writer returns the rows the pass read).** Taken differently: the
  recorder returns `()` from `adopt`, because no judgement reads a writer's return value
  (`judge_repair` takes only the before and after re-reads) and composition cannot know any
  speaker's rows when it builds the writer. The review's other half is taken as proposed: in dry
  run `run_repair` writes no `IN_PROGRESS` record (decision 8, G14b).
