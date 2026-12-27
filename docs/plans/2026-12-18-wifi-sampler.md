# Wi-Fi Sampler, Daily Wi-Fi Report and wifi-link Alert (backlog [31]) Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use bitranox:process-agents-subagent-driven-development to implement this
> plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

Mode: quality

**Goal:** Move the per-minute Wi-Fi sampling into `serve`, keep the samples in the watchdog's own
SQLite file, mail a daily seven-day report with a per-speaker timeline, and raise a `wifi-link`
finding that holds back the same speaker's `unreachable` alert while it stands.

**Architecture:** Five milestones, each merged to `main` with sampling off by default, so no site
changes until its owner switches sampling on. M1 extracts one speaker-ssh adapter with capped
output (`adapters/speaker/ssh.py`) and gives the ssh login its own table (`[watchdog.ssh]`). M2
adds the store (`adapters/store/sqlite.py`), the probe, the sampler thread inside `serve` and the
`/networkInfo` read. M3 adds the report (pure fold in the domain, three new mail blocks, a
`wifi report` command). M4 adds `wifi-link` and the mask, as a post-fold step beside `withheld`.
M5 adds the self-check lines, the docs and the cut-over description; its one-time import was dropped
by the owner on 2026-12-27 (design section 7.5).

**Tech Stack:** Python 3.15 (`requires-python = ">=3.15"`), stdlib `sqlite3`, `subprocess` and
`selectors`, pydantic v2 (settings, `extra="forbid"`), lxml (speaker XML), pyright strict, ruff
(line length 120, target py315, Markdown code blocks included), import-linter (3 contracts),
pytest with `--doctest-modules`, bmk (`make test`).

## Frozen inputs

- Spec: `docs/plans/2026-12-05-wifi-sampler-design.md` as commit `1ec118f` holds it: redacted in
  place in `406fe30` (Q4; host and room names are placeholders, `site-a`, `Speaker A`), then one
  non-goal line corrected in `1ec118f`, because the other two sites were measured on 2026-12-18 to
  run the watchdog (since 0.3.1) with sampling off, not to run none. Its section 16 carries
  the owner's decisions of 2026-12-17; section 13 the tense points. The design is the spec; where
  this plan departs from it, the departure is listed under "Decisions (autonomous)" with its reason.
- Code base: the plan's base is `origin/main` at `b07cca3` (release 0.3.2); the branch
  `feat/31-m1-speaker-shell` carries the design, this plan and Tasks 1 to 3 on top of it. M1 was
  first built and replayed on `29b95f6` over `87fcac9` (release 0.3.1; see "False premises found
  while planning" and "Build and replay record") and then rebased onto `b07cca3`. M1 is merged;
  M2 was built on `3bc535e` and rebased onto `origin/main` at `c5ed4c1`, the base of the branch
  `feat/31-m2-sampling`.
- The owner's earlier answers on [31] live in the git-ignored decision log of the main checkout.
  They are referred to by date here, not quoted: some name private hosts.

## Global Constraints

Each floor names what sets it.

- Python floor 3.15: `requires-python = ">=3.15"` and ruff `target-version = "py315"` in
  `pyproject.toml` at `87fcac9`.
- SQLite floor 3.30 (window functions and `FILTER`), set by the design section 7.1; the store's
  open refuses an older library by name (M2). Measured at CP-1: Python 3.15.3 linking SQLite
  3.55.0 at every site.
- The gate is `make test` (bmk): ruff format and check over the whole tree (Markdown code blocks
  included), import-linter, pyright strict, pytest with `--doctest-modules`, coverage
  `fail_under = 80`. Measured in a scratch clone of `29b95f6`: about 3 minutes per run, green at
  each of Tasks 1 to 3.
- `make test` may raise dependency floors in `pyproject.toml` (measured while building M1:
  `filelock>=4.5.0`, `hypothesis>=6.171.0`). That edit is no task's: run
  `git -C "$WT" checkout -- pyproject.toml` before every commit.
- `make test` reads the git index: stage a task's files (`git -C "$WT" add -A`) before running it.
- Layers (import-linter contracts in `pyproject.toml`): the domain imports no adapter or
  composition and writes no markup (`html` is forbidden there). Ports live in `application`;
  doubles live in `src/soundtouch_watchdog/adapters/memory` and are injected at real seams.
- ruff gates: `PLR0913` (at most 5 parameters, exempt only in `tests`, `application/*.py`,
  `adapters/{cli,config,email,memory}`), `FBT`, `S`, `TCH`, `ERA`, `PERF`, `RUF100` (an unused
  `noqa` is itself a finding). `C90` is not selected; keep functions near 20 lines anyway.
- Tests: no monkeypatching of our own code (the environment and the network are edges). Every
  guard has a test that fails without it, shown RED by a mutation arm killed by an assertion
  (`mutation_arm.py --battery`), never by a collection error. A battery arm never makes a test
  read an endless stream: a mutant that drops a cap would buffer it until the timeout (the flood
  in every test is a finite 16 MiB).
- Platforms: CI runs `ubuntu-latest` only (`[tool.ci] os` in `pyproject.toml`); the tests that
  start real programs are marked `os_linux`.
- Public repository: no private host name, address, speaker or room name, SSID or BSSID in code,
  tests, fixtures, docs or this plan. Addresses are from 192.0.2.0/24, device ids and MACs from the
  `F0F0` namespace, speakers are `Speaker 1`, `Speaker 2`.
- Data: frozen slotted dataclasses in the domain, pydantic models only at the settings and state
  boundaries, `__all__` in every module, Google docstrings with doctests where they fit, ASCII only.
- State file: schema stays v1. A new key is left out of `state.json` while it is empty (the existing
  rule, `adapters/state/document.py`).
- Nothing is switched on at any site: `[watchdog.wifi] enabled` defaults to `false`. No machine
  repository is touched. No release, no version bump, no tag without the owner's word.
- Every git call names its repository by absolute path (`git -C "$WT" ...`), and a commit message is
  a file written in an earlier call (`git commit -F`). No tool or AI attribution in any commit.
- `WT` below is the root of the execution worktree; `SCR` a scratch directory of the executor's own
  (`mktemp -d`). The jig `mutation_arm.py` is the installed bitranox plugin's
  `skills/compuse-toolbox/scripts/mutation_arm.py`; resolve it once with
  `MA=$(ls -d ~/.claude/plugins/cache/bitranox-skills/bitranox/*/skills/compuse-toolbox/scripts/mutation_arm.py | sort -V | tail -1)`.

## What this plan covers, and where the detail stops

HIGH and MID cover all five milestones. DETAILED covers milestones M1 (Tasks 1 to 3) and M2 (Tasks
4 to 14) and stops at checkpoint CP-2. M2's tasks were written once CP-1 was decided (the owner's
answers to Q1, Q3 and Q5, and the CP-1 facts). Milestones M3 to M5 get their tasks once CP-2 is
decided: the side-by-side run may change what the report counts. Task-level code written before
it would be a stale brief.

Every M1 task was built and gated before its text was written: each task is one commit in a
scratch clone of `29b95f6`, `make test` passed at each task's state, and each task's battery ran
there with every arm killed by an assertion. The code blocks below are generated from those
commits: "Create" blocks are whole files, "Patch" blocks are `git diff` output to apply with
`git apply`. Replaying the plan's blocks onto `29b95f6` reproduces each task's tree byte for byte
(see "Build and replay record").

## Elephants in the room (review of the design before planning)

Ranked by what they could cost.

1. **Scope for one builder.** Six new modules, a store with migrations, a second thread inside
   `serve`, three new mail blocks with two renderers, a command, an import, and the first rule in
   the fold where one finding kind changes another. At this codebase's standard (every guard
   mutation-proven) that is weeks, not days. Built and merged as one piece it would be reviewed as
   one piece and fail as one. The plan cuts it into five milestones that each merge with sampling
   off, and keeps the owner's "one go" (2026-11-08, Q1 B) where it matters to the sites: one
   cut-over after M5, no timers left outside the watchdog afterwards.
2. **Every release reaches every site the next morning.** The sites install the newest release
   automatically. So M1's config break (old ssh keys refused, decided 2026-12-17) stops `serve` at
   any site whose configuration still sets them, and anything that makes `self-check` fail turns an
   upgrade into a rollback. Two questions follow (Q2, Q3), and a CP-1 read-only check of each
   site's configuration for the two keys.
3. **Riskiest assumptions, ranked.**
   1. A second thread and an SQLite file inside `serve`, under its sandbox and its `os._exit(70)`
      deadline: the SQLite version of the deployed interpreter and the `-wal`/`-shm` files in the
      state directory are unmeasured (CP-1 facts).
   2. The new probe counts lost and slow minutes the way the old sampler did: only a run of both
      side by side shows it (Q1). The cut-over deletes the old one.
   3. The mask is the first cross-kind rule in the fold; site scope makes it subtle (design 8.4).
   4. The report's local days of 23 to 25 hours and its cells.
4. **Adopt versus rebuild.** The old sampler and report scripts already do most of the probe and the
   report table. The owner chose to move them in (Q1 B); the plan ports their `iw` parsers and table
   rules, re-tested against redacted fixtures, and rebuilds only storage, scheduling, the alert and
   the timeline. Not ported: the old whole-file record loader (design 11).
5. **Over-engineering against need.** Kept: numbered migrations (one tuple, one loop), the damaged
   file moved aside, the first-contact lock (cheap). Changed: the mask is built as a step after the
   fold, beside the existing `withheld` (`domain/policy.py`), not inside `_arm` (decision D-2): the
   same decided behaviour on one tested mechanism.
6. **Gaps in the design, found against the code.**
   - The interface name the sampler puts into `iw dev <if> ...` comes from the speaker's own
     `/networkInfo` answer and reaches a shell on the speaker. Untrusted input: M2 takes it only if
     the whole value is `wlan[0-9]` (decision D-4, `re.fullmatch` with `re.ASCII`).
   - The sixth GET (`/networkInfo`) shares the speaker's read budget. A failed or unparsable answer
     must never make a speaker unreachable or change its streak; the design is silent (M2 rule).
   - Missing cross-setting checks (design 10): `thresholds.wifi_link` below the samples one hour
     holds (`3600 / sample_interval_s`; at 300 s there are only 12, and 20 could never fire), and
     `link_back_samples` likewise. M2 and M4 refuse both at load.
   - SSIDs and BSSIDs are private identifiers the fixture redaction gate
     (`tests/test_fixtures_redacted.py`) does not know: it scans only `.json` and `.xml` and no
     `ssid` attribute, while `iw` output is text. M2 extends the gate before adding any fixture.
   - Design 5.1 says the clock repair's tests "stay as they are"; with decision 3 (the keys move)
     the tests that set `ssh_user` or `ssh_binary` on `ClockRepairSettings` cannot. Their
     assertions stay; their constructors change (Task 2).
   - Design 11 proves the report's memory with `tracemalloc`, which does not see SQLite's own C
     allocations. M3 measures the maximum RSS of a child process at 1 and 14 days instead (D-7).
   - Design 12 makes `self-check` fail on stale samples; the presence-history precedent (0.3.1)
     made such history information only, because a failing `self-check` rolls an upgrade back (Q2,
     settled 2026-12-18 as D-8).
   - A new `state.json` field (the last reported day, decision 5) and rollback: `StateDocument`
     forbids unknown keys, so once the first report is delivered, a rollback to an older release
     sets `state.json` aside as corrupt. The empty-key rule covers only the empty case. Same class
     as backlog [56]; M3's CHANGELOG entry names it.
7. **Public-repository hygiene.** The committed design names private hosts and rooms (its sections
   0, 2, 13 and 14, partly inside verbatim quotes). Merging any milestone publishes it (Q4,
   settled 2026-12-18: redacted in place, `406fe30`).
8. **Work in other repositories.** Retiring the old timers and scripts and switching sampling on
   belong to the site's machine repository and its own session; this repository only documents the
   step (design 14).
9. **Does it solve the problem?** Yes: the owner's goals are no timers outside the watchdog, the
   report with a timeline, and an early alert. Measured (design 16.4): Wi-Fi drops are rare, one
   real outage in two weeks across three speakers, so the alert is a safety net and the daily
   report carries the everyday value.

## HIGH

| Milestone | Delivers                                                                                                           | Ships switched                          | Ends at                                       |
|-----------|--------------------------------------------------------------------------------------------------------------------|-----------------------------------------|-----------------------------------------------|
| M1        | One speaker-ssh adapter with capped output; `[watchdog.ssh]`; the old clock keys refused                           | on (the clock repair uses it)           | CP-1                                          |
| M2        | Store, migrations, damage handling; probe and `iw` parsers; sampler thread in `serve`; `/networkInfo` and the set  | off (`[watchdog.wifi] enabled = false`) | CP-2                                          |
| M3        | Daily report: fold, `Table`/`Timeline`/`Legend` blocks, text and HTML, `wifi_report` switch, `wifi report` command | off (no report owed while sampling off) | merge                                         |
| M4        | `wifi-link` finding, coverage, the mask (speaker and site scope), the routing guard                                | off (no samples, no finding)            | merge                                         |
| M5        | One-time JSONL import, `self-check` lines, docs, cut-over description, CHANGELOG                                   | off                                     | CP-3: release and cut-over, on the owner's go |

- **MVP slice:** M1 to M3 replace what the old scripts do today (samples and the morning report).
  M4 is the decided addition. The cut-over waits for M5 (one go, decided).
- **Cut, as the design cuts it:** no pass history, `state.json` not moved, no sampling at the other
  sites, no ad-hoc probe command, no finding kind for a changed host key.
- **Checkpoints:**
  - **CP-1 (after M1):** the owner answers Q1, Q3 and Q5 (Q2 and Q4 are settled, see "Questions
    for the owner"); the team lead gathers the CP-1 facts (read-only, no confirmation needed): the
    SQLite version the deployed interpreter links at each site; whether any site sets
    `repair.clock.ssh_user` or `ssh_binary` in any layer the loader reads (the files under
    `/etc/xdg/soundtouch-watchdog` with `config.d`, the user layer, the `.env` file and the
    environment, i.e. the unit's `Environment=` and `EnvironmentFile=`); that the service user can
    read the old sampler's log files; and that the unit's sandbox lets `serve` write new files in its
    state directory. Measured 2026-12-18 at all three sites: no configuration file sets either key,
    and the unit has no `Environment=` and no `EnvironmentFile=`, so no environment layer sets them
    either. M2's tasks are then written.
  - **CP-2 (after M2):** the parallel run at the sampling site (Q1: two days), then a
    minute-by-minute comparison of lost and slow against the old log, by the rule the owner
    confirms or changes before the run (Q8); M3 starts on its result ("CP-2: the side-by-side
    run").
  - **CP-3 (after M5):** release and cut-over, each on the owner's word.
- **Merge step, at the end of each milestone (M1 to M5):** `git -C "$WT" fetch origin`, then rebase
  the milestone's branch onto `origin/main`; resolve `CHANGELOG.md` with `[Unreleased]` above the
  newest release heading (no entry moved under a released one); run `make test` on the rebased
  tree, and revert any floor raise it makes (`git -C "$WT" checkout -- pyproject.toml`); merge to `main` and push only on the
  owner's word. M1: the branch `feat/31-m1-speaker-shell` is already rebased onto `b07cca3` (0.3.2)
  with `CHANGELOG.md` resolved; its gate on the rebased tree and the owner's word remain.
- **Risks carried:** ranked in "Elephants" 3; the release reach in Elephants 2.

## MID

### M1: the speaker shell (built; signatures as committed in Tasks 1 to 3)

- `adapters/process.py`: `OutputCaps(stdout: int = 65536, stderr: int = 16384)`, `OVER_CAP = 125`,
  `run_bounded(argv, *, env_overrides, drop_env_prefixes, timeout_s, caps) -> CommandResult`,
  which conforms to `TimedCommandRunner`. Both pipes are read together; one byte past a cap kills
  the command (125, stderr `output over the cap (<stream>, <cap> bytes)`); the deadline bounds the
  read AND the exit wait (124); a missing program is 127; a program that cannot start raises
  `OSError`, as `run_command` does. `run_command` stays for `install-service`.
- `adapters/config/watchdog.py`: `SshSettings(user="root", binary="ssh")` at `WatchdogSettings.ssh`,
  shipped in `68-watchdog-reachability.toml`. `ClockRepairSettings` refuses `ssh_user` and
  `ssh_binary` with `<old> has moved: set <new> in [watchdog.ssh] instead` (both named at once).
- `adapters/speaker/ssh.py`: `SpeakerShell(ssh: SshSettings, *, state_dir, run=run_bounded)` with
  `run(ip, command, *, timeout_s) -> ShellResult` and `known_hosts`; `ShellResult(returncode,
  stdout, detail, host_key_changed, fix)` with `ok`; `CANNOT_EXECUTE = 126`;
  `known_hosts_problem`. `SshClockSetter(settings, *, ssh, state_dir, run=run_bounded)` rides on it.
  `MakeClockSetter` takes `WatchdogSettings`.
- Verification: the gate at each task's state; batteries of 6, 8 and 7 arms, all killed.

### M2: sampling (built; signatures as committed in Tasks 4 to 13)

Detailed after CP-1 and built before its text was written, like M1. Where this section departs from
what it said before CP-1, the departure is a false premise or a decision below (D-11 to D-34); the
lens review of the detailed tasks changed Tasks 5 to 9 and 11 (D-24 to D-29), the final review
Task 6's self-check (D-30), the failure-modes review Tasks 5, 8, 11 and 12 (D-32 to D-34).

- **Typed speaker calls** (Task 4) `domain/shell.py`: `RunEnd` (`EXITED`, `TIMED_OUT`, `OVER_CAP`,
  `NOT_STARTABLE`, `NOT_FOUND`; Task 5 adds `NOT_STARTED`) says how a local call ended, beside the
  unchanged int sentinels 124 to 127, so a remote 124, 126 or 127 after ssh got in is no longer read as a local failure
  (D-12); `SpeakerAddress(text)` accepts only an IP address in canonical form without a scope id.
  `ShellResult(end, returncode, stdout, stderr_tail, detail, host_key, login_refused,
  waited_for_first_contact)` with `ok`, `host_key_changed` and `refusal` (`SshRefusal.HOST_KEY`,
  `SshRefusal.LOGIN` or `None`; `login_refused` is ssh's own refused-connection or refused-login
  line, matched whole in stderr, D-34); `HostKeyChanged(fix)`. `SpeakerShell.run(address: SpeakerAddress, command, *,
  timeout_s)`; a state directory it cannot use is a `NOT_STARTABLE` result of that call, not a
  constructor error. One `SpeakerShell` per loop is injected into the clock setter
  (`speaker_shell=`), the seam Task 13 shares with the probe.
- **First contact** (Task 5) `adapters/speaker/ssh.py`: an address not yet in `known_hosts`
  (`ssh-keygen -F`, the program beside the configured ssh, `keygen_beside`, bounded by
  `KNOWN_HOSTS_CHECK_TIMEOUT_S`) is called under one process-wide lock; a registry of (known_hosts
  path, address) remembers the known ones; a `host_key` result drops its entry. The wait for the
  lock counts against the call's own `timeout_s`. A call whose time went before ssh could start
  (the wait took it all, or nothing was left) ends `RunEnd.NOT_STARTED` with exit 124, and the clock
  repair keeps no window for it (D-24); every result of a call that had to wait for another call's
  first contact carries `ShellResult.waited_for_first_contact` (D-25). Test: two shells, two
  threads, one new address: the second first contact starts after the first ended; two new
  addresses with the first contact stalled: the second ends `NOT_STARTED` without starting ssh, or,
  started with what was left and cut off, `TIMED_OUT` with the flag set.
- **Settings** (Task 6) `WifiSettings` at `[watchdog.wifi]`: `enabled = false`, `exclude = []`,
  `sample_interval_s = 60` (30 to 3600, a divisor of 3600), `tcp_timeout_s = 3.0`,
  `ssh_timeout_s = 30`, `max_parallel = 8`, `retention_days = 14`; `probe_s` is one speaker's worst
  case (`tcp_timeout_s + ssh_timeout_s`). Refused at load: `probe_s >= sample_interval_s` always;
  `probe_s > intervals.pass_deadline_s` while sampling is on (D-15). Only M2's keys ship; the
  report's and the import's arrive with M3 and M5 (D-13). While sampling is on, the `known_hosts`
  check and self-check's ssh lookup apply as they do for the live clock repair, and `ssh-missing`
  names what needs ssh (`SshUse(binary, keygen, needed_by)`); while sampling is on, an ssh found
  without the `ssh-keygen` that goes with it (`keygen_beside`) is `ssh-missing` too, naming
  `ssh-keygen` (D-27); with sampling off that is a logged warning, never a problem (D-30).
  `ssh-missing` keeps failing an install (D-11).
- **Domain** (Task 7) `domain/wifi.py`: `SshOutcome` (`ok`, `lost`, `hostkey`, `refused`,
  `unusable`) and `classify(end, returncode, *, got_in, refusal: SshRefusal | None = None,
  waited_for_first_contact=False)`: a host-key refusal is `hostkey`; got in (`STATION_MARKER` in
  stdout): exit 0 `ok`, anything else `unusable` (D-5); not got in: ssh's 255 with a refused login
  or connection `refused` (D-34), ssh's 255 without one and a local timeout `lost`, except a
  timeout of a call that waited for another speaker's first contact, which is `unusable` like every
  other end, `NOT_STARTED` included (D-24, D-25). `Interface(name)` only for
  `re.fullmatch(r"wlan[0-9]", name, re.ASCII)` (D-4); `probe_command(interface)`;
  `parse_iw_link`, `parse_station_dump`, `split_probe_output`, `link_key`; `WifiSpeaker`,
  `ProbeResult`, `Sample`, `build_sample(speaker, *, ts, probe)` (a sample's `error` is ssh's
  stderr tail, never stdout); `NetworkInterface`, `NetworkInfo`, `judge_network(info) ->
  NetworkJudgement(state, interface, refused_name_length)` with `NetworkState` (`wifi`, `wired`,
  `unanswered`, `unclear`); `WifiSetEntry`; `SET_RETIRE_AFTER_S = 3600` (Task 11, D-26) and
  `SET_RETIRE_AFTER_PASSES = 2` (D-33); `RoundWritten`, `UnstoredReading`. The redaction gate learns `ssid` attributes and text
  fixtures before the `iw` fixtures land.
- **Store** (Task 8) `adapters/store/sqlite.py`: `WatchdogDb.open(path, *, read_only, busy_timeout_ms,
  now)` refuses an SQLite older than 3.30 (`SqliteTooOldError`) and a newer schema, left untouched
  (`DatabaseNewerError`); creates the file 0600 before SQLite opens it (so `-wal` and `-shm` are
  0600); `autocommit=True` on every connection; WAL with `journal_size_limit` at
  `WAL_SIZE_LIMIT` (4 MiB, D-28); `auto_vacuum = INCREMENTAL`; `MIGRATIONS`
  each in its own `BEGIN IMMEDIATE`, re-reading the version inside it; a writer's switch to WAL
  asked again while SQLite answers it busy, up to the busy timeout (D-32). `write_round(samples) ->
  RoundWritten(inserted, ignored, unstored)` (one transaction, `INSERT OR IGNORE`; a whole-number
  reading past SQLite's INTEGER is stored NULL and named in `unstored`, D-32); `prune(device_id, *,
  before)`; `vacuum()` (incremental to the end); `device_ids()`; `wifi_speakers() ->
  StoredWifiSet(speakers, skipped)`; `record_wifi_set(entries, *, read_at)` (an unanswered speaker
  keeps its status and `read_at`, takes its new name and address; Task 11 adds the `seen_at`
  column and the retirement, D-26, and the `unseen_passes` column, D-33). Every method serve
  calls, and the open, raise the domain's `WifiStoreError(fault=StoreFault.BUSY | FULL | DAMAGED | OTHER)` with
  SQLite's error as its cause (D-16); a connection misused (closed, another thread) stays
  `sqlite3.ProgrammingError`. Ports `SampleSink` and `WifiSetStore` in `application/ports.py`.
- **Probe** (Task 9) `adapters/speaker/wifi_probe.py`: `WifiProbe(speaker_shell, *, tcp_timeout_s,
  ssh_timeout_s, port, monotonic).probe(speaker, *, ts) -> Sample`: a TCP connect to 8090, then the
  ssh call whatever the connect said (a closed port with ssh in is a slow minute); `took_ms` spans
  both. Port `WifiProber`. For `hostkey` the sample's error is the shell's fix sentence, whole
  (Task 12, D-22).
- **Damage at start** (Task 10): `set_aside_if_damaged(path, *, now, busy_timeout_ms)` runs
  `quick_check` on the existing file (never creating it, no checkpoint on close) and moves a damaged
  file with its `-wal` and `-shm` to `watchdog.sqlite.corrupt-<epoch>` (D-17); a busy or missing
  file is no damage. `ServePorts.check_wifi_db` (None while sampling is off) runs under the state
  lock right after the load; the notice is `StoredState.db_corrupt_notice` (`state.json` key
  `db_corrupt_notice`, left out while empty, removed once delivered), carried by `corrupt_state`
  in the database's own words beside the state file's, self-check kind `db-corrupt-not-reported`.
  `install_verdict.NEVER_BLOCKING_KINDS` holds it: shown under `never blocks:` (JSON
  `never_blocking`), never failing an install (D-18). Tests: both files damaged at one start -> two
  notices, each naming its file; the database damaged at the first start after an upgrade with a
  failing notifier -> `install-service` verifies.
- **`/networkInfo` and the set** (Task 11): `parse_network_info(body)`; `NetworkSpeakerReader` (a
  subclass of `HttpSpeakerReader`, built while sampling is on) makes a sixth GET inside the same
  deadline; any failure of it leaves the reading as the five reads made it, with `network=None`.
  `application/wifi_set.py`: `wifi_set_entries(readings, *, listed, exclude) -> JudgedSet(entries,
  notes)`, logging nothing, and `WifiSetRecorder(store, *, tz).record(readings, *, listed, exclude,
  read_at)`, `listed` being the device ids of the service's list (`SiteReading.listed`); a refused
  interface name (`RefusedInterface`, naming its length, never its value, D-4) and an address ssh
  cannot be given (`UnusableAddress`) are notes, warned about once per speaker and local day
  (`DailyCap`, D-33); a listed speaker that did not answer, or whose sixth GET failed, is
  `unanswered`; a speaker the list does not name and that did not answer gives no entry; a
  `WifiStoreError` is a warning at most once a wall-clock hour per fault, never a failed pass. The
  set retires its departed speakers (D-26, D-33): every record counts one missed pass on every row
  and stamps each entry's row `seen_at` with the count back at 0; a row unseen for over
  `SET_RETIRE_AFTER_S` that `SET_RETIRE_AFTER_PASSES` records in a row missed is deleted, and a
  speaker that answered at an address retires at once every other speaker's row at that address; a
  retired speaker's samples stay for retention. Site and station passes record
  the set, rechecks do not (D-21); `run_pass(..., wifi_set=)`, `PassConfig.wifi_exclude`.
- **Sampler** (Task 12, wired in Task 13) `application/sampler.py`: `Sampler(SamplerConfig(interval_s,
  exclude, max_parallel, retention_s, tz), SamplerPorts(open_store, prober, clock, monotonic))` with
  `start(stop)` (a daemon thread named `wifi-sampler`), `alive`, `refused`, `ended_by`, `join(timeout_s)`. The
  round's `ts` is the next grid minute strictly after the wall clock, waited for with
  `stop.wait` (monotonic); a clock stepped back waits again, one stepped forward runs the current
  minute and leaves the skipped ones as gaps. Probes run on one pool of `max_parallel` workers, each
  probe checking the stop before it starts, so a stop waits for the running probes only (D-20,
  amended by D-31); the samples gathered,
  a partial round included, go out in one `write_round`. Whether a round overran is read from its
  duration on `monotonic`, so a wall-clock step forward leaves its minutes as gaps, not as an
  overrun (D-33). Warnings: an overrun episode one at its start and one naming the minutes skipped
  at its end (D-9 c); a collision run (`ignored > 0`) one; each `WifiStoreError` fault one per
  wall-clock hour (a `DAMAGED` file drops rounds until the next start checks it, D-29); a
  `hostkey` one per speaker and local day, naming the fix; a `refused` one per speaker and local
  day, "ssh refused: enable ssh on it or add it to [watchdog.wifi] exclude" (D-34); an unstored
  reading one per speaker, reading and local day (D-32). Retention in the
  first round of each wall-clock hour: `prune` per device id, then `vacuum`. Any other exception is
  logged and the next round runs. The sampler opens its own store on its own thread (a connection
  serves one thread); a newer schema or an old SQLite ends it on purpose (`refused`), with one
  error line.
- **Wiring** (Task 13): with `enabled = false` composition builds no sampler, no `check_wifi_db` and
  no `wifi_set`, so nothing creates or reads `watchdog.sqlite` (D-14). With it on: the sampler
  (`sampler_for`) gets a `WifiProbe` on the SAME `SpeakerShell` the clock setter got, so the
  first-contact lock and its registry are shared; the pass's set store is `PerCallWifiSet` (open,
  write, close per call). `ServeLoop` starts the sampler after the start message on the same stop
  signal, restarts a dead one (not one that ended on purpose) at most once per site pass with an
  error line, and joins it after the stop for at most `ServeConfig.wifi_probe_s` plus
  `SAMPLER_JOIN_MARGIN_S`; `stop_latency_s` is unchanged, since the last wave runs while the pass
  finishes and `probe_s <= pass_deadline_s` is refused otherwise.
- **Memory:** per round one `Sample` per Wi-Fi speaker and at most `max_parallel` probes, each
  holding at most its capped output (64 KiB stdout, 16 KiB stderr) and one copy while it is cut;
  one SQLite connection (2 MB page cache) on the sampler's thread and one on serve's while a pass
  writes the set; on disk the `-wal` is cut back to 4 MiB at each checkpoint restart (D-28); the warning memory holds today's speakers only. Measured (Task 13, D-19): a round
  of 8 speakers flooding 16 MiB each peaks less than `7 x 2 x 80 KiB` above a round of 1; that test
  found `Popen`'s buffered readers (128 KiB per pipe) and `run_bounded` now reads unbuffered.
- **Verification:** real `sqlite3` files in `tmp_path`, a real listening socket and a closed port,
  stand-in `ssh` and `ssh-keygen` programs, the doubles of `adapters/memory`; a battery per task,
  149 arms in all, every one killed by an assertion (see "Build and replay record").

### M3: the daily report (detailed in `2026-12-24-wifi-report-mail.md`)

The tasks, the code and the decisions are in that plan, which follows section 17 of the design for the
HTML mail. Where it departs from the outline below, that plan holds; it names each departure.

- **Domain** `domain/wifi_report.py`: per speaker and local day, a `DayRow` (samples and the day's
  expected count from its real length, lost, slow, no login, `tx_failed` growth summed across
  resets, resets, links), at most 25 `Cell`s by the precedence D, N, C, ?, `.`, `-`, and at most 8
  event lines plus `+N more events` (a span joins hits at most 5 minutes apart). A fold that takes
  samples one at a time in `(device, ts)` order.
- **Blocks** `Table`, `Timeline`, `Legend` in `domain/mail_document.py`; renderers in
  `domain/mail_text.py` (fixed widths, one character per hour) and `adapters/notifiers/html_mail.py`
  (cards, cells about 12 px, contrast 4.5:1 per pair, computed in a test).
- **Message** `MessagePart.WIFI_REPORT` (`wifi_report`: email on, ntfy off, in
  `64-watchdog-messages.toml`); the report rides the next pass message as clock reports do; it is
  owed from `report_at` in `alerts.timezone` until a notifier took it; the delivery record is one new
  `state.json` field (decision 5), compared and marked as clock reports are, left out while empty.
  Subject alone and joined (design 9.2); `NO SAMPLES` when yesterday has none.
  - The report is owed only while `[watchdog.wifi] enabled` is true (D-9). With sampling off no
    report part is owed, `NO SAMPLES` is never sent, and the delivery field is never written, so a
    site that does not sample neither gets a daily mail nor a `state.json` key an older release
    refuses. Test: sampling off, the clock run past `report_at` on three days -> no report part in
    any message and no new key in `state.json`; a mutation arm removing the gate turns it red.
  - An empty delivery record (sampling switched on for the first time, the cut-over): the first pass
    with sampling on sets the record to the latest day whose report is already due, sending nothing,
    so the first report is owed at the next `report_at` (D-9). A non-empty record keeps design 9.1:
    a watchdog down at `report_at` sends on its first pass after starting. Tests: switched on at
    09:00 -> no report that day, one at the next day's `report_at`; switched on at 06:00 -> one at
    07:00 the same day; a record from two days ago -> one report at once.
- **Command** `wifi report [--since DATE] [--days N] [--json]`: a read-only connection, one day at a
  time; exit 0, 1 (no samples), 2 (no database, unreadable, newer schema, bad `--since`), 78; the
  envelope `{ok, command, data, skipped}`; warnings on stderr.
- **Memory:** per speaker one previous sample, one `DayRow`, 25 cells, 9 event lines; the document
  at most S x D x 35 entries. Proof: maximum RSS of a child building the report over 1 and over 14
  days of 8 speakers, within a fixed margin (tracemalloc cannot see SQLite's allocations; D-7).
- **Verification:** golden plain text, HTML parsed with `html.parser`, DST days in a real zone with 23
  and 25 cells, the floor holding the report, CLI exit codes and the envelope, `mail-preview` pages.

### M4: wifi-link and the mask (to be detailed after M3 merges)

- `FindingKind.WIFI_LINK = "wifi-link"`; fix text naming the access point, distance, interference
  and power (decision 2); `counted_in_passes = False`; `thresholds.wifi_link = 20` in
  `63-watchdog-alerting.toml`, refused at load unless below `3600 / sample_interval_s`.
- `LinkWindow` per Wi-Fi speaker from two bounded queries over the last 60 minutes; the rule of
  design 8.2 (more than the threshold lost, and the latest `link_back_samples` minutes not all
  informative and good); coverage of design 8.3 carried in `Observed`; keys dropped without a
  message when sampling is off or the speaker is excluded.
- The mask: `masked(folded, prior)` in `domain/policy.py`, run after `fold`/`confirm` on the keys the
  pass leaves: an `unreachable` key of a masked speaker whose alert this pass made due, and which
  owed no alert before, is put off as `withheld` puts it off (streak and confirm hold kept). Site
  scope: the site finding names only unmasked speakers; when all are masked, the site alert is put
  off; the site cooldown stands (Q5). The routing guard switches the mask off at load, with a
  warning naming the notifier, where a notifier carries `unreachable` but mutes `wifi-link`.
- **Verification:** design 15's domain list, and arms on the `>` of the threshold, clause 2, each
  coverage branch, the mask condition, the site exclusion, the routing guard.

### M5: import, self-check, docs (to be detailed after M4 merges)

- Import once, before the sampler starts: the live file and its rotations, gzip streamed, line by
  line, 1000 rows per transaction, mapped by address to a last-known-good's device id; unmapped and
  torn lines counted; `import_done` makes it once; a failure keeps what was committed and retries
  next start. Memory: one line and one batch; proof at two file sizes.
- `self-check`: schema version, newest sample age, import done. Stale samples (newest older than
  five sample intervals while sampling is on) are information plus a log warning, never a problem
  kind (D-8). Test: sampling on, newest sample six intervals old -> `self-check` passes and names
  the age; a mutation arm raising a problem there turns it red.
- CONFIG.md (a Wi-Fi section), INSTALL.md (running `wifi report` as the service user; cut-over
  steps written generically), README, CHANGELOG entries checked against what each command prints.

## DETAILED: milestone M1 (Tasks 1 to 3)

Run before Task 1, once: `make -C "$WT" test` (it provisions `$WT/.venv`), then
`git -C "$WT" checkout -- pyproject.toml`.

### Task 1: M1 run a command with its output capped and its whole run bounded

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/process.py`
- Test: `tests/test_process_bounded.py` (new)

**Skills:** none

**Interfaces:**
- Consumes: `CommandResult` (`application/install_ports.py`), `child_environment`,
  `NO_ENV_OVERRIDES`, `NOT_FOUND`, `TIMED_OUT` (this module).
- Produces: `OVER_CAP = 125`; `OutputCaps(stdout: int = 65536, stderr: int = 16384)`, frozen;
  `run_bounded(argv: Sequence[str], *, env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
  drop_env_prefixes: Sequence[str] = (), timeout_s: float, caps: OutputCaps = OutputCaps())
  -> CommandResult`, a `TimedCommandRunner`.

**Out of scope** - do NOT touch, though they look related:
- `run_command` in the same module: `install-service` parses `systemctl` output through it, and
  that output is bounded by systemd; changing it moves a release-critical path for no gain.
- `adapters/speaker/ssh_clock.py`: it moves onto the capped runner in Task 3, through the shell.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- `/bin/sh`, `head` or `printf '%01000d'` behave differently on the build host than the tests
  assume (the tests start real programs).

- [ ] **Step 1: Write the failing tests**

The tests drive `run_bounded` with real `#!/bin/sh` children: what a pipe and a process do cannot
be shown by a recording runner.

Create `tests/test_process_bounded.py`:

```python
"""run_bounded: a command's output is kept up to a cap and its run up to a bound, proven on real children.

Every child is a real ``#!/bin/sh`` program in ``tmp_path``: the caps and the bound are about what a
pipe and a process do, which a recording runner cannot show.
"""

from __future__ import annotations

import os
import signal
import time
import tracemalloc
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT, OutputCaps, run_bounded

pytestmark = pytest.mark.os_linux


def _program(tmp_path: Path, body: str, name: str = "child") -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_what_a_command_prints_and_its_exit_code_come_back(tmp_path: Path) -> None:
    child = _program(tmp_path, "echo out; echo err >&2; exit 3")
    result = run_bounded([child], timeout_s=10)
    assert (result.returncode, result.stdout, result.stderr) == (3, "out\n", "err\n")


def test_output_exactly_at_the_cap_is_kept_whole(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01000d' 0")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stdout=1000))
    assert (result.returncode, result.stdout) == (0, "0" * 1000)


def test_one_byte_past_the_stdout_cap_stops_the_command(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01001d' 0")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stdout=1000))
    assert (result.returncode, result.stdout) == (OVER_CAP, "")
    assert result.stderr == f"{child}: output over the cap (stdout, 1000 bytes)"


def test_one_byte_past_the_stderr_cap_stops_the_command(tmp_path: Path) -> None:
    child = _program(tmp_path, "printf '%01001d' 0 >&2")
    result = run_bounded([child], timeout_s=10, caps=OutputCaps(stderr=1000))
    assert result.returncode == OVER_CAP
    assert result.stderr == f"{child}: output over the cap (stderr, 1000 bytes)"


#: 16 MiB, far past either cap: a runner that ignores the caps reads all of it and exits 0, never an
#: endless stream, which such a runner would buffer until the timeout.
FLOOD = "head -c 16777216 /dev/zero"


@pytest.mark.parametrize("redirect", ["", ">&2"], ids=["stdout", "stderr"])
def test_a_flood_of_output_is_stopped_at_the_cap_long_before_the_timeout(tmp_path: Path, redirect: str) -> None:
    child = _program(tmp_path, f"{FLOOD} {redirect}")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=30)
    assert result.returncode == OVER_CAP
    assert time.monotonic() - started < 5


def test_a_command_that_never_answers_is_cut_off_at_the_timeout(tmp_path: Path) -> None:
    child = _program(tmp_path, "exec sleep 60")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=1)
    assert (result.returncode, result.stdout, result.stderr) == (TIMED_OUT, "", f"{child}: no answer within 1 s")
    assert time.monotonic() - started < 10


def test_a_command_that_closes_its_output_and_runs_on_is_cut_off_at_the_timeout(tmp_path: Path) -> None:
    # Both pipes end at once, so only a bounded wait for the exit keeps the bound.
    child = _program(tmp_path, "exec >&- 2>&-\nexec sleep 60")
    started = time.monotonic()
    result = run_bounded([child], timeout_s=1)
    assert result.returncode == TIMED_OUT
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("body", ["exec sleep 60", f"{FLOOD}\nexec sleep 60"], ids=["timeout", "over-cap"])
def test_a_command_that_was_cut_off_is_not_left_running(tmp_path: Path, body: str) -> None:
    pid_file = tmp_path / "pid"
    child = _program(tmp_path, f"echo $$ > {pid_file}\n{body}")
    run_bounded([child], timeout_s=1)
    pid = int(pid_file.read_text(encoding="utf-8"))
    alive = Path(f"/proc/{pid}").exists()
    if alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive


def test_a_missing_program_is_exit_code_127(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    result = run_bounded([missing], timeout_s=5)
    assert (result.returncode, result.stderr) == (NOT_FOUND, f"{missing}: command not found")


def test_a_program_that_cannot_be_started_raises_as_run_command_does(tmp_path: Path) -> None:
    path = tmp_path / "child"
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o644)
    with pytest.raises(PermissionError):
        run_bounded([str(path)], timeout_s=5)


def test_the_command_keeps_this_process_environment_and_gets_the_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STW_BOUNDED_KEPT", "kept")
    child = _program(tmp_path, 'echo "$STW_BOUNDED_KEPT $STW_BOUNDED_SET"')
    result = run_bounded([child], env_overrides={"STW_BOUNDED_SET": "set"}, timeout_s=10)
    assert result.stdout == "kept set\n"


def _peak(argv: list[str], *, returncode: int) -> int:
    tracemalloc.start()
    try:
        result = run_bounded(argv, timeout_s=30)
        assert result.returncode == returncode
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_memory_stays_at_the_cap_whatever_the_command_prints(tmp_path: Path) -> None:
    # A quiet command measures what starting a child costs; 1 MiB and 64 MiB of output both stop
    # at the cap, so neither adds more than the cap to it, nor differs from the other.
    quiet = _peak([_program(tmp_path, "echo hi", "quiet")], returncode=0)
    small = _peak([_program(tmp_path, "head -c 1048576 /dev/zero", "small")], returncode=OVER_CAP)
    large = _peak([_program(tmp_path, "head -c 67108864 /dev/zero", "large")], returncode=OVER_CAP)
    cap = OutputCaps().stdout
    assert large - quiet < 2 * cap
    assert abs(large - small) < cap // 2
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_process_bounded.py -q -p no:cacheprovider`
Expected: a collection error, `ImportError: cannot import name 'OVER_CAP'`. The assertion-level RED
of each behaviour is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Patch `src/soundtouch_watchdog/adapters/process.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/process.py b/src/soundtouch_watchdog/adapters/process.py
index 879aac9..b5653df 100644
--- a/src/soundtouch_watchdog/adapters/process.py
+++ b/src/soundtouch_watchdog/adapters/process.py
@@ -1,7 +1,8 @@
 """Run one command argv-only, never by a shell, bounded in time, and say what it did.

 The one place the watchdog starts a process: ``install-service`` runs ``systemctl`` and
-``systemd-run`` through it, and the clock repair ``ip route`` and ``ssh``. It also writes the
+``systemd-run`` through :func:`run_command`, and the clock repair ``ip route`` and ``ssh``
+through :func:`run_bounded`, which also caps what a command may print. It also writes the
 command line a person is told to paste (:func:`pasteable_command`), in POSIX shell quoting.

 A command always runs in this process's environment (:func:`child_environment`): a caller names
@@ -13,12 +14,15 @@ lose them silently, so no caller can hand one over.
 from __future__ import annotations

 import os
+import selectors
 import shlex

 # One command runner (run_command) needs it: systemctl, systemd-run, ip and ssh are commands, run argv-only.
 import subprocess  # nosec B404
+import time
+from dataclasses import dataclass
 from types import MappingProxyType
-from typing import TYPE_CHECKING, Protocol
+from typing import IO, TYPE_CHECKING, Protocol

 from soundtouch_watchdog.application.install_ports import CommandResult

@@ -28,10 +32,13 @@ if TYPE_CHECKING:
 __all__ = [
     "NOT_FOUND",
     "NO_ENV_OVERRIDES",
+    "OVER_CAP",
     "TIMED_OUT",
+    "OutputCaps",
     "TimedCommandRunner",
     "child_environment",
     "pasteable_command",
+    "run_bounded",
     "run_command",
 ]

@@ -39,8 +46,26 @@ __all__ = [
 NOT_FOUND = 127
 #: The exit code reported for a command that ran past its ``timeout_s`` (as timeout(1)).
 TIMED_OUT = 124
+#: The exit code reported for a command :func:`run_bounded` stopped because it printed past a cap.
+OVER_CAP = 125
 #: The ``env_overrides`` of a command that runs in this process's environment unchanged.
 NO_ENV_OVERRIDES: Mapping[str, str] = MappingProxyType({})
+# One read from a pipe: small against both caps, so a stream stops within one read of its cap.
+_CHUNK = 4096
+
+
+@dataclass(frozen=True, slots=True)
+class OutputCaps:
+    """The most bytes :func:`run_bounded` keeps of a command's output; one byte more stops the command.
+
+    Attributes:
+        stdout: The cap on stdout. The default leaves room for any honest answer: a speaker's
+            ``iw`` answer for one station is about 1 KB.
+        stderr: The cap on stderr. ssh's warnings and the remote side's error are a few lines.
+    """
+
+    stdout: int = 64 * 1024
+    stderr: int = 16 * 1024


 class TimedCommandRunner(Protocol):
@@ -142,3 +167,123 @@ def run_command(
     except subprocess.TimeoutExpired:
         return CommandResult(returncode=TIMED_OUT, stderr=f"{argv[0]}: no answer within {timeout_s:g} s")
     return CommandResult(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)
+
+
+def run_bounded(
+    argv: Sequence[str],
+    *,
+    env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
+    drop_env_prefixes: Sequence[str] = (),
+    timeout_s: float,
+    caps: OutputCaps = OutputCaps(),
+) -> CommandResult:
+    """Run ``argv`` as :func:`run_command` does, keeping at most ``caps`` bytes of each output stream.
+
+    A command that prints past either cap is killed at once, so a speaker flooding its answer costs
+    no more memory than the caps, and ``timeout_s`` bounds the whole run: a command that closes its
+    output and keeps running is killed at the bound too.
+
+    Args:
+        argv: The command and its arguments.
+        env_overrides: Variables to set or replace for the command.
+        drop_env_prefixes: Name prefixes of variables the command must not see.
+        timeout_s: How long it may run, its output read included.
+        caps: The most bytes of stdout and of stderr kept; one more stops the command.
+
+    Returns:
+        Its exit code and output; 127 when it could not be found, 124 when it ran too long, 125
+        when it printed past a cap. The last two carry only a line naming the bound on stderr.
+
+    Raises:
+        OSError: The program exists but cannot be started (no execute bit, a directory, no ``#!``
+            line), as :func:`run_command` raises it.
+    """
+    try:
+        # The same argv-only call as run_command's; each caller validates its words.
+        child = subprocess.Popen(  # noqa: S603  # nosec B603
+            list(argv),
+            stdin=subprocess.DEVNULL,
+            stdout=subprocess.PIPE,
+            stderr=subprocess.PIPE,
+            env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
+        )
+    except FileNotFoundError:
+        return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found")
+    deadline = time.monotonic() + timeout_s
+    try:
+        drained = _drain(_pipe(child.stdout), _pipe(child.stderr), caps=caps, deadline=deadline)
+        exited = None if drained.stopped else _exit_code(child, deadline=deadline)
+    finally:
+        _end(child)
+    if drained.over:
+        return CommandResult(returncode=OVER_CAP, stderr=f"{argv[0]}: output over the cap ({drained.over})")
+    if exited is None:
+        return CommandResult(returncode=TIMED_OUT, stderr=f"{argv[0]}: no answer within {timeout_s:g} s")
+    return CommandResult(returncode=exited, stdout=_text(drained.stdout), stderr=_text(drained.stderr))
+
+
+@dataclass(frozen=True, slots=True)
+class _Drained:
+    stdout: bytes
+    stderr: bytes
+    # True when the reading stopped before both streams ended: past a cap, or at the deadline.
+    stopped: bool
+    # Which cap was passed, as the refusal names it; empty when none was.
+    over: str = ""
+
+
+def _drain(stdout: IO[bytes], stderr: IO[bytes], *, caps: OutputCaps, deadline: float) -> _Drained:
+    # Both streams are read together: a command that fills one pipe while this waits on the other
+    # would block for ever (the deadlock subprocess.run avoids the same way).
+    streams = {stdout.fileno(): ("stdout", caps.stdout), stderr.fileno(): ("stderr", caps.stderr)}
+    kept = {fd: bytearray() for fd in streams}
+
+    def drained(*, stopped: bool, over: str = "") -> _Drained:
+        return _Drained(bytes(kept[stdout.fileno()]), bytes(kept[stderr.fileno()]), stopped=stopped, over=over)
+
+    with selectors.DefaultSelector() as selector:
+        for fd in streams:
+            selector.register(fd, selectors.EVENT_READ)
+        while selector.get_map():
+            left = deadline - time.monotonic()
+            if left <= 0:
+                return drained(stopped=True)
+            for key, _events in selector.select(left):
+                chunk = os.read(key.fd, _CHUNK)
+                name, cap = streams[key.fd]
+                if not chunk:
+                    selector.unregister(key.fd)
+                elif len(kept[key.fd]) + len(chunk) > cap:
+                    return drained(stopped=True, over=f"{name}, {cap} bytes")
+                else:
+                    kept[key.fd] += chunk
+    return drained(stopped=False)
+
+
+def _pipe(stream: IO[bytes] | None) -> IO[bytes]:
+    if stream is None:
+        # Popen was asked for a pipe on this stream; without one there is nothing to read or bound.
+        raise RuntimeError("the command was started without the pipe it was asked for")
+    return stream
+
+
+def _exit_code(child: subprocess.Popen[bytes], *, deadline: float) -> int | None:
+    # Both streams ended, but a command may close them and keep running: the wait is bounded too.
+    try:
+        return child.wait(timeout=max(0.0, deadline - time.monotonic()))
+    except subprocess.TimeoutExpired:
+        return None
+
+
+def _end(child: subprocess.Popen[bytes]) -> None:
+    if child.poll() is None:
+        # SIGKILL cannot be caught, so the wait after it returns once the kernel has reaped it.
+        child.kill()
+        child.wait()
+    for stream in (child.stdout, child.stderr):
+        if stream is not None:
+            stream.close()
+
+
+def _text(raw: bytes) -> str:
+    return raw.decode("utf-8", errors="replace")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_process_bounded.py -q -p no:cacheprovider`
Expected: `14 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t1.json`:

```json
{
 "tests": [
  "tests/test_process_bounded.py"
 ],
 "arms": [
  {
   "label": "cap-boundary->=",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "elif len(kept[key.fd]) + len(chunk) > cap:",
   "new": "elif len(kept[key.fd]) + len(chunk) >= cap:"
  },
  {
   "label": "no-cap",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "elif len(kept[key.fd]) + len(chunk) > cap:",
   "new": "elif False:"
  },
  {
   "label": "stderr-uses-stdout-cap",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "(\"stderr\", caps.stderr)",
   "new": "(\"stderr\", caps.stdout)"
  },
  {
   "label": "unbounded-exit-wait",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "return child.wait(timeout=max(0.0, deadline - time.monotonic()))",
   "new": "return child.wait()"
  },
  {
   "label": "no-kill",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "    if child.poll() is None:\n        # SIGKILL",
   "new": "    if False:\n        # SIGKILL"
  },
  {
   "label": "no-deadline-in-read",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "            if left <= 0:\n                return drained(stopped=True)",
   "new": "            if left <= 0:\n                left = 0.05"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t1.json" --timeout 200 --log-dir "$SCR/arms-t1"`
Expected: `baseline: GREEN`, six `KILLED` lines (`cap-boundary->=` by
`test_output_exactly_at_the_cap_is_kept_whole`, `no-cap`, `stderr-uses-stdout-cap`,
`unbounded-exit-wait`, `no-kill`, `no-deadline-in-read`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`
Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t1.txt` holding the one line
`feat(process): run_bounded caps a command's output and its whole run (31 Task 1)`, then in its own
call: `git -C "$WT" add src/soundtouch_watchdog/adapters/process.py tests/test_process_bounded.py && git -C "$WT" commit -F "$SCR/msg-t1.txt"`.

### Task 2: M1 the ssh login moves to [watchdog.ssh]; the old clock keys are refused

**Files:**
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Create: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml`
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`
- Modify: `src/soundtouch_watchdog/composition/__init__.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/self_check.py`
- Modify: `src/soundtouch_watchdog/application/self_check.py`
- Modify: `CONFIG.md`, `CHANGELOG.md`
- Test: `tests/test_repair_settings.py`, `tests/test_cli_check.py`, `tests/test_ssh_clock.py`,
  `tests/test_clock_repair_pass.py`, `tests/test_watchdog_settings.py`,
  `tests/test_deployed_companions.py`, `tests/test_cli_self_check.py`

**Skills:** none

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: `SshSettings(user: str = "root", binary: str = "ssh")`, frozen, `extra="forbid"`, in
  `adapters/config/watchdog.py` and its `__all__`; `WatchdogSettings.ssh: SshSettings`;
  `SshClockSetter(settings: ClockRepairSettings, *, ssh: SshSettings, state_dir: Path,
  run: TimedCommandRunner = run_command)`; `clock_setter_for(settings: WatchdogSettings, /, *,
  state_dir: Path) -> ClockSetter | None`; `MakeClockSetter.__call__(self, settings:
  WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None`.

**Out of scope** - do NOT touch, though they look related:
- `tests/fixtures/former_companions/*.toml`: records of what earlier releases deployed; they still
  name `ssh_user` and must, since the removal logic hashes them.
- `FORMER_COMPANIONS` in `adapters/config/deploy.py`: `66-watchdog-repair.toml` is still shipped,
  so no former form is owed for it.
- The CHANGELOG entries of earlier releases that name `ssh_user`: history.
- `ssh_timeout_s`: it stays in `[watchdog.repair.clock]` (design 5.2: each user of ssh keeps its own).

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- any other module still reads `repair.clock.ssh_user` or `ssh_binary` after Step 3
  (`grep -rnw --include='*.py' --include='*.toml' 'ssh_user\|ssh_binary' "$WT/src"` must print
  exactly three lines: `_MOVED_TO_SSH` and the refusal's docstring in `adapters/config/watchdog.py`,
  and the comment in `68-watchdog-reachability.toml`).

- [ ] **Step 1: Write the failing tests**

The refusal is driven through the real loader (`load_watchdog_settings`) and through the real CLI
(`check --json`, exit 78), as the `start_message` precedent is. The login is proven to reach ssh
with a real stand-in program that writes down its words.

Patch `tests/test_cli_check.py`, `tests/test_cli_self_check.py`, `tests/test_clock_repair_pass.py`, `tests/test_deployed_companions.py`, `tests/test_repair_settings.py`, `tests/test_ssh_clock.py`, `tests/test_watchdog_settings.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_cli_check.py b/tests/test_cli_check.py
index 9ed7c48..591547c 100644
--- a/tests/test_cli_check.py
+++ b/tests/test_cli_check.py
@@ -158,6 +158,16 @@ def test_the_old_start_message_key_is_a_config_error_naming_where_it_moved(
     assert "set start in [watchdog.messages.email]" in envelope["error"]["problems"][0]["message"]


+def test_an_ssh_key_left_in_the_clock_repair_table_is_a_config_error_naming_where_it_moved(
+    cli_runner: CliRunner, home_site: FakeSite
+) -> None:
+    data = {"watchdog": {"service_url": "http://192.0.2.10:8000", "repair": {"clock": {"ssh_user": "root"}}}}
+    result = cli_runner.invoke(cli_mod.cli, ["check", "--json"], obj=_factory(home_site, data))
+    assert result.exit_code == 78
+    envelope = pydantic_core.from_json(result.stdout)
+    assert "ssh_user has moved: set user in [watchdog.ssh] instead" in envelope["error"]["problems"][0]["message"]
+
+
 def test_an_unreadable_device_key_alerts_and_still_reads_the_other_speaker(
     cli_runner: CliRunner, home_site: FakeSite
 ) -> None:
diff --git a/tests/test_cli_self_check.py b/tests/test_cli_self_check.py
index 0e473ea..84ba7f0 100644
--- a/tests/test_cli_self_check.py
+++ b/tests/test_cli_self_check.py
@@ -883,7 +883,8 @@ def test_a_live_clock_repair_whose_ssh_this_user_does_not_find_is_a_problem(

 def test_a_live_clock_repair_whose_configured_ssh_is_found_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
     # Only the configured program is found: looking up any other name would report it missing.
-    data = _clock_data(tmp_path, clock={"ssh_binary": _SSH})
+    data = _clock_data(tmp_path)
+    data["watchdog"]["ssh"] = {"binary": _SSH}
     _saved(data)
     result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {_SSH: _SSH}))
     assert result.exit_code == 0, result.output
diff --git a/tests/test_clock_repair_pass.py b/tests/test_clock_repair_pass.py
index 7a6c2ea..7006b52 100644
--- a/tests/test_clock_repair_pass.py
+++ b/tests/test_clock_repair_pass.py
@@ -22,6 +22,7 @@ from soundtouch_watchdog.adapters.config.watchdog import (
     Intervals,
     MessagesSettings,
     RepairSettings,
+    SshSettings,
     StateSettings,
     Thresholds,
     WatchdogSettings,
@@ -672,11 +673,24 @@ def test_composition_builds_the_ssh_setter_only_for_a_live_clock_repair(
     tmp_path: Path, enabled: bool, dry_run: bool, kinds: tuple[FindingKind, ...], builds: bool
 ) -> None:
     settings = _settings(tmp_path, enabled=enabled, dry_run=dry_run, kinds=kinds)
-    setter = clock_setter_for(settings.repair, state_dir=tmp_path)
+    setter = clock_setter_for(settings, state_dir=tmp_path)
     assert isinstance(setter, SshClockSetter) is builds
     assert (setter is None) is not builds


+def test_composition_hands_the_configured_ssh_login_to_the_clock_setter(tmp_path: Path) -> None:
+    # A real stand-in ssh writes down the words it was started with: the login is read where ssh gets it.
+    words = tmp_path / "words"
+    stand_in = tmp_path / "ssh"
+    stand_in.write_text(f'#!/bin/sh\necho "$@" > {words}\n', encoding="utf-8")
+    stand_in.chmod(0o755)
+    settings = _settings(tmp_path).model_copy(update={"ssh": SshSettings(user="admin", binary=str(stand_in))})
+    setter = clock_setter_for(settings, state_dir=tmp_path)
+    assert setter is not None
+    assert setter.set_from("192.0.2.11", "192.0.2.1").ok
+    assert words.read_text(encoding="utf-8").endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")
+
+
 # --- a report owed holds the speaker back (owner's decision, rank 29 task 7) -------------------------


@@ -873,7 +887,7 @@ def test_a_changed_host_key_keeps_its_fix_whole_in_the_report(home_site: FakeSit
     setter = HostKeyChangedSetter(
         source_list=sources,
         returncodes=dict.fromkeys(sources, 255),
-        real=SshClockSetter(ClockRepairSettings(), state_dir=state_dir, run=ssh),
+        real=SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=ssh),
     )
     served = _serve(rig, setter, passes=1)
     [report] = [m.body for m in served.ntfy.sent if "Clock repairs:" in m.body]
@@ -956,7 +970,7 @@ def test_a_changed_host_key_s_fix_is_whole_in_the_report_at_eleven_long_sources(
         returncodes=dict.fromkeys(sources, 255),
         call_budget_s=7.0,
         tick=(lambda: rig.monotonic.advance(7.0)) if budget_stop else None,
-        real=SshClockSetter(ClockRepairSettings(), state_dir=state_dir, run=ssh),
+        real=SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=ssh),
         timeouts=timeouts,
     )
     with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
diff --git a/tests/test_deployed_companions.py b/tests/test_deployed_companions.py
index 9507dc7..89632cd 100644
--- a/tests/test_deployed_companions.py
+++ b/tests/test_deployed_companions.py
@@ -66,6 +66,7 @@ def test_the_shipped_companions_are_found() -> None:
         "65-watchdog-notifiers.toml",
         "66-watchdog-repair.toml",
         "67-watchdog-service-manager.toml",
+        "68-watchdog-reachability.toml",
         "90-logging.toml",
     ]

diff --git a/tests/test_repair_settings.py b/tests/test_repair_settings.py
index cea4361..a3eb4fc 100644
--- a/tests/test_repair_settings.py
+++ b/tests/test_repair_settings.py
@@ -339,8 +339,9 @@ def test_the_pass_deadline_still_binds_a_clock_only_repair() -> None:


 def test_the_clock_repair_defaults_set_no_ntp_server_and_reach_the_speaker_as_root_over_ssh() -> None:
-    clock = WatchdogSettings().repair.clock
-    assert (clock.ntp_servers, clock.ssh_timeout_s, clock.ssh_user, clock.ssh_binary) == ((), 30, "root", "ssh")
+    settings = WatchdogSettings()
+    assert (settings.repair.clock.ntp_servers, settings.repair.clock.ssh_timeout_s) == ((), 30)
+    assert (settings.ssh.user, settings.ssh.binary) == ("root", "ssh")


 def test_ntp_servers_written_as_addresses_or_host_names_load() -> None:
@@ -363,11 +364,31 @@ def test_an_ntp_server_that_could_inject_into_the_remote_command_is_refused(entr

 @pytest.mark.parametrize("user", ["-oProxyCommand=reboot", "root;reboot", "root user", ""], ids=repr)
 def test_an_ssh_user_that_could_inject_into_the_ssh_command_is_refused(user: str) -> None:
-    problems = _problems({"clock": {"ssh_user": user}})
-    assert "repair.clock.ssh_user" in problems
+    problems = _problems({}, ssh={"user": user})
+    assert "ssh.user" in problems
     assert "must be a user name of letters, digits, '.' and '-'" in problems


+@pytest.mark.parametrize(
+    ("old", "new"), [("ssh_user", "user"), ("ssh_binary", "binary")], ids=["ssh_user", "ssh_binary"]
+)
+def test_an_ssh_key_left_in_the_clock_repair_table_is_refused_naming_where_it_went(old: str, new: str) -> None:
+    problems = _problems({"clock": {old: "root"}})
+    assert "repair.clock" in problems
+    assert f"{old} has moved: set {new} in [watchdog.ssh] instead" in problems
+
+
+def test_both_ssh_keys_left_in_the_clock_repair_table_are_named_in_one_refusal() -> None:
+    problems = _problems({"clock": {"ssh_user": "root", "ssh_binary": "ssh"}})
+    assert "ssh_user has moved: set user in [watchdog.ssh] instead" in problems
+    assert "ssh_binary has moved: set binary in [watchdog.ssh] instead" in problems
+
+
+def test_the_ssh_login_is_read_from_its_own_table() -> None:
+    ssh = _settings({}, ssh={"user": "admin", "binary": "/usr/bin/ssh"}).ssh
+    assert (ssh.user, ssh.binary) == ("admin", "/usr/bin/ssh")
+
+
 @pytest.mark.parametrize("timeout", [4, 121], ids=["below-5", "above-120"])
 def test_an_ssh_timeout_outside_5_to_120_is_refused_by_its_key(timeout: int) -> None:
     assert "repair.clock.ssh_timeout_s" in _problems({"clock": {"ssh_timeout_s": timeout}})
diff --git a/tests/test_ssh_clock.py b/tests/test_ssh_clock.py
index 3c10feb..51f6536 100644
--- a/tests/test_ssh_clock.py
+++ b/tests/test_ssh_clock.py
@@ -16,7 +16,7 @@ from typing import TYPE_CHECKING
 import httpx2
 import pytest

-from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, Timeouts
+from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings, Timeouts
 from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
 from soundtouch_watchdog.adapters.process import NOT_FOUND, TIMED_OUT
 from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
@@ -39,8 +39,14 @@ ROUTE = "default via 192.0.2.1 dev eth0 proto dhcp src 192.0.2.50 metric 100\n"
 CANNOT_EXECUTE = 126


-def _setter(tmp_path: Path, commands: RecordingCommands, settings: ClockRepairSettings | None = None) -> SshClockSetter:
-    return SshClockSetter(settings or ClockRepairSettings(), state_dir=tmp_path, run=commands)
+def _setter(
+    tmp_path: Path,
+    commands: RecordingCommands,
+    settings: ClockRepairSettings | None = None,
+    *,
+    ssh: SshSettings | None = None,
+) -> SshClockSetter:
+    return SshClockSetter(settings or ClockRepairSettings(), ssh=ssh or SshSettings(), state_dir=tmp_path, run=commands)


 def _ssh_calls(commands: RecordingCommands) -> list[tuple[str, ...]]:
@@ -84,8 +90,8 @@ def test_the_ssh_command_line_is_exactly_the_hardened_one(tmp_path: Path) -> Non

 def test_the_ssh_call_is_bounded_by_the_configured_timeout_and_uses_the_configured_user(tmp_path: Path) -> None:
     commands = RecordingCommands()
-    settings = ClockRepairSettings(ssh_timeout_s=17, ssh_user="admin", ssh_binary="/opt/ssh")
-    setter = _setter(tmp_path, commands, settings)
+    settings = ClockRepairSettings(ssh_timeout_s=17)
+    setter = _setter(tmp_path, commands, settings, ssh=SshSettings(user="admin", binary="/opt/ssh"))
     setter.set_from("192.0.2.11", "pool.ntp.org")
     (call,) = commands.calls
     assert call.timeout_s == 17
@@ -214,7 +220,7 @@ def test_a_state_directory_ssh_would_read_differently_is_refused(tmp_path: Path,
     state_dir = tmp_path / spelling
     assert what in known_hosts_problem(state_dir)
     with pytest.raises(ValueError, match="UserKnownHostsFile"):
-        SshClockSetter(ClockRepairSettings(), state_dir=state_dir, run=RecordingCommands())
+        SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=RecordingCommands())


 @pytest.mark.parametrize("spelling", ["plain", "a b", "a$b", "a~b", "a'b", "a\\b"], ids=repr)
@@ -234,9 +240,10 @@ def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
     stand_in = tmp_path / "ssh"
     stand_in.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
     stand_in.chmod(0o755)
-    settings = ClockRepairSettings.model_construct(ssh_binary=str(stand_in), ssh_timeout_s=1)
+    settings = ClockRepairSettings.model_construct(ssh_timeout_s=1)
     started = time.monotonic()
-    attempt = SshClockSetter(settings, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    ssh = SshSettings(binary=str(stand_in))
+    attempt = SshClockSetter(settings, ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
     assert attempt.returncode == TIMED_OUT
     assert time.monotonic() - started < 10

@@ -273,8 +280,8 @@ def test_an_ssh_binary_that_cannot_be_started_is_a_failed_attempt(
     tmp_path: Path, make: Callable[[Path], Path], code: int
 ) -> None:
     stand_in = make(tmp_path / "ssh")
-    settings = ClockRepairSettings(ssh_binary=str(stand_in))
-    attempt = SshClockSetter(settings, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    ssh = SshSettings(binary=str(stand_in))
+    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
     assert (attempt.source, attempt.returncode, attempt.ok) == ("192.0.2.1", CANNOT_EXECUTE, False)
     assert attempt.detail == f"{stand_in}: cannot be started: {os.strerror(code)}"

@@ -282,8 +289,8 @@ def test_an_ssh_binary_that_cannot_be_started_is_a_failed_attempt(
 def test_the_detail_of_an_unstartable_ssh_stays_one_bounded_line(tmp_path: Path) -> None:
     stand_in = _a_directory(tmp_path / ("d" * 120))
     stand_in = _a_directory(stand_in / ("e" * 120))
-    settings = ClockRepairSettings(ssh_binary=str(stand_in))
-    attempt = SshClockSetter(settings, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    ssh = SshSettings(binary=str(stand_in))
+    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
     assert attempt.returncode == CANNOT_EXECUTE
     assert len(attempt.detail) <= 200
     assert "\n" not in attempt.detail
@@ -341,7 +348,7 @@ def test_an_ip_on_the_path_that_cannot_be_started_is_no_gateway(
     # The only ip on PATH is unusable, so execvp reports this errno rather than a missing file.
     monkeypatch.setenv("PATH", str(bin_dir))
     settings = ClockRepairSettings(ntp_servers=("192.0.2.5",))
-    assert SshClockSetter(settings, state_dir=tmp_path).sources() == ("192.0.2.5", "pool.ntp.org")
+    assert SshClockSetter(settings, ssh=SshSettings(), state_dir=tmp_path).sources() == ("192.0.2.5", "pool.ntp.org")


 def test_the_fallback_server_follows_the_settings_and_empty_means_none(tmp_path: Path) -> None:
diff --git a/tests/test_watchdog_settings.py b/tests/test_watchdog_settings.py
index 6365ef2..49b7d80 100644
--- a/tests/test_watchdog_settings.py
+++ b/tests/test_watchdog_settings.py
@@ -49,6 +49,7 @@ COMPANIONS_DIR = (
 )
 REPAIR_FILE = COMPANIONS_DIR / "66-watchdog-repair.toml"
 MESSAGES_FILE = COMPANIONS_DIR / "64-watchdog-messages.toml"
+REACHABILITY_FILE = COMPANIONS_DIR / "68-watchdog-reachability.toml"

 #: Each shipped watchdog companion and the tables that hold a value in it: one file per group, and
 #: every table in exactly one file, so the owner finds a setting by its group.
@@ -67,6 +68,7 @@ SHIPPED_GROUPS: dict[str, set[str]] = {
         "watchdog.repair.wedged",
     },
     "67-watchdog-service-manager.toml": {"watchdog.service_manager"},
+    "68-watchdog-reachability.toml": {"watchdog.ssh"},
 }


@@ -196,12 +198,15 @@ def test_the_shipped_defaults_file_carries_the_clock_repair_table_with_the_model
             "ntp_servers": [],
             "fallback_server": "pool.ntp.org",
             "ssh_timeout_s": 30,
-            "ssh_user": "root",
-            "ssh_binary": "ssh",
         }
     )


+def test_the_shipped_defaults_file_carries_the_ssh_table_with_the_models_defaults() -> None:
+    shipped = tomllib.loads(REACHABILITY_FILE.read_text(encoding="utf-8"))["watchdog"]["ssh"]
+    assert shipped == _flat(WatchdogSettings().ssh.model_dump()) == {"user": "root", "binary": "ssh"}
+
+
 def test_a_fallback_server_a_shell_could_read_as_more_is_refused() -> None:
     assert "repair.clock.fallback_server" in _problems(repair={"clock": {"fallback_server": "a;b"}})

```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_repair_settings.py tests/test_cli_check.py -k ssh -q -p no:cacheprovider`
Expected: `10 failed, 6 passed`: the old keys load (`DID NOT RAISE ValidationError`), the
`[watchdog.ssh]` table is refused as an extra input, and the CLI exits 0 instead of 78. The other
test files in Step 1 fail at collection (`SshSettings` does not exist yet).

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`:

```toml
# ==============================================================================
# Watchdog reachability - how the watchdog logs in to a speaker over ssh
# ==============================================================================
#
# Environment variables and .env keys are named as in 60-watchdog-site.toml, e.g.
#   SOUNDTOUCH_WATCHDOG___WATCHDOG__SSH__USER=root
#
[watchdog.ssh]
# Every ssh the watchdog runs logs in as this table says: today the clock repair's
# ([watchdog.repair.clock]). A configuration that still sets ssh_user or ssh_binary in
# [watchdog.repair.clock] is refused (exit 78) with a message naming the key here.

# Purpose: The user ssh logs in to a speaker as
# Type: string of letters, digits, '.' and '-', not starting with '-'
user = "root"

# Purpose: The ssh client program, a name found on PATH or an absolute path
# Type: string
binary = "ssh"
```

Patch `src/soundtouch_watchdog/adapters/cli/commands/self_check.py`, `src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml`, `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`, `src/soundtouch_watchdog/application/ports.py`, `src/soundtouch_watchdog/application/self_check.py`, `src/soundtouch_watchdog/composition/__init__.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/commands/self_check.py b/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
index be2795f..41ad907 100644
--- a/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
+++ b/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
@@ -134,7 +134,7 @@ def cli_self_check(ctx: click.Context, *, speakers: int, streams: int, as_json:
         sends_nothing=routing.sends_nothing,
         sends_nothing_message=SENDS_NOTHING,
         # The rule that builds serve's clock setter (composition.clock_setter_for): ssh only then.
-        clock_ssh=settings.repair.clock.ssh_binary if settings.repair.sets_clocks else None,
+        clock_ssh=settings.ssh.binary if settings.repair.sets_clocks else None,
         repair_modes=settings.repair.repair_modes,
         account_ending_chars=settings.alerts.account_ending_chars,
         latch_words=latch_words(settings.repair.kinds),
diff --git a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml
index 6232655..bbf7b88 100644
--- a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml
+++ b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/66-watchdog-repair.toml
@@ -173,7 +173,8 @@ settle_s = 5
 # A clock-reset repair: the watchdog logs in to the speaker over ssh and has its ntpd set the clock
 # once. Repair acts on it only when [watchdog.repair] kinds lists "clock-reset". A site replacing
 # the old soundtouch-clock keeper sets clock_tolerance_s = 60 in [watchdog], which matches that
-# keeper; the default 3600 reports only a clock far off.
+# keeper; the default 3600 reports only a clock far off. The ssh user and client program are set
+# in [watchdog.ssh] (68-watchdog-reachability.toml).

 # Purpose: Hold the clock repair dry even while [watchdog.repair] dry_run is false; false (the
 #          default) lets the master switch alone make it live
@@ -196,11 +197,3 @@ fallback_server = "pool.ntp.org"
 # Purpose: The longest one ssh call to a speaker may take, in seconds, one call per server tried
 # Type: integer, 5..120
 ssh_timeout_s = 30
-
-# Purpose: The user ssh logs in to the speaker as
-# Type: string of letters, digits, '.' and '-', not starting with '-'
-ssh_user = "root"
-
-# Purpose: The ssh client program, a name found on PATH or an absolute path
-# Type: string
-ssh_binary = "ssh"
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index 91be6d8..415db51 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -16,6 +16,7 @@ from dataclasses import dataclass
 from ipaddress import IPv4Address, IPv6Address, ip_address
 from itertools import pairwise
 from pathlib import Path
+from types import MappingProxyType
 from typing import TYPE_CHECKING, Any, cast
 from urllib.parse import urlsplit
 from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
@@ -87,6 +88,7 @@ __all__ = [
     "ServiceManagerSettings",
     "SettingsTryAgainError",
     "ShortRepairSettings",
+    "SshSettings",
     "StateSettings",
     "Thresholds",
     "Timeouts",
@@ -505,11 +507,46 @@ class NtfySettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=
         return bool(self.topic)


+#: The keys ``[watchdog.ssh]`` took over from ``[watchdog.repair.clock]``, with their new names.
+_MOVED_TO_SSH = MappingProxyType({"ssh_user": "user", "ssh_binary": "binary"})
+
+
+def _moved_to_ssh(data: object) -> list[str]:
+    if not isinstance(data, dict):
+        return []
+    keys = cast("dict[str, object]", data)
+    return [
+        f"{old} has moved: set {new} in [watchdog.ssh] instead" for old, new in _MOVED_TO_SSH.items() if old in keys
+    ]
+
+
+class SshSettings(BaseModel, frozen=True, extra="forbid"):
+    """How the watchdog logs in to a speaker over ssh: as which user, with which client program.
+
+    Every ssh the watchdog runs reads these, so they have one home. ``user`` reaches ssh's command
+    line as ``user@address``, so it must be a plain user name: letters, digits, '.' and '-', never
+    a leading '-' (ssh would read it as an option). ``binary`` is a program name found on ``PATH``,
+    or an absolute path; ``self-check`` looks it up while something that runs ssh is live.
+    """
+
+    user: str = "root"
+    binary: str = "ssh"
+
+    @field_validator("user")
+    @classmethod
+    def _plain_user_name(cls, value: str) -> str:
+        if not _SHELL_SAFE_NAME.fullmatch(value):
+            raise ValueError(
+                "must be a user name of letters, digits, '.' and '-', not starting with '-': it is passed to ssh"
+            )
+        return value
+
+
 class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
-    """How a ``clock-reset`` repair reaches a speaker: ntpd over ssh, as the speaker's root.
+    """How a ``clock-reset`` repair reaches a speaker: ntpd over ssh, as ``[watchdog.ssh]`` logs in.

-    ``ntp_servers`` and ``ssh_user`` end up in a command line on the speaker, so each must be an IP
-    address (no IPv6 zone, whose text is free) or a plain host name; nothing else reaches a shell.
+    ``ntp_servers`` and ``fallback_server`` end up in a command line on the speaker, so each must be
+    an IP address (no IPv6 zone, whose text is free) or a plain host name; nothing else reaches a shell.
     The servers are tried first, in order, before this host's default gateway and
     ``fallback_server``. ``fallback_server`` is checked like them; empty means no last source, which
     needs at least one entry in ``ntp_servers``: the gateway is looked up at repair time and may be
@@ -518,6 +555,9 @@ class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
     ``dry_run`` holds the clock repair dry even while ``[watchdog.repair] dry_run`` is false: a
     clock is set only when neither says dry run. It defaults to false, so the master switch alone
     still makes the clock repair live, as it did before each kind had its own switch.
+
+    The ssh user and program are ``[watchdog.ssh]``'s (:class:`SshSettings`): a table that still
+    names ``ssh_user`` or ``ssh_binary`` is refused with a message naming where each went.
     """

     dry_run: bool = False
@@ -525,8 +565,15 @@ class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
     # Declared after ntp_servers, which its validator reads.
     fallback_server: str = "pool.ntp.org"
     ssh_timeout_s: int = Field(default=30, ge=5, le=120)
-    ssh_user: str = "root"
-    ssh_binary: str = "ssh"
+
+    @model_validator(mode="before")
+    @classmethod
+    def _ssh_settings_moved(cls, data: object) -> object:
+        # A bare "extra input" would not say where the two keys went.
+        moved = _moved_to_ssh(data)
+        if moved:
+            raise ValueError("; ".join(moved))
+        return data

     @field_validator("ntp_servers")
     @classmethod
@@ -556,15 +603,6 @@ class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
             )
         return value

-    @field_validator("ssh_user")
-    @classmethod
-    def _plain_user_name(cls, value: str) -> str:
-        if not _SHELL_SAFE_NAME.fullmatch(value):
-            raise ValueError(
-                "must be a user name of letters, digits, '.' and '-', not starting with '-': it is passed to ssh"
-            )
-        return value
-

 def _shell_safe_host(server: str) -> bool:
     try:
@@ -1031,6 +1069,7 @@ class WatchdogSettings(BaseModel, frozen=True, extra="forbid", hide_input_in_err
     messages: MessagesSettings = Field(default_factory=MessagesSettings)
     state: StateSettings = Field(default_factory=StateSettings)
     repair: RepairSettings = Field(default_factory=RepairSettings)
+    ssh: SshSettings = Field(default_factory=SshSettings)
     service_manager: ServiceManagerSettings = Field(default_factory=ServiceManagerSettings)

     @field_validator("service_url")
diff --git a/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py b/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
index 5538ddf..303afaa 100644
--- a/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
+++ b/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
@@ -10,9 +10,10 @@ speaker that stalls later is cut off by the keep-alives and, at the latest, by t
 timeout.

 Every word on the command line is a validated setting
-(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings`), the speaker's
-address, this host's default gateway (digits and dots only) or the configured ``fallback_server``;
-the last word is run by the speaker's shell.
+(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings` and
+:class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings`), the speaker's address, this
+host's default gateway (digits and dots only) or the configured ``fallback_server``; the last word
+is run by the speaker's shell.
 """

 from __future__ import annotations
@@ -27,7 +28,7 @@ from soundtouch_watchdog.domain.text import strip_control_characters
 if TYPE_CHECKING:
     from pathlib import Path

-    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings
+    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings
     from soundtouch_watchdog.application.install_ports import CommandResult

 __all__ = ["CANNOT_EXECUTE", "GATEWAY_TIMEOUT_S", "SshClockSetter", "known_hosts_problem"]
@@ -66,9 +67,14 @@ class SshClockSetter:
     """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""

     def __init__(
-        self, settings: ClockRepairSettings, *, state_dir: Path, run: TimedCommandRunner = run_command
+        self,
+        settings: ClockRepairSettings,
+        *,
+        ssh: SshSettings,
+        state_dir: Path,
+        run: TimedCommandRunner = run_command,
     ) -> None:
-        """Keep the settings, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.
+        """Keep the settings, the ssh login, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.

         Raises:
             ValueError: ssh would read the ``known_hosts`` path as another one
@@ -78,6 +84,7 @@ class SshClockSetter:
         if problem:
             raise ValueError(problem)
         self._settings = settings
+        self._ssh = ssh
         self._known_hosts = state_dir / "known_hosts"
         self._run = run

@@ -115,7 +122,7 @@ class SshClockSetter:
         try:
             result = self._run(argv, timeout_s=self.call_budget_s)
         except OSError as error:
-            # ssh_binary is free-form: a directory, a file without the execute bit or one execve
+            # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one execve
             # cannot run raises here, and a set_from never raises for a failure.
             detail = _tail(f"{argv[0]}: cannot be started: {_reason(error)}")
             return ClockSetAttempt(source=source, returncode=CANNOT_EXECUTE, detail=detail)
@@ -126,11 +133,11 @@ class SshClockSetter:
         # file named by the path's first word.
         options = (*_SSH_OPTIONS, f'UserKnownHostsFile="{self._known_hosts}"', "LogLevel=ERROR")
         return [
-            self._settings.ssh_binary,
+            self._ssh.binary,
             "-F",
             "/dev/null",
             *(word for option in options for word in ("-o", option)),
-            f"{self._settings.ssh_user}@{ip}",
+            f"{self._ssh.user}@{ip}",
             f"ntpd -q -n -p {source}",
         ]

diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index fc08986..473e023 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -21,7 +21,7 @@ if TYPE_CHECKING:

     from lib_layered_config import Config

-    from ..adapters.config.watchdog import HeartbeatSettings, RepairSettings, WatchdogSettings
+    from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
     from ..adapters.email.sender import EmailConfig
     from ..domain.clock_repair import ClockReading, ClockSetAttempt
     from ..domain.digest import Message
@@ -512,7 +512,7 @@ class BuildServeLoop(Protocol):
 class MakeClockSetter(Protocol):
     """Build the clock setter ``serve`` repairs through, or ``None`` when the clock repair is not live."""

-    def __call__(self, repair: RepairSettings, /, *, state_dir: Path) -> ClockSetter | None: ...
+    def __call__(self, settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None: ...


 class MakeRepairWriter(Protocol):
diff --git a/src/soundtouch_watchdog/application/self_check.py b/src/soundtouch_watchdog/application/self_check.py
index 1dfeaca..c539aa4 100644
--- a/src/soundtouch_watchdog/application/self_check.py
+++ b/src/soundtouch_watchdog/application/self_check.py
@@ -389,7 +389,7 @@ def _ssh_problems(clock_ssh: str | None, *, which: Which) -> tuple[Problem, ...]
         return ()
     message = (
         f"the clock repair is live, but this user finds no ssh program {clock_ssh!r}: serve cannot set a "
-        "reset clock (install an ssh client, or name the one to run in the clock repair's settings)"
+        "reset clock (install an ssh client, or name the one to run in [watchdog.ssh] binary)"
     )
     return (Problem(ProblemKind.SSH_MISSING, message),)

diff --git a/src/soundtouch_watchdog/composition/__init__.py b/src/soundtouch_watchdog/composition/__init__.py
index a26c487..5bf5e04 100644
--- a/src/soundtouch_watchdog/composition/__init__.py
+++ b/src/soundtouch_watchdog/composition/__init__.py
@@ -64,7 +64,7 @@ if TYPE_CHECKING:
     import httpx2
     from btx_lib_mail.lib_mail import Transport

-    from ..adapters.config.watchdog import HeartbeatSettings, RepairSettings, WatchdogSettings
+    from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
     from ..adapters.email.config import EmailConfig
     from ..adapters.memory.email import EmailSpy
     from ..adapters.memory.serve import ServeDoubles, SpyHeartbeat
@@ -263,7 +263,7 @@ def release_speaker_runner(*, deadline: ProcessDeadline) -> RunReleaseSpeaker:
     return run_release_speaker_with


-def clock_setter_for(repair: RepairSettings, /, *, state_dir: Path) -> ClockSetter | None:
+def clock_setter_for(settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None:
     """The ssh clock setter ``serve`` repairs reset clocks through, only while that repair is live.

     Live means enabled, not a dry run, and ``clock-reset`` in the repair kinds
@@ -271,15 +271,15 @@ def clock_setter_for(repair: RepairSettings, /, *, state_dir: Path) -> ClockSett
     and a pass runs dry runs only. ``check`` and ``accept`` never get one.

     Args:
-        repair: The ``[watchdog.repair]`` settings.
+        settings: The watchdog settings: ``[watchdog.repair]`` and the ssh login of ``[watchdog.ssh]``.
         state_dir: Where the speakers' ``known_hosts`` is kept: beside the state file.

     Returns:
         The setter, or ``None``.
     """
-    if not repair.sets_clocks:
+    if not settings.repair.sets_clocks:
         return None
-    return SshClockSetter(repair.clock, state_dir=state_dir)
+    return SshClockSetter(settings.repair.clock, ssh=settings.ssh, state_dir=state_dir)


 def writer_for(settings: WatchdogSettings, /, *, transport: httpx2.BaseTransport | None = None) -> RepairWriter | None:
@@ -400,7 +400,7 @@ def serve_loop_builder(
             heartbeat=made.heartbeat(settings.heartbeat) if settings.heartbeat.enabled else None,
             instance=lambda: serve_instance_lock(store.path),
             instance_check=lambda: check_serve_instance(store.path),
-            clock_setter=made.clock_setter(settings.repair, state_dir=store.path.parent),
+            clock_setter=made.clock_setter(settings, state_dir=store.path.parent),
             repair_writer=made.repair_writer(settings),
             key_presser=made.key_presser(settings),
             preset_storer=made.preset_storer(settings),
@@ -576,10 +576,10 @@ def build_testing(
         # FakeSite.stored_presets, and nothing reaches a network.
         return preset_storer_for(settings, transport=fake.transport())

-    def make_clock_setter(repair: RepairSettings, /, *, state_dir: Path) -> ClockSetter | None:
+    def make_clock_setter(settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None:
         # The same rule as production, but no test runs ssh, so no known_hosts is kept: the
         # directory is recorded instead, where the real setter would keep it.
-        if not repair.sets_clocks:
+        if not settings.repair.sets_clocks:
             return None
         setter.made_for.append(state_dir)
         return setter
```

Docs:

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

````diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index aab93dd..fee60e6 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -6,6 +6,13 @@ the [Keep a Changelog](https://keepachangelog.com/) format.

 ## [Unreleased]

+### Changed
+- **`[watchdog.repair.clock] ssh_user` and `ssh_binary` moved to `[watchdog.ssh] user` and
+  `binary`**, shipped in the new `68-watchdog-reachability.toml`: one ssh login for everything the
+  watchdog runs over ssh. A configuration that still sets either old key is refused (exit 78) with
+  a message naming where it went, for example `ssh_user has moved: set user in [watchdog.ssh]
+  instead`.
+
 ## [0.3.1] - 2026-12-17

 ### Added
diff --git a/CONFIG.md b/CONFIG.md
index 715bf60..1713834 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -559,6 +559,7 @@ The `defaultconfig.toml` and files in `defaultconfig.d/` (bundled with the packa
 | `65-watchdog-notifiers.toml`       | `[watchdog.ntfy]`, `[watchdog.heartbeat]`                                                                                          |
 | `66-watchdog-repair.toml`          | `[watchdog.repair]`, `[watchdog.repair.clock]`, `[watchdog.repair.account]`, `[watchdog.repair.short]`, `[watchdog.repair.wedged]` |
 | `67-watchdog-service-manager.toml` | `[watchdog.service_manager]`                                                                                                       |
+| `68-watchdog-reachability.toml`    | `[watchdog.ssh]`                                                                                                                   |

 The file names group the settings; the table names are what a configuration, an environment
 variable or `--set` addresses, so a value set in `config.toml` works whichever file ships it.
@@ -1058,10 +1059,11 @@ for none), each tried once.
 | `ntp_servers`     | list    | `[]`             | Servers tried first, in order, before this host's default gateway and fallback_server |
 | `fallback_server` | string  | `"pool.ntp.org"` | The server tried last; empty for none, which needs at least one `ntp_servers` entry   |
 | `ssh_timeout_s`   | integer | `30`             | The longest one ssh call to a speaker may take, 5..120 seconds                        |
-| `ssh_user`        | string  | `"root"`         | The user ssh logs in to the speaker as                                                |
-| `ssh_binary`      | string  | `"ssh"`          | The ssh client program: a name found on `PATH`, or an absolute path                   |

-- Each `ntp_servers` entry, `fallback_server` and `ssh_user` reach a shell on the speaker, so they
+The user it logs in as and the ssh program are `[watchdog.ssh]`'s (see "Logging in to a speaker
+over ssh" below).
+
+- Each `ntp_servers` entry, `fallback_server` and `[watchdog.ssh] user` reach a shell on the speaker, so they
   are refused (exit 78) unless each is an IP address (no IPv6 zone) or a name of letters, digits,
   `.` and `-` that does not start with `-` (`fallback_server` may also be empty).
 - A clock-only repair (`kinds = ["clock-reset"]`) writes nothing to the service, so it needs no
@@ -1105,7 +1107,7 @@ Switching it on, step by step:
 3. Watch the dry-run reports for a week, then set `dry_run = false`. The dry-run week shows
    which clocks the watchdog would set, and nothing about ssh: a dry run never runs it.
 4. Run `self-check` as the user `serve` runs as: while the clock repair is live it reports an
-   `ssh-missing` problem (exit 1) when that user finds no program by the `ssh_binary` name. It
+   `ssh-missing` problem (exit 1) when that user finds no program by the `[watchdog.ssh] binary` name. It
    only looks the program up; it does not log in to a speaker.
 5. Only a live report from `serve` itself shows that ssh works where `serve` runs (its user, its
    `PATH`, its service sandbox). Before relying on the repair, for example before retiring a
@@ -1143,6 +1145,30 @@ ntp_servers = ["192.0.2.123"]

 ---

+## Logging in to a speaker over ssh
+
+`[watchdog.ssh]` (shipped in `68-watchdog-reachability.toml`) says how every ssh the watchdog runs
+logs in to a speaker; today that is the clock repair's.
+
+| Key      | Type   | Default  | What it sets                                                        |
+|----------|--------|----------|---------------------------------------------------------------------|
+| `user`   | string | `"root"` | The user ssh logs in to the speaker as                              |
+| `binary` | string | `"ssh"`  | The ssh client program: a name found on `PATH`, or an absolute path |
+
+- `user` reaches ssh's command line, so it is refused (exit 78) unless it is a name of letters,
+  digits, `.` and `-` that does not start with `-`.
+- A configuration that sets `ssh_user` or `ssh_binary` in `[watchdog.repair.clock]` is refused
+  (exit 78), each with a message naming its key here: set `user` and `binary` in `[watchdog.ssh]`
+  instead.
+
+```toml
+[watchdog.ssh]
+user = "root"
+binary = "/usr/bin/ssh"
+```
+
+---
+
 ## Customization Best Practices

 **Do NOT modify deployed configuration files directly.** `config-deploy --force` replaces them
````

After the CONFIG.md patch, run the table formatter the repository's hook uses, so the gate's
Markdown check sees aligned tables:
`python3 "$(dirname "$MA")/../../docs-md-table-formatting/reformat_tables.py" "$WT/CONFIG.md"`
(it must report no change: the patch is already formatted).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_repair_settings.py tests/test_cli_check.py tests/test_ssh_clock.py tests/test_clock_repair_pass.py tests/test_watchdog_settings.py tests/test_deployed_companions.py tests/test_cli_self_check.py -q -p no:cacheprovider`
Expected: `700 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t2.json`:

```json
{
 "tests": [
  "tests/test_repair_settings.py",
  "tests/test_ssh_clock.py",
  "tests/test_clock_repair_pass.py",
  "tests/test_cli_self_check.py",
  "tests/test_cli_check.py",
  "tests/test_watchdog_settings.py"
 ],
 "arms": [
  {
   "label": "no-moved-refusal",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        moved = _moved_to_ssh(data)\n        if moved:",
   "new": "        moved = _moved_to_ssh(data)\n        if False:"
  },
  {
   "label": "binary-not-mapped",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "{\"ssh_user\": \"user\", \"ssh_binary\": \"binary\"}",
   "new": "{\"ssh_user\": \"user\"}"
  },
  {
   "label": "only-first-named",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "raise ValueError(\"; \".join(moved))",
   "new": "raise ValueError(moved[0])"
  },
  {
   "label": "user-not-validated",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        if not _SHELL_SAFE_NAME.fullmatch(value):\n            raise ValueError(\n                \"must be a user name",
   "new": "        if False:\n            raise ValueError(\n                \"must be a user name"
  },
  {
   "label": "setter-default-user",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
   "old": "f\"{self._ssh.user}@{ip}\",",
   "new": "f\"root@{ip}\","
  },
  {
   "label": "setter-default-binary",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
   "old": "            self._ssh.binary,",
   "new": "            \"ssh\","
  },
  {
   "label": "composition-default-login",
   "file": "src/soundtouch_watchdog/composition/__init__.py",
   "old": "ssh=settings.ssh, state_dir=state_dir)",
   "new": "ssh=type(settings.ssh)(), state_dir=state_dir)"
  },
  {
   "label": "self-check-default-binary",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/self_check.py",
   "old": "clock_ssh=settings.ssh.binary if",
   "new": "clock_ssh=\"ssh\" if"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t2.json" --timeout 300 --log-dir "$SCR/arms-t2"`
Expected: `baseline: GREEN`, eight `KILLED` lines, `final baseline: GREEN`.
`composition-default-login` is killed only by
`test_composition_hands_the_configured_ssh_login_to_the_clock_setter`, the one test that reads the
login where ssh receives it.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`
Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t2.txt` holding the one line
`feat(config)!: the ssh login moves to [watchdog.ssh]; the old clock keys are refused (31 Task 2)`,
then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t2.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 3: M1 one speaker shell runs every ssh, capped; the clock setter rides on it

**Files:**
- Create: `src/soundtouch_watchdog/adapters/speaker/ssh.py`
- Modify (whole file replaced): `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/__init__.py`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py` (one import)
- Modify: `src/soundtouch_watchdog/domain/clock_repair.py` (comments only)
- Modify: `CHANGELOG.md`
- Test: `tests/test_speaker_shell.py` (new), `tests/test_ssh_clock.py`,
  `tests/test_clock_repair_plan.py`, `tests/test_clock_repair_pass.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 1's `run_bounded`, `OVER_CAP`, `TimedCommandRunner`; Task 2's `SshSettings`.
- Produces (M2 relies on these): `SpeakerShell(ssh: SshSettings, *, state_dir: Path,
  run: TimedCommandRunner = run_bounded)` with `run(ip: str, command: str, *, timeout_s: float)
  -> ShellResult` and the property `known_hosts -> Path`; `ShellResult(*, returncode: int,
  stdout: str = "", detail: str = "", host_key_changed: bool = False, fix: str | None = None)` with
  `ok -> bool`; `CANNOT_EXECUTE = 126` and `known_hosts_problem(state_dir: Path) -> str`, both now
  in `adapters/speaker/ssh.py` (no copy stays in `ssh_clock.py`).

**Out of scope** - do NOT touch, though they look related:
- `_NEVER_GOT_IN` in `domain/clock_repair.py`: 125 stays outside it (decision D-3); only its
  comment changes.
- `run_command`: `install-service` keeps it.
- The first-contact lock and `ssh-keygen -F`: M2, when a second thread first runs ssh.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- any existing assertion in `tests/test_ssh_clock.py` has to change (only its imports and the one
  new test may): the clock repair's behaviour must not move.

- [ ] **Step 1: Write the failing tests**

The command line is read from the recording runner; what ssh does with it comes from real stand-in
programs run by the shell's default runner, so the cap is proven on the path production takes.

Create `tests/test_speaker_shell.py`:

```python
"""The speaker shell: one ssh call to a speaker, hardened, bounded in time and output, and classified.

The command line is read from a recording runner; everything ssh does with it (its output, its
exit status, a stall, a flood, a program that cannot start) comes from a real stand-in ``ssh``
program in ``tmp_path``, run by the shell's default runner.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
from soundtouch_watchdog.adapters.process import OVER_CAP, TIMED_OUT
from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, ShellResult, SpeakerShell

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_linux

#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)


def _stand_in(tmp_path: Path, body: str) -> SshSettings:
    program = tmp_path / "ssh"
    program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    program.chmod(0o755)
    return SshSettings(binary=str(program))


def _run(tmp_path: Path, body: str, *, timeout_s: float = 10) -> ShellResult:
    shell = SpeakerShell(_stand_in(tmp_path, body), state_dir=tmp_path)
    return shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=timeout_s)


def test_the_command_line_is_the_hardened_one_with_the_callers_command_last(tmp_path: Path) -> None:
    commands = RecordingCommands()
    SpeakerShell(SshSettings(user="admin"), state_dir=tmp_path, run=commands).run(
        "192.0.2.11", "iw dev wlan0 link", timeout_s=7
    )
    (call,) = commands.calls
    assert call.timeout_s == 7
    assert call.argv == (
        "ssh",
        "-F",
        "/dev/null",
        "-o",
        "HostKeyAlgorithms=+ssh-rsa",
        "-o",
        "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f'UserKnownHostsFile="{tmp_path / "known_hosts"}"',
        "-o",
        "LogLevel=ERROR",
        "admin@192.0.2.11",
        "iw dev wlan0 link",
    )


def test_what_the_remote_command_printed_comes_back_with_exit_code_zero(tmp_path: Path) -> None:
    line = "Connected to f0:f0:00:00:00:01 (on wlan0)"
    result = _run(tmp_path, f"echo '{line}'")
    # With nothing on stderr, the one-line detail is the end of stdout, as for any other exit code.
    assert result == ShellResult(returncode=0, stdout=f"{line}\n", detail=line)
    assert result.ok


def test_a_refused_login_is_exit_255_with_the_end_of_stderr_and_no_fix(tmp_path: Path) -> None:
    result = _run(tmp_path, "echo 'ssh: connect to host 192.0.2.11 port 22: Connection refused' >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.fix) == (255, False, None)
    assert result.detail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
    assert not result.ok


def test_a_changed_host_key_is_named_with_the_command_that_forgets_the_old_one(tmp_path: Path) -> None:
    (tmp_path / "key-changed").write_text(KEY_CHANGED, encoding="utf-8")
    result = _run(tmp_path, f"cat {tmp_path / 'key-changed'} >&2; exit 255")
    assert (result.returncode, result.host_key_changed, result.detail) == (255, True, "ssh host key changed")
    forget = f"ssh-keygen -R 192.0.2.11 -f {tmp_path / 'known_hosts'}"
    assert result.fix == f"the speaker's ssh host key changed; if it was reset, run: {forget}"


def test_an_ssh_that_floods_its_output_is_stopped_at_the_cap(tmp_path: Path) -> None:
    started = time.monotonic()
    # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
    result = _run(tmp_path, "head -c 16777216 /dev/zero", timeout_s=30)
    assert (result.returncode, result.stdout) == (OVER_CAP, "")
    assert result.detail.endswith("output over the cap (stdout, 65536 bytes)")
    assert time.monotonic() - started < 5


def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
    started = time.monotonic()
    result = _run(tmp_path, "exec sleep 60", timeout_s=1)
    assert result.returncode == TIMED_OUT
    assert time.monotonic() - started < 10


def test_an_ssh_that_cannot_be_started_is_exit_126_with_the_reason(tmp_path: Path) -> None:
    directory = tmp_path / "ssh-dir"
    directory.mkdir()
    shell = SpeakerShell(SshSettings(binary=str(directory)), state_dir=tmp_path)
    result = shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=5)
    assert result.returncode == CANNOT_EXECUTE
    assert result.detail.startswith(f"{directory}: cannot be started: ")


def test_the_known_hosts_is_kept_beside_the_state_file(tmp_path: Path) -> None:
    assert SpeakerShell(SshSettings(), state_dir=tmp_path).known_hosts == tmp_path / "known_hosts"


def test_a_state_directory_ssh_would_read_as_another_path_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="percent sign"):
        SpeakerShell(SshSettings(), state_dir=tmp_path / "100%")
```

Patch `tests/test_clock_repair_pass.py`, `tests/test_clock_repair_plan.py`, `tests/test_ssh_clock.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_clock_repair_pass.py b/tests/test_clock_repair_pass.py
index 7006b52..4117b1c 100644
--- a/tests/test_clock_repair_pass.py
+++ b/tests/test_clock_repair_pass.py
@@ -35,7 +35,8 @@ from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTime
 from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeSpeaker, FixedClock, ManualMonotonic
 from soundtouch_watchdog.adapters.process import NOT_FOUND
 from soundtouch_watchdog.adapters.site_access import site_opener
-from soundtouch_watchdog.adapters.speaker.ssh_clock import CANNOT_EXECUTE, SshClockSetter
+from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE
+from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
 from soundtouch_watchdog.adapters.state import state_store_opener
 from soundtouch_watchdog.application.clock_repair import ClockRepairPorts
 from soundtouch_watchdog.application.install_ports import CommandResult
diff --git a/tests/test_clock_repair_plan.py b/tests/test_clock_repair_plan.py
index 9954afa..afef111 100644
--- a/tests/test_clock_repair_plan.py
+++ b/tests/test_clock_repair_plan.py
@@ -6,8 +6,8 @@ from dataclasses import replace

 import pytest

-from soundtouch_watchdog.adapters.process import NOT_FOUND
-from soundtouch_watchdog.adapters.speaker.ssh_clock import CANNOT_EXECUTE
+from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP
+from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE
 from soundtouch_watchdog.domain.clock_repair import (
     ClockPlan,
     ClockReading,
@@ -220,6 +220,8 @@ UNREAD = ClockReading(epoch=None, read_at=NOW)
         ([_rc(NOT_FOUND), _rc(NOT_FOUND)], RIGHT, ClockRepairResult.NOT_CONNECTED),
         ([_rc(CANNOT_EXECUTE), _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
         ([_rc(NOT_FOUND), _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        # Output past the cap comes from a session that got in: ssh's own messages are a few lines.
+        ([_rc(OVER_CAP)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
     ],
 )
 def test_judge(attempts: list[ClockSetAttempt], verify: ClockReading, expected: ClockRepairResult) -> None:
@@ -242,6 +244,7 @@ def test_judging_no_attempt_is_a_programming_error() -> None:
         ([_rc(NOT_FOUND)], ClockRepairResult.NOT_CONNECTED),
         ([_rc(CANNOT_EXECUTE), _rc(255)], ClockRepairResult.NOT_CONNECTED),
         ([_rc(CANNOT_EXECUTE), _rc(1)], ClockRepairResult.NO_TIME),
+        ([_rc(OVER_CAP)], ClockRepairResult.NO_TIME),
     ],
 )
 def test_a_budget_stop_is_not_connected_unless_ntpd_ran(
diff --git a/tests/test_ssh_clock.py b/tests/test_ssh_clock.py
index 51f6536..e5a38b0 100644
--- a/tests/test_ssh_clock.py
+++ b/tests/test_ssh_clock.py
@@ -18,9 +18,10 @@ import pytest

 from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings, Timeouts
 from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
-from soundtouch_watchdog.adapters.process import NOT_FOUND, TIMED_OUT
+from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT
 from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
-from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter, known_hosts_problem
+from soundtouch_watchdog.adapters.speaker.ssh import known_hosts_problem
+from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
 from soundtouch_watchdog.application.install_ports import CommandResult
 from soundtouch_watchdog.domain.clock_repair import ClockReading, ClockSetAttempt
 from soundtouch_watchdog.domain.readings import DeviceRef
@@ -248,6 +249,17 @@ def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
     assert time.monotonic() - started < 10


+def test_an_ssh_that_floods_its_output_is_a_failed_attempt_stopped_at_the_cap(tmp_path: Path) -> None:
+    # 16 MiB, far past the cap: finite, so a setter running ssh uncapped would see exit 0.
+    stand_in = tmp_path / "ssh"
+    stand_in.write_text("#!/bin/sh\nhead -c 16777216 /dev/zero\n", encoding="utf-8")
+    stand_in.chmod(0o755)
+    ssh = SshSettings(binary=str(stand_in))
+    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    assert (attempt.returncode, attempt.ok) == (OVER_CAP, False)
+    assert attempt.detail.endswith("output over the cap (stdout, 65536 bytes)")
+
+
 def _not_executable(path: Path) -> Path:
     path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
     path.chmod(0o644)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_speaker_shell.py tests/test_ssh_clock.py tests/test_clock_repair_plan.py tests/test_clock_repair_pass.py -q -p no:cacheprovider`
Expected: collection errors, `No module named 'soundtouch_watchdog.adapters.speaker.ssh'`. The
assertion-level RED is Step 5's battery (`setter-uncapped`: the new clock test reads exit 0 where
125 is due).

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/speaker/ssh.py`:

```python
"""Run one command on a speaker over ssh, bounded in time and in output, and say what happened.

The speakers run OpenSSH 6.6, which offers only ``ssh-rsa`` host keys and lets root in with no
password, so the command line re-enables ``ssh-rsa``, never prompts (``BatchMode``) and reads no
user ssh configuration (``-F /dev/null``). A speaker's host key is learnt on first contact into a
``known_hosts`` beside the state file and checked from then on; ssh reads that path in a quoted
option value, so a state directory ssh would read as something else is refused
(:func:`known_hosts_problem`). ``ConnectTimeout`` covers only the connect and the banner, so a
speaker that stalls later is cut off by the keep-alives and, at the latest, by the caller's
timeout; what ssh prints is capped (:func:`~soundtouch_watchdog.adapters.process.run_bounded`).

Every word on the command line is a validated setting
(:class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings`), the speaker's address or the
caller's command, which the speaker's shell runs; each caller validates the words it puts in it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded
from soundtouch_watchdog.domain.text import strip_control_characters

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import SshSettings
    from soundtouch_watchdog.application.install_ports import CommandResult

__all__ = ["CANNOT_EXECUTE", "ShellResult", "SpeakerShell", "known_hosts_problem"]

#: The exit status of a call whose ssh could not be started at all (as a shell reports a file it
#: cannot execute).
CANNOT_EXECUTE = 126
_HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"
_KEY_CHANGED = "ssh host key changed"
_DETAIL_LIMIT = 200
#: What ssh reads in a double-quoted option value as something other than the path (OpenSSH 10.2
#: measured): a quote ends the value, ``%`` starts a token, ``${`` an environment variable, and a
#: backslash before a backslash or a quote is an escape that drops it.
_SSH_READS_IN_A_PATH = (
    ('"', "a double quote"),
    ("%", "a percent sign"),
    ("${", "'${'"),
    ("\\\\", "a backslash before a backslash or a quote"),
    ("\\'", "a backslash before a backslash or a quote"),
)
_SSH_OPTIONS = (
    "HostKeyAlgorithms=+ssh-rsa",
    "PubkeyAcceptedAlgorithms=+ssh-rsa",
    "BatchMode=yes",
    "ConnectTimeout=8",
    "ServerAliveInterval=5",
    "ServerAliveCountMax=2",
    "StrictHostKeyChecking=accept-new",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ShellResult:
    """What one ssh call to a speaker did.

    Attributes:
        returncode: ssh's exit status: the remote command's own, 255 when ssh could not get in,
            124 when it ran out of time, 125 when it printed past its cap, 126 when it could not be
            started, 127 when no such program exists.
        stdout: What the remote command printed, at most the cap; empty for 124 and 125.
        detail: One line of what went wrong, at most 200 characters: the end of stderr (or of
            stdout when stderr is empty); for a changed host key, that it changed.
        host_key_changed: ssh refused because the speaker's host key is not the one it learnt.
        fix: For a changed host key, the sentence naming the command that forgets the old key;
            ``None`` otherwise.
    """

    returncode: int
    stdout: str = ""
    detail: str = ""
    host_key_changed: bool = False
    fix: str | None = None

    @property
    def ok(self) -> bool:
        """ssh got in and the remote command exited 0."""
        return self.returncode == 0


class SpeakerShell:
    """Runs one command on a speaker over ssh, as ``[watchdog.ssh]`` logs in."""

    def __init__(self, ssh: SshSettings, *, state_dir: Path, run: TimedCommandRunner = run_bounded) -> None:
        """Keep the ssh login, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.

        Raises:
            ValueError: ssh would read the ``known_hosts`` path as another one
                (:func:`known_hosts_problem`); the settings refuse such a state directory first.
        """
        problem = known_hosts_problem(state_dir)
        if problem:
            raise ValueError(problem)
        self._ssh = ssh
        self._known_hosts = state_dir / "known_hosts"
        self._run = run

    @property
    def known_hosts(self) -> Path:
        """The file the speakers' host keys are learnt into and checked against."""
        return self._known_hosts

    def run(self, ip: str, command: str, *, timeout_s: float) -> ShellResult:
        """Run ``command`` on the speaker at ``ip``, within ``timeout_s``.

        Args:
            ip: The speaker's address.
            command: The command the speaker's shell runs; the caller has validated its words.
            timeout_s: The longest the whole call may take.

        Returns:
            What the call did. Never raises for a failure: an ssh that cannot be started is exit
            126 with the reason in ``detail``.
        """
        argv = self._argv(ip, command)
        try:
            result = self._run(argv, timeout_s=timeout_s)
        except OSError as error:
            # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one
            # execve cannot run raises here, and a call never raises for a failure.
            detail = _tail(f"{argv[0]}: cannot be started: {_reason(error)}")
            return ShellResult(returncode=CANNOT_EXECUTE, detail=detail)
        return self._result(ip, result)

    def _argv(self, ip: str, command: str) -> list[str]:
        # Quoted: ssh splits an unquoted value at a blank, and accept-new then writes the key to a
        # file named by the path's first word.
        options = (*_SSH_OPTIONS, f'UserKnownHostsFile="{self._known_hosts}"', "LogLevel=ERROR")
        return [
            self._ssh.binary,
            "-F",
            "/dev/null",
            *(word for option in options for word in ("-o", option)),
            f"{self._ssh.user}@{ip}",
            command,
        ]

    def _result(self, ip: str, result: CommandResult) -> ShellResult:
        if _HOST_KEY_CHANGED in result.stderr:
            # The fix rides apart from what failed, so whoever shows the call can keep it whole.
            # Quoted for this platform's shell, so the command pasted forgets the key in the file ssh
            # keeps it in.
            forget = pasteable_command(["ssh-keygen", "-R", ip, "-f", str(self._known_hosts)])
            fix = f"the speaker's ssh host key changed; if it was reset, run: {forget}"
            return ShellResult(returncode=result.returncode, detail=_KEY_CHANGED, host_key_changed=True, fix=fix)
        return ShellResult(
            returncode=result.returncode, stdout=result.stdout, detail=_tail(result.stderr or result.stdout)
        )


def known_hosts_problem(state_dir: Path) -> str:
    """Why ssh would not read ``<state_dir>/known_hosts`` as that path; empty when it would.

    The path reaches ssh in its ``UserKnownHostsFile`` option, double-quoted, where ssh reads a
    quote, ``%``, ``${`` and a backslash before a backslash or a quote as something else.

    Args:
        state_dir: The directory the state file and ``known_hosts`` live in.

    Returns:
        The refusal, naming what ssh would read; empty when the path reaches ssh as written.

    Examples:
        >>> from pathlib import Path
        >>> known_hosts_problem(Path("/var/lib/soundtouch-watchdog"))
        ''
        >>> "percent sign" in known_hosts_problem(Path("/var/lib/100%"))
        True
    """
    path = str(state_dir / "known_hosts")
    found = [what for text, what in _SSH_READS_IN_A_PATH if text in path]
    if not found:
        return ""
    return (
        f"{path} holds {found[0]}, which ssh reads in its UserKnownHostsFile option as something other than "
        "the path: choose a state directory without it"
    )


def _reason(error: OSError) -> str:
    # The errno's text alone: str(error) would repeat the path, which the detail already names.
    return error.strerror or type(error).__name__


def _tail(text: str) -> str:
    # One line: whitespace runs (newlines included) collapse to one blank, and the END is kept,
    # where ssh and the remote command put the reason.
    line = strip_control_characters(" ".join(text.split()))
    return line if len(line) <= _DETAIL_LIMIT else "..." + line[-(_DETAIL_LIMIT - 3) :]
```

Replace the whole file `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`:

```python
"""Set a speaker's clock over ssh: ``ntpd -q -n -p <source>`` run on the speaker.

The ssh call itself, its hardened command line, its ``known_hosts`` and its bounds, is the speaker
shell's (:class:`~.ssh.SpeakerShell`); this module adds the ntpd command and where its time sources
come from. Every word of that command is a validated setting
(:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings`), this host's default
gateway (digits and dots only) or the configured ``fallback_server``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded
from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt

from .ssh import SpeakerShell

if TYPE_CHECKING:
    from pathlib import Path

    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings

__all__ = ["GATEWAY_TIMEOUT_S", "SshClockSetter"]

#: How long ``ip route show default`` may take.
GATEWAY_TIMEOUT_S = 5.0
_GATEWAY = re.compile(r"default via (\d+\.\d+\.\d+\.\d+)", re.ASCII)


class SshClockSetter:
    """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""

    def __init__(
        self,
        settings: ClockRepairSettings,
        *,
        ssh: SshSettings,
        state_dir: Path,
        run: TimedCommandRunner = run_bounded,
    ) -> None:
        """Keep the settings, a speaker shell logging in as ``ssh`` says, and ``run``, which a test replaces.

        Raises:
            ValueError: ssh would read the ``known_hosts`` in ``state_dir`` as another path
                (:func:`~.ssh.known_hosts_problem`); the settings refuse such a state directory first.
        """
        self._settings = settings
        self._shell = SpeakerShell(ssh, state_dir=state_dir, run=run)
        self._run = run

    @property
    def call_budget_s(self) -> float:
        """The ssh timeout: the longest one :meth:`set_from` takes."""
        return float(self._settings.ssh_timeout_s)

    @property
    def sources_budget_s(self) -> float:
        """The gateway lookup's timeout: the longest :meth:`sources` takes."""
        return GATEWAY_TIMEOUT_S

    def sources(self) -> tuple[str, ...]:
        """The configured servers, then this host's default gateway, then ``fallback_server`` if set, each once."""
        gateway = self._gateway()
        fallback = self._settings.fallback_server
        candidates = (*self._settings.ntp_servers, *((gateway,) if gateway else ()), *((fallback,) if fallback else ()))
        return tuple(dict.fromkeys(candidates))

    def set_from(self, ip: str, source: str) -> ClockSetAttempt:
        """Run ntpd on the speaker at ``ip`` against ``source``, within the ssh timeout.

        Args:
            ip: The speaker's address.
            source: The time server, one of :meth:`sources`.

        Returns:
            The attempt: ssh's exit status (255 when it could not get in, 124 when it ran out of
            time, 125 when it printed past its cap, 126 when it could not be started) and one line
            of what it said; for a changed host key, that it changed, and as its ``fix`` the
            sentence naming the command that forgets the old one.
        """
        done = self._shell.run(ip, f"ntpd -q -n -p {source}", timeout_s=self.call_budget_s)
        return ClockSetAttempt(source=source, returncode=done.returncode, detail=done.detail, fix=done.fix)

    def _gateway(self) -> str | None:
        try:
            result = self._run(["ip", "route", "show", "default"], timeout_s=GATEWAY_TIMEOUT_S)
        except OSError:
            # An ip on PATH that cannot be started tells no more about the gateway than a missing one.
            return None
        if result.returncode != 0:
            return None
        found = _GATEWAY.search(result.stdout)
        return found.group(1) if found else None
```

Patch `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/adapters/speaker/__init__.py`, `src/soundtouch_watchdog/domain/clock_repair.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index 415db51..2effc12 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -36,7 +36,8 @@ from pydantic import (
 from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

 from soundtouch_watchdog import __init__conf__
-from soundtouch_watchdog.adapters.speaker.ssh_clock import GATEWAY_TIMEOUT_S, known_hosts_problem
+from soundtouch_watchdog.adapters.speaker.ssh import known_hosts_problem
+from soundtouch_watchdog.adapters.speaker.ssh_clock import GATEWAY_TIMEOUT_S
 from soundtouch_watchdog.application.account_repair import PRESET_BUTTONS, STORE_GAP_S, repair_reserve_s
 from soundtouch_watchdog.application.pass_guard import DeadlineBudget, SiteWaves, StopSizing, lock_wait_bound
 from soundtouch_watchdog.application.serve import ServeConfig, stop_latency_s
diff --git a/src/soundtouch_watchdog/adapters/speaker/__init__.py b/src/soundtouch_watchdog/adapters/speaker/__init__.py
index bac9fb8..2206bbb 100644
--- a/src/soundtouch_watchdog/adapters/speaker/__init__.py
+++ b/src/soundtouch_watchdog/adapters/speaker/__init__.py
@@ -1,8 +1,9 @@
-"""Adapters for a SoundTouch speaker: its local HTTP API, read-only, and its clock, set over ssh."""
+"""Adapters for a SoundTouch speaker: its local HTTP API, read-only, and ssh to it, which sets its clock."""

 from __future__ import annotations

 from .reader import SPEAKER_PORT, HttpSpeakerReader
+from .ssh import SpeakerShell
 from .ssh_clock import SshClockSetter

-__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "SshClockSetter"]
+__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "SpeakerShell", "SshClockSetter"]
diff --git a/src/soundtouch_watchdog/domain/clock_repair.py b/src/soundtouch_watchdog/domain/clock_repair.py
index 4269eb6..a77e8b4 100644
--- a/src/soundtouch_watchdog/domain/clock_repair.py
+++ b/src/soundtouch_watchdog/domain/clock_repair.py
@@ -48,13 +48,15 @@ _SSH_FAILED = 255
 #: ``timeout``'s exit status when the command ran out of time.
 _TIMED_OUT = 124
 #: The local ssh could not be started (a directory, no execute bit, an execve refusal): the
-#: setter's own code for an ``OSError`` when it runs ssh (``CANNOT_EXECUTE`` in
-#: ``adapters/speaker/ssh_clock.py``).
+#: speaker shell's own code for an ``OSError`` when it runs ssh (``CANNOT_EXECUTE`` in
+#: ``adapters/speaker/ssh.py``).
 _SSH_NOT_STARTABLE = 126
 #: The local ssh binary does not exist: the command runner's code when it cannot find the program
 #: (``NOT_FOUND`` in ``adapters/process.py``).
 _SSH_NOT_FOUND = 127
-#: The exit statuses of an attempt where ssh never got in, so ntpd never ran on the speaker.
+#: The exit statuses of an attempt where ssh never got in, so ntpd never ran on the speaker. An
+#: attempt stopped for printing past its cap (125) is not one: only a session that got in prints
+#: that much, so it keeps the speaker's window like any other failed ntpd.
 _NEVER_GOT_IN = frozenset({_SSH_FAILED, _TIMED_OUT, _SSH_NOT_STARTABLE, _SSH_NOT_FOUND})


```

Patch `CHANGELOG.md` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index fee60e6..d3593cd 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -12,6 +12,9 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   watchdog runs over ssh. A configuration that still sets either old key is refused (exit 78) with
   a message naming where it went, for example `ssh_user has moved: set user in [watchdog.ssh]
   instead`.
+- The clock repair's ssh keeps at most 64 KiB of what ssh prints on stdout and 16 KiB on stderr:
+  an ssh that prints more is stopped, and its attempt fails with exit status 125 and the detail
+  `output over the cap`. The `ip route` lookup of the default gateway is bounded the same way.

 ## [0.3.1] - 2026-12-17

```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_speaker_shell.py tests/test_ssh_clock.py tests/test_clock_repair_plan.py tests/test_clock_repair_pass.py -q -p no:cacheprovider`
Expected: `182 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t3.json`:

```json
{
 "tests": [
  "tests/test_speaker_shell.py",
  "tests/test_ssh_clock.py",
  "tests/test_clock_repair_plan.py",
  "tests/test_clock_repair_pass.py"
 ],
 "arms": [
  {
   "label": "host-key-unseen",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        if _HOST_KEY_CHANGED in result.stderr:",
   "new": "        if False:"
  },
  {
   "label": "shell-uncapped",
   "mutations": [
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "run: TimedCommandRunner = run_bounded) -> None:",
     "new": "run: TimedCommandRunner = run_command) -> None:"
    },
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded\n",
     "new": "from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded, run_command\n"
    }
   ]
  },
  {
   "label": "setter-uncapped",
   "mutations": [
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
     "old": "        run: TimedCommandRunner = run_bounded,",
     "new": "        run: TimedCommandRunner = run_command,"
    },
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
     "old": "from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded\n",
     "new": "from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded, run_command\n"
    }
   ]
  },
  {
   "label": "stdout-dropped",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "returncode=result.returncode, stdout=result.stdout, detail=",
   "new": "returncode=result.returncode, stdout=\"\", detail="
  },
  {
   "label": "over-cap-never-got-in",
   "file": "src/soundtouch_watchdog/domain/clock_repair.py",
   "old": "_NEVER_GOT_IN = frozenset({_SSH_FAILED, _TIMED_OUT, _SSH_NOT_STARTABLE, _SSH_NOT_FOUND})",
   "new": "_NEVER_GOT_IN = frozenset({_SSH_FAILED, _TIMED_OUT, _SSH_NOT_STARTABLE, _SSH_NOT_FOUND, 125})"
  },
  {
   "label": "command-not-last",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "            f\"{self._ssh.user}@{ip}\",\n            command,",
   "new": "            f\"{self._ssh.user}@{ip}\",\n            \"true\","
  },
  {
   "label": "no-fix",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "detail=_KEY_CHANGED, host_key_changed=True, fix=fix)",
   "new": "detail=_KEY_CHANGED, host_key_changed=True, fix=None)"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t3.json" --timeout 300 --log-dir "$SCR/arms-t3"`
Expected: `baseline: GREEN`, seven `KILLED` lines, `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`
Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t3.txt` holding the one line
`refactor(speaker): one speaker shell runs every ssh, capped; the clock setter rides on it (31 Task 3)`,
then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t3.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

## DETAILED: milestone M2 (Tasks 4 to 14)

Detailed after CP-1 (the owner's answers: Q1 a two-day side-by-side run after M2, Q3 M2
ships in one release with M1, Q5 the site cooldown wins; the CP-1 facts: Python 3.15.3 and SQLite
3.55.0 at every site, the unit's `ProtectSystem=strict` with a `StateDirectory` in which `serve`
creates files). M3 to M5 get their tasks once CP-2 is decided.

Every M2 task was built and gated before its text was written, as M1's were: one commit per task in
a scratch clone of `3bc535e`, then rebased onto `c5ed4c1`, the `origin/main` this branch stands on
("False premises"); `make test` passed at each task's rebased state, and each task's battery ran
there with every arm killed by an assertion. The blocks below are generated from those commits:
"Create" blocks are whole files, "Patch" blocks are `git diff` output to apply with `git apply`
(new files that are not Python, such as fixtures, come as Patch blocks too, so their bytes survive
exactly). Replaying the blocks onto `c5ed4c1` reproduces each task's tree byte for byte (see "Build
and replay record"), as each task was built; what the reviews after that changed is in the decisions
(D-10, D-30, D-31) and in the notes under Tasks 6 and 12, not in the blocks. The "Produces" lines are read off each commit's `__all__` with `ast`.

Tasks 4 and 5 finish the speaker shell M2 needs (typed ends, one injected shell, the first-contact
lock); Tasks 6 to 9 add the settings, the pure rules, the store and the probe, none of them reached
by `serve` yet; Tasks 10 and 11 add the two paths a pass takes (damage at start, the Wi-Fi set);
Task 12 is the sampler against its ports and Task 13 wires it into `serve`. Task 14 merges, and
CP-2 is the side-by-side run. Each task's state passes the gate alone, so the execution can pause
after any of them; a state before Task 13 is not merged as it is: from Task 6 on `enabled = true`
loads and does nothing but the ssh lookup and its start checks, while the `CHANGELOG.md` entries
already promise sampling.

`MA` is resolved as in "Global Constraints". `WT` is the execution worktree; `SCR` a scratch
directory of the executor's own.

### Task 4: M2 the speaker shell says how a call ended; addresses are typed; one shell is injected

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Modify: `src/soundtouch_watchdog/adapters/memory/clock.py`
- Modify: `src/soundtouch_watchdog/adapters/process.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`
- Modify: `src/soundtouch_watchdog/application/install_ports.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/composition/__init__.py`
- Modify: `src/soundtouch_watchdog/domain/clock_repair.py`
- Create: `src/soundtouch_watchdog/domain/shell.py`
- Test: `tests/test_clock_repair_pass.py`
- Test: `tests/test_clock_repair_plan.py`
- Test (new): `tests/test_domain_shell.py`
- Test: `tests/test_process_bounded.py`
- Test: `tests/test_repair_settings.py`
- Test: `tests/test_speaker_shell.py`
- Test: `tests/test_ssh_clock.py`
- Test: `tests/test_systemd_host.py`

**Skills:** none

**Interfaces:**
- Consumes: M1's `SpeakerShell(ssh, *, state_dir, run=run_bounded)`, `ShellResult(returncode, stdout, detail, host_key_changed, fix)`, `run_bounded`, `OVER_CAP = 125`, `SshClockSetter` and `MakeClockSetter` (Tasks 1 to 3).
- Produces (read off the built commit):
  - `adapters/memory/clock.py`: `RecordingClockSetter(source_list: tuple[str, ...] = ..., returncodes: Mapping[str, int] = ..., ends: Mapping[str, RunEnd] = ..., call_budget_s: float = ..., sources_budget_s: float = ..., on_set: Callable[[str, str], None] | None = ..., calls: list[tuple[str, str]] = ..., made_for: list[Path] = ..., shells: list[SpeakerShell] = ...) with .sources() -> tuple[str, ...], .set_from(ip: str, source: str) -> ClockSetAttempt`
  - `adapters/speaker/ssh.py`: `HostKeyChanged(fix: str)`; `ShellResult(end: RunEnd, returncode: int, stdout: str = ..., stderr_tail: str = ..., detail: str = ..., host_key: HostKeyChanged | None = ...) with .ok -> bool, .host_key_changed -> bool`; `SpeakerShell(ssh: SshSettings, *, state_dir: Path, run: TimedCommandRunner=run_bounded) with .known_hosts -> Path, .run(address: SpeakerAddress, command: str, *, timeout_s: float) -> ShellResult`
  - `adapters/speaker/ssh_clock.py`: `SshClockSetter(settings: ClockRepairSettings, *, speaker_shell: SpeakerShell, run: TimedCommandRunner=run_bounded) with .call_budget_s -> float, .sources_budget_s -> float, .sources() -> tuple[str, ...], .set_from(ip: str, source: str) -> ClockSetAttempt`
  - `application/install_ports.py`: `CommandResult(returncode: int, stdout: str = ..., stderr: str = ..., end: RunEnd = ...)`
  - `composition/__init__.py`: `clock_setter_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None`
  - `domain/clock_repair.py`: `ClockSetAttempt(source: str, returncode: int, detail: str, fix: str | None = ..., end: RunEnd = ...) with .ok -> bool`
  - `domain/shell.py`: `RunEnd (EXITED, TIMED_OUT, OVER_CAP, NOT_STARTABLE, NOT_FOUND)`; `SpeakerAddress(text: str)`

**Out of scope** - do NOT touch, though they look related:
- `run_command` and `install-service`: their `CommandResult` keeps its int `returncode`; only the new `end` field is added beside it.
- The first-contact lock: Task 5.
- Every Wi-Fi module: Tasks 6 to 13 build on this task's types.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- an existing clock-repair assertion (`tests/test_ssh_clock.py`, `tests/test_clock_repair_plan.py`) has to change beyond how it builds a result: the clock repair's behaviour must not move..

- [ ] **Step 1: Write the failing tests**

The typed ends are read where production reads them: `run_bounded` runs real programs, the shell is driven through its `run` with a recording runner or a stand-in `ssh`, and the clock setter receives the shell it is given (one shell for the whole loop, the seam Task 13 shares with the probe).

Create `tests/test_domain_shell.py`:

```python
"""How a call ended (RunEnd) and the speaker address ssh may be given (SpeakerAddress)."""

from __future__ import annotations

import pytest

from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress


@pytest.mark.parametrize("text", ["192.0.2.5", "2001:db8::5"], ids=["ipv4", "ipv6"])
def test_an_ip_address_in_canonical_form_is_a_speaker_address(text: str) -> None:
    assert SpeakerAddress(text).text == text


@pytest.mark.parametrize(
    "text",
    ["-oProxyCommand=x", "192.0.2.5\n", " 192.0.2.5", "", "speaker.example"],
    ids=["option", "trailing-newline", "leading-blank", "empty", "host-name"],
)
def test_text_that_is_no_ip_address_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="not an IP address"):
        SpeakerAddress(text)


def test_an_ipv6_scope_id_is_refused() -> None:
    # ipaddress takes it, and its canonical form keeps it: only the scope check refuses it.
    with pytest.raises(ValueError, match="scope id"):
        SpeakerAddress("fe80::1%eth0")


@pytest.mark.parametrize("text", ["2001:DB8::5", "::FFFF:192.0.2.5"], ids=["upper-case", "mapped-upper-case"])
def test_an_ip_address_not_in_canonical_form_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        SpeakerAddress(text)


def test_a_refusal_echoes_the_value_only_as_its_repr() -> None:
    # A newline in the value stays escaped, so the message is one line whatever was handed in.
    value = "192.0.2.5\nInjected: line"
    with pytest.raises(ValueError, match="not an IP address") as refused:
        SpeakerAddress(value)
    message = str(refused.value)
    assert "\n" not in message
    assert repr(value) in message


def test_every_way_a_call_ends_has_its_own_name() -> None:
    assert [end.value for end in RunEnd] == ["exited", "timed-out", "over-cap", "not-startable", "not-found"]
```

Patch `tests/test_clock_repair_pass.py`, `tests/test_clock_repair_plan.py`, `tests/test_process_bounded.py`, `tests/test_repair_settings.py`, `tests/test_speaker_shell.py`, `tests/test_ssh_clock.py`, `tests/test_systemd_host.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_clock_repair_pass.py b/tests/test_clock_repair_pass.py
index 4117b1c..9fefb27 100644
--- a/tests/test_clock_repair_pass.py
+++ b/tests/test_clock_repair_pass.py
@@ -33,9 +33,8 @@ from soundtouch_watchdog.adapters.config.watchdog import (
 from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
 from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
 from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, FakeSpeaker, FixedClock, ManualMonotonic
-from soundtouch_watchdog.adapters.process import NOT_FOUND
 from soundtouch_watchdog.adapters.site_access import site_opener
-from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE
+from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
 from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
 from soundtouch_watchdog.adapters.state import state_store_opener
 from soundtouch_watchdog.application.clock_repair import ClockRepairPorts
@@ -48,6 +47,7 @@ from soundtouch_watchdog.composition import build_testing, clock_setter_for
 from soundtouch_watchdog.domain.clock_repair import ClockRepairRecord, ClockRepairResult, ClockSetAttempt
 from soundtouch_watchdog.domain.clock_report import mark_reported, with_clock_reports
 from soundtouch_watchdog.domain.findings import FindingKind
+from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress
 
 if TYPE_CHECKING:
     from collections.abc import Callable
@@ -132,6 +132,7 @@ class Rig:
         *,
         sources: tuple[str, ...] = ("pool.ntp.org",),
         returncodes: dict[str, int] | None = None,
+        ends: dict[str, RunEnd] | None = None,
         call_budget_s: float = 30.0,
     ) -> TimedClockSetter:
         """A setter whose successful calls set the speaker's clock to the pass's time.
@@ -141,6 +142,7 @@ class Rig:
         return TimedClockSetter(
             source_list=sources,
             returncodes=returncodes or {},
+            ends=ends or {},
             call_budget_s=call_budget_s,
             on_set=self._ntpd_ran,
             tick=self._call_took_its_time,
@@ -310,7 +312,7 @@ def test_when_ssh_never_gets_in_the_record_says_not_connected_and_the_next_pass_
 ) -> None:
     rig = _rig(home_site, _settings(tmp_path))
     failing = {"a.example": 255, "b.example": 124}
-    first = rig.setter(sources=("a.example", "b.example"), returncodes=failing)
+    first = rig.setter(sources=("a.example", "b.example"), returncodes=failing, ends={"b.example": RunEnd.TIMED_OUT})
     rig.reports_delivered(rig.run(first))
     assert rig.records()[ONE].result is R.NOT_CONNECTED
     second = rig.setter(sources=("a.example",))
@@ -319,19 +321,27 @@ def test_when_ssh_never_gets_in_the_record_says_not_connected_and_the_next_pass_
     assert rig.records()[ONE].result is R.HELD
 
 
+#: How a call ends when the local ssh never ran, with the exit code its runner reports beside it.
+_NOT_STARTABLE = (126, RunEnd.NOT_STARTABLE)
+_NOT_FOUND = (127, RunEnd.NOT_FOUND)
+_SSH_FAILED = (255, RunEnd.EXITED)
+
+
 @pytest.mark.parametrize(
     "failing",
     [
-        pytest.param({"a.example": CANNOT_EXECUTE, "b.example": CANNOT_EXECUTE}, id="ssh-cannot-be-started"),
-        pytest.param({"a.example": NOT_FOUND, "b.example": NOT_FOUND}, id="ssh-not-found"),
-        pytest.param({"a.example": CANNOT_EXECUTE, "b.example": 255}, id="cannot-be-started-then-ssh-failed"),
+        pytest.param({"a.example": _NOT_STARTABLE, "b.example": _NOT_STARTABLE}, id="ssh-cannot-be-started"),
+        pytest.param({"a.example": _NOT_FOUND, "b.example": _NOT_FOUND}, id="ssh-not-found"),
+        pytest.param({"a.example": _NOT_STARTABLE, "b.example": _SSH_FAILED}, id="cannot-be-started-then-ssh-failed"),
     ],
 )
 def test_when_ssh_never_started_the_record_says_not_connected_and_the_next_pass_tries_again(
-    home_site: FakeSite, tmp_path: Path, failing: dict[str, int]
+    home_site: FakeSite, tmp_path: Path, failing: dict[str, tuple[int, RunEnd]]
 ) -> None:
     rig = _rig(home_site, _settings(tmp_path))
-    first = rig.setter(sources=("a.example", "b.example"), returncodes=failing)
+    returncodes = {source: code for source, (code, _end) in failing.items()}
+    ends = {source: end for source, (_code, end) in failing.items()}
+    first = rig.setter(sources=("a.example", "b.example"), returncodes=returncodes, ends=ends)
     rig.reports_delivered(rig.run(first))
     assert rig.records()[ONE].result is R.NOT_CONNECTED
     second = rig.setter(sources=("a.example",))
@@ -674,22 +684,51 @@ def test_composition_builds_the_ssh_setter_only_for_a_live_clock_repair(
     tmp_path: Path, enabled: bool, dry_run: bool, kinds: tuple[FindingKind, ...], builds: bool
 ) -> None:
     settings = _settings(tmp_path, enabled=enabled, dry_run=dry_run, kinds=kinds)
-    setter = clock_setter_for(settings, state_dir=tmp_path)
+    setter = clock_setter_for(settings, speaker_shell=SpeakerShell(settings.ssh, state_dir=tmp_path))
     assert isinstance(setter, SshClockSetter) is builds
     assert (setter is None) is not builds
 
 
-def test_composition_hands_the_configured_ssh_login_to_the_clock_setter(tmp_path: Path) -> None:
+@pytest.mark.os_linux
+def test_serve_builds_one_shell_with_the_configured_ssh_login_and_the_clock_setter_runs_through_it(
+    home_site: FakeSite, tmp_path: Path
+) -> None:
     # A real stand-in ssh writes down the words it was started with: the login is read where ssh gets it.
     words = tmp_path / "words"
     stand_in = tmp_path / "ssh"
     stand_in.write_text(f'#!/bin/sh\necho "$@" > {words}\n', encoding="utf-8")
     stand_in.chmod(0o755)
     settings = _settings(tmp_path).model_copy(update={"ssh": SshSettings(user="admin", binary=str(stand_in))})
-    setter = clock_setter_for(settings, state_dir=tmp_path)
+    recording = RecordingClockSetter()
+    build_testing(site=home_site, now=NOW, doubles=ServeDoubles(clock_setter=recording)).serve_loop(
+        settings, notifiers=(SpyNotifier("ntfy"),)
+    )
+    [shell] = recording.shells
+    assert shell.known_hosts == state_file(settings.state).parent / "known_hosts"
+    setter = clock_setter_for(settings, speaker_shell=shell)
     assert setter is not None
     assert setter.set_from("192.0.2.11", "192.0.2.1").ok
-    assert words.read_text(encoding="utf-8").endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")
+    said = words.read_text(encoding="utf-8")
+    assert said.endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")
+    assert f'UserKnownHostsFile="{shell.known_hosts}"' in said
+
+
+def test_serve_starts_with_a_state_directory_ssh_cannot_use_while_nothing_runs_ssh(
+    home_site: FakeSite, tmp_path: Path
+) -> None:
+    # The settings refuse such a directory only while something runs ssh; serve's one shell must
+    # not refuse it earlier, at its start.
+    settings = _settings(tmp_path, enabled=False).model_copy(
+        update={"state": StateSettings(directory=str(tmp_path / "100%"))}
+    )
+    recording = RecordingClockSetter()
+    loop = build_testing(site=home_site, now=NOW, doubles=ServeDoubles(clock_setter=recording)).serve_loop(
+        settings, notifiers=(SpyNotifier("ntfy"),)
+    )
+    loop.run(ClockedStop(FakeClock(NOW), waits=0))
+    [shell] = recording.shells
+    refused = shell.run(SpeakerAddress("192.0.2.11"), "true", timeout_s=5)
+    assert (refused.end, "percent sign" in refused.detail) == (RunEnd.NOT_STARTABLE, True)
 
 
 # --- a report owed holds the speaker back (owner's decision, rank 29 task 7) -------------------------
@@ -888,7 +927,9 @@ def test_a_changed_host_key_keeps_its_fix_whole_in_the_report(home_site: FakeSit
     setter = HostKeyChangedSetter(
         source_list=sources,
         returncodes=dict.fromkeys(sources, 255),
-        real=SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=ssh),
+        real=SshClockSetter(
+            ClockRepairSettings(), speaker_shell=SpeakerShell(SshSettings(), state_dir=state_dir, run=ssh)
+        ),
     )
     served = _serve(rig, setter, passes=1)
     [report] = [m.body for m in served.ntfy.sent if "Clock repairs:" in m.body]
@@ -950,7 +991,7 @@ class MixedFailureSetter(HostKeyChangedSetter):
         """Answer a timeout for a source in ``timeouts``, else as the host-key setter does."""
         attempt = super().set_from(ip, source)
         if source in self.timeouts:
-            return ClockSetAttempt(source=source, returncode=124, detail=_TIMED_OUT_DETAIL)
+            return ClockSetAttempt(source=source, returncode=124, detail=_TIMED_OUT_DETAIL, end=RunEnd.TIMED_OUT)
         return attempt
 
 
@@ -971,7 +1012,9 @@ def test_a_changed_host_key_s_fix_is_whole_in_the_report_at_eleven_long_sources(
         returncodes=dict.fromkeys(sources, 255),
         call_budget_s=7.0,
         tick=(lambda: rig.monotonic.advance(7.0)) if budget_stop else None,
-        real=SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=ssh),
+        real=SshClockSetter(
+            ClockRepairSettings(), speaker_shell=SpeakerShell(SshSettings(), state_dir=state_dir, run=ssh)
+        ),
         timeouts=timeouts,
     )
     with caplog.at_level(logging.INFO, logger=REPAIR_LOGGER):
diff --git a/tests/test_clock_repair_plan.py b/tests/test_clock_repair_plan.py
index afef111..86a0e85 100644
--- a/tests/test_clock_repair_plan.py
+++ b/tests/test_clock_repair_plan.py
@@ -6,8 +6,6 @@ from dataclasses import replace
 
 import pytest
 
-from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP
-from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE
 from soundtouch_watchdog.domain.clock_repair import (
     ClockPlan,
     ClockReading,
@@ -26,6 +24,7 @@ from soundtouch_watchdog.domain.clock_repair import (
 from soundtouch_watchdog.domain.clock_report import RepairKey, mark_reported
 from soundtouch_watchdog.domain.findings import Finding, FindingKind
 from soundtouch_watchdog.domain.repair_types import Refusal, RefusalReason
+from soundtouch_watchdog.domain.shell import RunEnd
 
 NOW = 1_790_519_117
 WINDOW = 21_600
@@ -196,8 +195,15 @@ def _ok(source: str = "a") -> ClockSetAttempt:
     return ClockSetAttempt(source, 0, "set")
 
 
-def _rc(code: int, source: str = "b") -> ClockSetAttempt:
-    return ClockSetAttempt(source, code, "failed")
+def _rc(code: int, source: str = "b", *, end: RunEnd = RunEnd.EXITED) -> ClockSetAttempt:
+    return ClockSetAttempt(source, code, "failed", end=end)
+
+
+# How the local side ended a call, each with the exit code the runner reports beside it.
+TIMED_OUT = _rc(124, end=RunEnd.TIMED_OUT)
+OVER_CAP = _rc(125, end=RunEnd.OVER_CAP)
+NOT_STARTABLE = _rc(126, end=RunEnd.NOT_STARTABLE)
+NOT_FOUND = _rc(127, end=RunEnd.NOT_FOUND)
 
 
 RIGHT = ClockReading(epoch=NOW + TOLERANCE, read_at=NOW)
@@ -214,20 +220,32 @@ UNREAD = ClockReading(epoch=None, read_at=NOW)
         ([_ok()], UNREAD, ClockRepairResult.NOT_VERIFIED),
         ([_rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
         ([_rc(255), _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
-        ([_rc(255), _rc(124)], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([_rc(255), TIMED_OUT], RIGHT, ClockRepairResult.NOT_CONNECTED),
         ([_rc(255)], UNREAD, ClockRepairResult.NOT_CONNECTED),
-        ([_rc(CANNOT_EXECUTE), _rc(CANNOT_EXECUTE)], RIGHT, ClockRepairResult.NOT_CONNECTED),
-        ([_rc(NOT_FOUND), _rc(NOT_FOUND)], RIGHT, ClockRepairResult.NOT_CONNECTED),
-        ([_rc(CANNOT_EXECUTE), _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
-        ([_rc(NOT_FOUND), _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        ([NOT_STARTABLE, NOT_STARTABLE], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_FOUND, NOT_FOUND], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTABLE, _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_FOUND, _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
         # Output past the cap comes from a session that got in: ssh's own messages are a few lines.
-        ([_rc(OVER_CAP)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        ([OVER_CAP], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        # A remote command's own 127 or 124 came from a session that got in (decision D-12).
+        ([_rc(127)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        ([_rc(124)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
+        ([TIMED_OUT], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_FOUND], RIGHT, ClockRepairResult.NOT_CONNECTED),
     ],
 )
 def test_judge(attempts: list[ClockSetAttempt], verify: ClockReading, expected: ClockRepairResult) -> None:
     assert judge_clock(attempts, verify, tolerance_s=TOLERANCE) is expected
 
 
+@pytest.mark.parametrize("end", [end for end in RunEnd if end is not RunEnd.EXITED])
+def test_only_an_attempt_that_ran_to_its_end_with_status_0_is_ok(end: RunEnd) -> None:
+    assert _rc(0).ok
+    assert not _rc(0, end=end).ok
+    assert not _rc(1).ok
+
+
 def test_judging_no_attempt_is_a_programming_error() -> None:
     with pytest.raises(ValueError, match="without any attempt"):
         judge_clock([], RIGHT, tolerance_s=TOLERANCE)
@@ -237,14 +255,18 @@ def test_judging_no_attempt_is_a_programming_error() -> None:
     ("attempts", "expected"),
     [
         ([_rc(255)], ClockRepairResult.NOT_CONNECTED),
-        ([_rc(255), _rc(124)], ClockRepairResult.NOT_CONNECTED),
+        ([_rc(255), TIMED_OUT], ClockRepairResult.NOT_CONNECTED),
         ([_rc(1)], ClockRepairResult.NO_TIME),
         ([_rc(255), _rc(1)], ClockRepairResult.NO_TIME),
-        ([_rc(CANNOT_EXECUTE)], ClockRepairResult.NOT_CONNECTED),
-        ([_rc(NOT_FOUND)], ClockRepairResult.NOT_CONNECTED),
-        ([_rc(CANNOT_EXECUTE), _rc(255)], ClockRepairResult.NOT_CONNECTED),
-        ([_rc(CANNOT_EXECUTE), _rc(1)], ClockRepairResult.NO_TIME),
-        ([_rc(OVER_CAP)], ClockRepairResult.NO_TIME),
+        ([NOT_STARTABLE], ClockRepairResult.NOT_CONNECTED),
+        ([NOT_FOUND], ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTABLE, _rc(255)], ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTABLE, _rc(1)], ClockRepairResult.NO_TIME),
+        ([OVER_CAP], ClockRepairResult.NO_TIME),
+        # A remote command's own 127 or 124 came from a session that got in (decision D-12).
+        ([_rc(127)], ClockRepairResult.NO_TIME),
+        ([_rc(124)], ClockRepairResult.NO_TIME),
+        ([TIMED_OUT], ClockRepairResult.NOT_CONNECTED),
     ],
 )
 def test_a_budget_stop_is_not_connected_unless_ntpd_ran(
diff --git a/tests/test_process_bounded.py b/tests/test_process_bounded.py
index bbd73f6..c09caf0 100644
--- a/tests/test_process_bounded.py
+++ b/tests/test_process_bounded.py
@@ -15,6 +15,7 @@ from pathlib import Path
 import pytest
 
 from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT, OutputCaps, run_bounded
+from soundtouch_watchdog.domain.shell import RunEnd
 
 pytestmark = pytest.mark.os_linux
 
@@ -101,6 +102,30 @@ def test_a_missing_program_is_exit_code_127(tmp_path: Path) -> None:
     assert (result.returncode, result.stderr) == (NOT_FOUND, f"{missing}: command not found")
 
 
+@pytest.mark.parametrize(
+    ("body", "timeout_s", "end", "returncode"),
+    [
+        ("exit 3", 10, RunEnd.EXITED, 3),
+        # The program's own 124, 125 and 127 are its own exit statuses, not how the runner cut it off.
+        ("exit 124", 10, RunEnd.EXITED, 124),
+        ("exit 127", 10, RunEnd.EXITED, 127),
+        ("exec sleep 60", 1, RunEnd.TIMED_OUT, TIMED_OUT),
+        ("head -c 16777216 /dev/zero", 10, RunEnd.OVER_CAP, OVER_CAP),
+    ],
+    ids=["exited", "own-124", "own-127", "timed-out", "over-cap"],
+)
+def test_each_result_says_how_the_run_ended_beside_its_exit_code(
+    tmp_path: Path, body: str, timeout_s: float, end: RunEnd, returncode: int
+) -> None:
+    result = run_bounded([_program(tmp_path, body)], timeout_s=timeout_s)
+    assert (result.end, result.returncode) == (end, returncode)
+
+
+def test_a_missing_program_ends_as_not_found(tmp_path: Path) -> None:
+    result = run_bounded([str(tmp_path / "missing")], timeout_s=5)
+    assert (result.end, result.returncode) == (RunEnd.NOT_FOUND, NOT_FOUND)
+
+
 def test_a_program_that_cannot_be_started_raises_as_run_command_does(tmp_path: Path) -> None:
     path = tmp_path / "child"
     path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
diff --git a/tests/test_repair_settings.py b/tests/test_repair_settings.py
index 37aa821..0f1b20d 100644
--- a/tests/test_repair_settings.py
+++ b/tests/test_repair_settings.py
@@ -414,6 +414,34 @@ def test_the_ssh_login_is_read_from_its_own_table() -> None:
     assert (ssh.user, ssh.binary) == ("admin", "/usr/bin/ssh")
 
 
+#: The rule the ssh program's refusal states, word for word.
+BINARY_RULE = "must name a program: not empty, and without control characters (NUL included)"
+
+
+@pytest.mark.parametrize(
+    "binary",
+    [
+        "",
+        "ssh" + chr(0) + "x",
+        "ssh" + chr(0x1B) + "x",
+        "/usr/bin/ssh" + chr(0x0A),
+        "ssh" + chr(0x7F),
+        "ssh" + chr(0x9B),
+    ],
+    ids=["empty", "nul", "escape", "newline", "delete", "c1-csi"],
+)
+def test_an_ssh_program_that_is_empty_or_holds_a_control_character_is_refused_with_the_rule(binary: str) -> None:
+    # execve takes no NUL in a path: such a binary made the speaker shell raise instead of failing.
+    problems = _problems({}, ssh={"binary": binary})
+    assert "ssh.binary" in problems
+    assert BINARY_RULE in problems
+
+
+@pytest.mark.parametrize("binary", ["ssh", "/usr/bin/ssh", "/opt/my ssh/ssh", "/opt/ssh-" + chr(0xE9)])
+def test_an_ssh_program_name_or_path_is_taken(binary: str) -> None:
+    assert _settings({}, ssh={"binary": binary}).ssh.binary == binary
+
+
 @pytest.mark.parametrize("timeout", [4, 121], ids=["below-5", "above-120"])
 def test_an_ssh_timeout_outside_5_to_120_is_refused_by_its_key(timeout: int) -> None:
     assert "repair.clock.ssh_timeout_s" in _problems({"clock": {"ssh_timeout_s": timeout}})
diff --git a/tests/test_speaker_shell.py b/tests/test_speaker_shell.py
index c46c5db..9d08807 100644
--- a/tests/test_speaker_shell.py
+++ b/tests/test_speaker_shell.py
@@ -15,7 +15,8 @@ import pytest
 from soundtouch_watchdog.adapters.config.watchdog import SshSettings
 from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
 from soundtouch_watchdog.adapters.process import OVER_CAP, TIMED_OUT
-from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, ShellResult, SpeakerShell
+from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, HostKeyChanged, ShellResult, SpeakerShell
+from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress
 
 if TYPE_CHECKING:
     from pathlib import Path
@@ -31,6 +32,9 @@ KEY_CHANGED = (
 )
 
 
+SPEAKER = SpeakerAddress("192.0.2.11")
+
+
 def _stand_in(tmp_path: Path, body: str) -> SshSettings:
     program = tmp_path / "ssh"
     program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
@@ -40,13 +44,13 @@ def _stand_in(tmp_path: Path, body: str) -> SshSettings:
 
 def _run(tmp_path: Path, body: str, *, timeout_s: float = 10) -> ShellResult:
     shell = SpeakerShell(_stand_in(tmp_path, body), state_dir=tmp_path)
-    return shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=timeout_s)
+    return shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=timeout_s)
 
 
 def test_the_command_line_is_the_hardened_one_with_the_callers_command_last(tmp_path: Path) -> None:
     commands = RecordingCommands()
     SpeakerShell(SshSettings(user="admin"), state_dir=tmp_path, run=commands).run(
-        "192.0.2.11", "iw dev wlan0 link", timeout_s=7
+        SPEAKER, "iw dev wlan0 link", timeout_s=7
     )
     (call,) = commands.calls
     assert call.timeout_s == 7
@@ -81,14 +85,15 @@ def test_what_the_remote_command_printed_comes_back_with_exit_code_zero(tmp_path
     line = "Connected to f0:f0:00:00:00:01 (on wlan0)"
     result = _run(tmp_path, f"echo '{line}'")
     # With nothing on stderr, the one-line detail is the end of stdout, as for any other exit code.
-    assert result == ShellResult(returncode=0, stdout=f"{line}\n", detail=line)
+    assert result == ShellResult(end=RunEnd.EXITED, returncode=0, stdout=f"{line}\n", detail=line)
     assert result.ok
 
 
 def test_a_refused_login_is_exit_255_with_the_end_of_stderr_and_no_fix(tmp_path: Path) -> None:
     result = _run(tmp_path, "echo 'ssh: connect to host 192.0.2.11 port 22: Connection refused' >&2; exit 255")
-    assert (result.returncode, result.host_key_changed, result.fix) == (255, False, None)
+    assert (result.returncode, result.host_key_changed, result.host_key) == (255, False, None)
     assert result.detail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
+    assert result.stderr_tail == "ssh: connect to host 192.0.2.11 port 22: Connection refused"
     assert not result.ok
 
 
@@ -97,14 +102,16 @@ def test_a_changed_host_key_is_named_with_the_command_that_forgets_the_old_one(t
     result = _run(tmp_path, f"cat {tmp_path / 'key-changed'} >&2; exit 255")
     assert (result.returncode, result.host_key_changed, result.detail) == (255, True, "ssh host key changed")
     forget = f"ssh-keygen -R 192.0.2.11 -f {tmp_path / 'known_hosts'}"
-    assert result.fix == f"the speaker's ssh host key changed; if it was reset, run: {forget}"
+    assert result.host_key == HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
+    assert (result.end, result.stdout) == (RunEnd.EXITED, "")
+    assert result.stderr_tail.endswith("@ Host key verification failed.")
 
 
 def test_an_ssh_that_floods_its_output_is_stopped_at_the_cap(tmp_path: Path) -> None:
     started = time.monotonic()
     # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
     result = _run(tmp_path, "head -c 16777216 /dev/zero", timeout_s=30)
-    assert (result.returncode, result.stdout) == (OVER_CAP, "")
+    assert (result.end, result.returncode, result.stdout) == (RunEnd.OVER_CAP, OVER_CAP, "")
     assert result.detail.endswith("output over the cap (stdout, 65536 bytes)")
     assert time.monotonic() - started < 5
 
@@ -112,7 +119,7 @@ def test_an_ssh_that_floods_its_output_is_stopped_at_the_cap(tmp_path: Path) ->
 def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
     started = time.monotonic()
     result = _run(tmp_path, "exec sleep 60", timeout_s=1)
-    assert result.returncode == TIMED_OUT
+    assert (result.end, result.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)
     assert time.monotonic() - started < 10
 
 
@@ -120,8 +127,8 @@ def test_an_ssh_that_cannot_be_started_is_exit_126_with_the_reason(tmp_path: Pat
     directory = tmp_path / "ssh-dir"
     directory.mkdir()
     shell = SpeakerShell(SshSettings(binary=str(directory)), state_dir=tmp_path)
-    result = shell.run("192.0.2.11", "iw dev wlan0 link", timeout_s=5)
-    assert result.returncode == CANNOT_EXECUTE
+    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
+    assert (result.end, result.returncode, result.stdout) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, "")
     assert result.detail.startswith(f"{directory}: cannot be started: ")
 
 
@@ -129,6 +136,50 @@ def test_the_known_hosts_is_kept_beside_the_state_file(tmp_path: Path) -> None:
     assert SpeakerShell(SshSettings(), state_dir=tmp_path).known_hosts == tmp_path / "known_hosts"
 
 
-def test_a_state_directory_ssh_would_read_as_another_path_is_refused(tmp_path: Path) -> None:
-    with pytest.raises(ValueError, match="percent sign"):
-        SpeakerShell(SshSettings(), state_dir=tmp_path / "100%")
+def test_a_state_directory_ssh_would_read_as_another_path_never_reaches_ssh(tmp_path: Path) -> None:
+    # Built without raising, so serve can hold one shell while nothing runs ssh; the settings refuse
+    # such a state directory while anything that runs ssh is live, and each call refuses it here.
+    commands = RecordingCommands()
+    shell = SpeakerShell(SshSettings(), state_dir=tmp_path / "100%", run=commands)
+    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
+    assert commands.calls == []
+    assert (result.end, result.returncode, result.ok) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, False)
+    assert "percent sign" in result.detail
+    assert result.stderr_tail == result.detail
+
+
+def test_a_missing_ssh_program_ends_as_not_found(tmp_path: Path) -> None:
+    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "no-ssh")), state_dir=tmp_path)
+    result = shell.run(SPEAKER, "iw dev wlan0 link", timeout_s=5)
+    assert (result.end, result.returncode, result.stdout, result.ok) == (RunEnd.NOT_FOUND, 127, "", False)
+
+
+@pytest.mark.parametrize("code", [124, 125, 126, 127, 255])
+def test_a_remote_command_s_own_exit_status_ends_as_exited(tmp_path: Path, code: int) -> None:
+    # The remote side's status rides through ssh unchanged: only end tells it from a local outcome.
+    result = _run(tmp_path, f"echo 'sh: ntpd: not found' >&2; exit {code}")
+    assert (result.end, result.returncode, result.host_key_changed) == (RunEnd.EXITED, code, False)
+
+
+def test_the_stderr_tail_is_taken_from_stderr_never_from_stdout(tmp_path: Path) -> None:
+    # A Wi-Fi probe prints the SSID on stdout: what a sample stores as its error must not hold it.
+    result = _run(tmp_path, "echo 'SSID: Example-SSID'; exit 1")
+    assert result.stderr_tail == ""
+    # The detail keeps its rule: the end of stderr, or of stdout when stderr is empty.
+    assert result.detail == "SSID: Example-SSID"
+
+
+def test_the_stderr_tail_is_one_line_of_at_most_200_characters_ending_where_stderr_ends(tmp_path: Path) -> None:
+    noisy = "printf 'x%.0s' $(seq 1 500) >&2; echo 'the end' >&2"
+    result = _run(tmp_path, f"echo 'SSID: Example-SSID'; {noisy}; exit 1")
+    assert len(result.stderr_tail) <= 200
+    assert "\n" not in result.stderr_tail
+    assert result.stderr_tail.endswith("the end")
+    assert "Example-SSID" not in result.stderr_tail
+
+
+@pytest.mark.parametrize("end", [end for end in RunEnd if end is not RunEnd.EXITED])
+def test_only_a_call_that_ran_to_its_end_with_status_0_is_ok(end: RunEnd) -> None:
+    assert ShellResult(end=RunEnd.EXITED, returncode=0).ok
+    assert not ShellResult(end=end, returncode=0).ok
+    assert not ShellResult(end=RunEnd.EXITED, returncode=1).ok
diff --git a/tests/test_ssh_clock.py b/tests/test_ssh_clock.py
index c15d158..9e8246f 100644
--- a/tests/test_ssh_clock.py
+++ b/tests/test_ssh_clock.py
@@ -20,11 +20,12 @@ from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, Ss
 from soundtouch_watchdog.adapters.memory.clock import RecordingClockSetter, RecordingCommands
 from soundtouch_watchdog.adapters.process import NOT_FOUND, OVER_CAP, TIMED_OUT
 from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader
-from soundtouch_watchdog.adapters.speaker.ssh import known_hosts_problem
+from soundtouch_watchdog.adapters.speaker.ssh import CANNOT_EXECUTE, SpeakerShell, known_hosts_problem
 from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
 from soundtouch_watchdog.application.install_ports import CommandResult
 from soundtouch_watchdog.domain.clock_repair import ClockReading, ClockSetAttempt
 from soundtouch_watchdog.domain.readings import DeviceRef
+from soundtouch_watchdog.domain.shell import RunEnd
 
 if TYPE_CHECKING:
     from collections.abc import Callable
@@ -36,8 +37,6 @@ LIMITS = Timeouts()
 FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
 DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
 ROUTE = "default via 192.0.2.1 dev eth0 proto dhcp src 192.0.2.50 metric 100\n"
-#: The exit status of an attempt whose ssh could not be started at all (a shell's "cannot execute").
-CANNOT_EXECUTE = 126
 
 
 def _setter(
@@ -47,7 +46,13 @@ def _setter(
     *,
     ssh: SshSettings | None = None,
 ) -> SshClockSetter:
-    return SshClockSetter(settings or ClockRepairSettings(), ssh=ssh or SshSettings(), state_dir=tmp_path, run=commands)
+    shell = SpeakerShell(ssh or SshSettings(), state_dir=tmp_path, run=commands)
+    return SshClockSetter(settings or ClockRepairSettings(), speaker_shell=shell, run=commands)
+
+
+def _real(settings: ClockRepairSettings, *, ssh: SshSettings, state_dir: Path) -> SshClockSetter:
+    # The production runner on both paths: the shell's ssh and the gateway lookup start real programs.
+    return SshClockSetter(settings, speaker_shell=SpeakerShell(ssh, state_dir=state_dir))
 
 
 def _ssh_calls(commands: RecordingCommands) -> list[tuple[str, ...]]:
@@ -220,8 +225,11 @@ def _split_as_pasted(command: str) -> list[str]:
 def test_a_state_directory_ssh_would_read_differently_is_refused(tmp_path: Path, spelling: str, what: str) -> None:
     state_dir = tmp_path / spelling
     assert what in known_hosts_problem(state_dir)
-    with pytest.raises(ValueError, match="UserKnownHostsFile"):
-        SshClockSetter(ClockRepairSettings(), ssh=SshSettings(), state_dir=state_dir, run=RecordingCommands())
+    commands = RecordingCommands()
+    attempt = _setter(state_dir, commands).set_from("192.0.2.11", "192.0.2.1")
+    assert _ssh_calls(commands) == []
+    assert (attempt.end, attempt.returncode, attempt.ok) == (RunEnd.NOT_STARTABLE, CANNOT_EXECUTE, False)
+    assert "UserKnownHostsFile" in attempt.detail
 
 
 @pytest.mark.parametrize("spelling", ["plain", "a b", "a$b", "a~b", "a'b", "a\\b"], ids=repr)
@@ -236,6 +244,52 @@ def test_any_other_failure_carries_no_fix(tmp_path: Path) -> None:
     assert attempt.fix is None
 
 
+@pytest.mark.parametrize(
+    "address",
+    ["-oProxyCommand=x", "192.0.2.11\n", " 192.0.2.11", "", "fe80::1%eth0", "2001:DB8::5"],
+    ids=["option", "newline", "blank", "empty", "scope-id", "not-canonical"],
+)
+def test_an_address_ssh_may_not_be_given_never_reaches_ssh(tmp_path: Path, address: str) -> None:
+    commands = RecordingCommands()
+    attempt = _setter(tmp_path, commands).set_from(address, "192.0.2.1")
+    assert commands.calls == []
+    assert (attempt.source, attempt.end, attempt.returncode) == ("192.0.2.1", RunEnd.NOT_STARTABLE, CANNOT_EXECUTE)
+    assert attempt.detail == "the speaker's address is not an IP address in canonical form, so ssh is not given it"
+    assert attempt.fix is None
+
+
+@pytest.mark.parametrize(
+    "answer",
+    [
+        CommandResult(returncode=TIMED_OUT, stderr="ssh: no answer within 30 s", end=RunEnd.TIMED_OUT),
+        CommandResult(returncode=127, stderr="sh: ntpd: not found"),
+        CommandResult(returncode=NOT_FOUND, stderr="ssh: command not found", end=RunEnd.NOT_FOUND),
+    ],
+    ids=["timed-out", "remote-127", "not-found"],
+)
+def test_the_attempt_keeps_how_the_call_ended(tmp_path: Path, answer: CommandResult) -> None:
+    commands = RecordingCommands(answers={"ssh": answer})
+    attempt = _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
+    assert (attempt.end, attempt.returncode, attempt.detail) == (answer.end, answer.returncode, answer.stderr)
+
+
+@pytest.mark.os_linux
+def test_the_setter_runs_ssh_through_the_shell_it_is_given(tmp_path: Path) -> None:
+    # The shell's own login and known_hosts: the setter builds no shell of its own.
+    words = tmp_path / "words"
+    stand_in = tmp_path / "given-ssh"
+    stand_in.write_text(f'#!/bin/sh\necho "$@" > {words}\n', encoding="utf-8")
+    stand_in.chmod(0o755)
+    shell = SpeakerShell(SshSettings(user="admin", binary=str(stand_in)), state_dir=tmp_path / "given")
+    attempt = SshClockSetter(ClockRepairSettings(), speaker_shell=shell, run=RecordingCommands()).set_from(
+        "192.0.2.11", "192.0.2.1"
+    )
+    assert attempt.ok
+    said = words.read_text(encoding="utf-8")
+    assert f'UserKnownHostsFile="{tmp_path / "given" / "known_hosts"}"' in said
+    assert said.endswith("admin@192.0.2.11 ntpd -q -n -p 192.0.2.1\n")
+
+
 def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
     # A speaker on flaky Wi-Fi once held ssh past ConnectTimeout; only the subprocess timeout ends it.
     stand_in = tmp_path / "ssh"
@@ -244,8 +298,8 @@ def test_a_stalled_ssh_is_cut_off_by_the_timeout(tmp_path: Path) -> None:
     settings = ClockRepairSettings.model_construct(ssh_timeout_s=1)
     started = time.monotonic()
     ssh = SshSettings(binary=str(stand_in))
-    attempt = SshClockSetter(settings, ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
-    assert attempt.returncode == TIMED_OUT
+    attempt = _real(settings, ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    assert (attempt.end, attempt.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)
     assert time.monotonic() - started < 10
 
 
@@ -255,8 +309,8 @@ def test_an_ssh_that_floods_its_output_is_a_failed_attempt_stopped_at_the_cap(tm
     stand_in.write_text("#!/bin/sh\nhead -c 16777216 /dev/zero\n", encoding="utf-8")
     stand_in.chmod(0o755)
     ssh = SshSettings(binary=str(stand_in))
-    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
-    assert (attempt.returncode, attempt.ok) == (OVER_CAP, False)
+    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    assert (attempt.end, attempt.returncode, attempt.ok) == (RunEnd.OVER_CAP, OVER_CAP, False)
     assert attempt.detail.endswith("output over the cap (stdout, 65536 bytes)")
 
 
@@ -293,8 +347,9 @@ def test_a_watchdog_ssh_binary_that_cannot_be_started_is_a_failed_attempt(
 ) -> None:
     stand_in = make(tmp_path / "ssh")
     ssh = SshSettings(binary=str(stand_in))
-    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
     assert (attempt.source, attempt.returncode, attempt.ok) == ("192.0.2.1", CANNOT_EXECUTE, False)
+    assert attempt.end is RunEnd.NOT_STARTABLE
     assert attempt.detail == f"{stand_in}: cannot be started: {os.strerror(code)}"
 
 
@@ -302,7 +357,7 @@ def test_the_detail_of_an_unstartable_ssh_stays_one_bounded_line(tmp_path: Path)
     stand_in = _a_directory(tmp_path / ("d" * 120))
     stand_in = _a_directory(stand_in / ("e" * 120))
     ssh = SshSettings(binary=str(stand_in))
-    attempt = SshClockSetter(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
+    attempt = _real(ClockRepairSettings(), ssh=ssh, state_dir=tmp_path).set_from("192.0.2.11", "192.0.2.1")
     assert attempt.returncode == CANNOT_EXECUTE
     assert len(attempt.detail) <= 200
     assert "\n" not in attempt.detail
@@ -360,7 +415,7 @@ def test_an_ip_on_the_path_that_cannot_be_started_is_no_gateway(
     # The only ip on PATH is unusable, so execvp reports this errno rather than a missing file.
     monkeypatch.setenv("PATH", str(bin_dir))
     settings = ClockRepairSettings(ntp_servers=("192.0.2.5",))
-    assert SshClockSetter(settings, ssh=SshSettings(), state_dir=tmp_path).sources() == ("192.0.2.5", "pool.ntp.org")
+    assert _real(settings, ssh=SshSettings(), state_dir=tmp_path).sources() == ("192.0.2.5", "pool.ntp.org")
 
 
 def test_the_fallback_server_follows_the_settings_and_empty_means_none(tmp_path: Path) -> None:
diff --git a/tests/test_systemd_host.py b/tests/test_systemd_host.py
index 992046c..3717ded 100644
--- a/tests/test_systemd_host.py
+++ b/tests/test_systemd_host.py
@@ -73,6 +73,7 @@ from soundtouch_watchdog.application.state import FailingPasses
 from soundtouch_watchdog.application.systemd_unit import DROPIN_NAME, RunIdentity, render_dropin, service_sandbox
 from soundtouch_watchdog.application.unit_status import MINIMUM_SYSTEMD, systemd_version
 from soundtouch_watchdog.domain.account_repair import latch_words
+from soundtouch_watchdog.domain.shell import RunEnd
 
 if TYPE_CHECKING:
     from collections.abc import Iterator, Mapping, Sequence
@@ -129,6 +130,18 @@ def test_the_runner_ends_a_command_that_runs_too_long_as_124() -> None:
     assert result.returncode == TIMED_OUT
 
 
+def test_the_runner_says_how_each_command_ended(tmp_path: Path) -> None:
+    exited = run_command([sys.executable, "-c", "import sys; sys.exit(127)"], timeout_s=120)
+    missing = run_command([str(tmp_path / "no-such-command")], timeout_s=120)
+    started = time.monotonic()
+    slow = run_command([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.5)
+    assert time.monotonic() - started < 10
+    # A command's own 127 is its exit status; only the runner's own 127 and 124 end otherwise.
+    assert (exited.end, exited.returncode) == (RunEnd.EXITED, 127)
+    assert (missing.end, missing.returncode) == (RunEnd.NOT_FOUND, NOT_FOUND)
+    assert (slow.end, slow.returncode) == (RunEnd.TIMED_OUT, TIMED_OUT)
+
+
 #: A child that prints the environment it was started in, as JSON.
 _PRINT_ENVIRONMENT = "import json, os; print(json.dumps(dict(os.environ)))"
 
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_clock_repair_pass.py tests/test_clock_repair_plan.py tests/test_domain_shell.py tests/test_process_bounded.py tests/test_repair_settings.py tests/test_speaker_shell.py tests/test_ssh_clock.py tests/test_systemd_host.py -q -p no:cacheprovider`

Expected: `14 errors` during collection (`No module named 'soundtouch_watchdog.domain.shell'`, `cannot import name 'HostKeyChanged'`). The assertion-level RED is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/domain/shell.py`:

```python
"""How a command run on this host ended, and the speaker address ssh may be given.

Pure values shared by the runners that start programs (``adapters/process.py``), the speaker shell
that runs ssh (``adapters/speaker/ssh.py``) and the rules that judge what such a call means (the
clock repair's "did ssh get in"). A runner's exit code alone cannot say how a call ended: ssh
passes the remote command's own status through, so a remote 127 has the same number as "no ssh
program here". :class:`RunEnd` says it apart from that number, defined once, here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv6Address, ip_address

__all__ = ["RunEnd", "SpeakerAddress"]


class RunEnd(StrEnum):
    """How one run of a program ended, as the runner that started it saw it.

    Attributes:
        EXITED: The program ran to its end; its exit code is its own (for ssh: ssh's own 255, or the
            remote command's status, which ssh passes through).
        TIMED_OUT: The runner cut it off at its time bound.
        OVER_CAP: The runner killed it for printing past a cap on its output.
        NOT_STARTABLE: The program exists but could not be started (no execute bit, a directory,
            an ``execve`` refusal), or the caller refused to start it.
        NOT_FOUND: No such program.
    """

    EXITED = "exited"
    TIMED_OUT = "timed-out"
    OVER_CAP = "over-cap"
    NOT_STARTABLE = "not-startable"
    NOT_FOUND = "not-found"


@dataclass(frozen=True, slots=True)
class SpeakerAddress:
    """A speaker's IP address as ssh may be given it: ``user@<text>`` and ``ssh-keygen -R <text>``.

    The only constructor parses: the text must be an IP address ``ipaddress`` accepts, written in
    its canonical form, with no IPv6 scope id. A value starting with ``-`` would reach ssh as an
    option, a blank or a newline as a second word, and a scope id is free text after the ``%``;
    the canonical form makes one address one spelling, as ``known_hosts`` keys it.

    Attributes:
        text: The address, exactly as ssh is given it.

    Raises:
        ValueError: ``text`` is no IP address, carries a scope id or is not in canonical form;
            the message shows the value only as its ``repr``.

    Examples:
        >>> SpeakerAddress("192.0.2.5").text
        '192.0.2.5'
        >>> SpeakerAddress("2001:db8::5").text
        '2001:db8::5'
        >>> SpeakerAddress("-oProxyCommand=x")
        Traceback (most recent call last):
        ...
        ValueError: not an IP address: '-oProxyCommand=x'
        >>> SpeakerAddress("2001:DB8::5")
        Traceback (most recent call last):
        ...
        ValueError: not an IP address in canonical form: '2001:DB8::5'
    """

    text: str

    def __post_init__(self) -> None:
        """Refuse any text ssh must not be given as a speaker's address."""
        try:
            parsed = ip_address(self.text)
        except ValueError:
            # ipaddress's own message repeats the value with str(), not repr(): a newline would show.
            msg = f"not an IP address: {self.text!r}"
            raise ValueError(msg) from None
        if isinstance(parsed, IPv6Address) and parsed.scope_id is not None:
            msg = f"an IPv6 scope id is not taken: {self.text!r}"
            raise ValueError(msg)
        if str(parsed) != self.text:
            msg = f"not an IP address in canonical form: {self.text!r}"
            raise ValueError(msg)
```

Patch `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`, `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/adapters/memory/clock.py`, `src/soundtouch_watchdog/adapters/process.py`, `src/soundtouch_watchdog/adapters/speaker/ssh.py`, `src/soundtouch_watchdog/adapters/speaker/ssh_clock.py`, `src/soundtouch_watchdog/application/install_ports.py`, `src/soundtouch_watchdog/application/ports.py`, `src/soundtouch_watchdog/composition/__init__.py`, `src/soundtouch_watchdog/domain/clock_repair.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
index 36602c3..5c01c47 100644
--- a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
+++ b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
@@ -16,5 +16,5 @@
 user = "root"
 
 # Purpose: The ssh client program, a name found on PATH or an absolute path
-# Type: string
+# Type: string, not empty, without control characters (NUL included)
 binary = "ssh"
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index aa2c867..56f6927 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -58,7 +58,7 @@ from soundtouch_watchdog.domain.message_part import MessagePart
 from soundtouch_watchdog.domain.policy import AlertPolicy, UnreachableScope
 from soundtouch_watchdog.domain.repair_types import RepairMode, RepairPlanSettings, ServiceOrigin
 from soundtouch_watchdog.domain.routing import MessageRouting, NotifierSwitches
-from soundtouch_watchdog.domain.text import exception_text, strip_control_characters
+from soundtouch_watchdog.domain.text import exception_text, is_control_character, strip_control_characters
 from soundtouch_watchdog.domain.wedge_repair import WedgePolicy
 
 from .text_fields import text_only
@@ -517,6 +517,8 @@ class NtfySettings(BaseModel, frozen=True, extra="forbid", hide_input_in_errors=
         return bool(self.topic)
 
 
+#: The rule ``[watchdog.ssh] binary`` is refused by, word for word as its validator applies it.
+_SSH_BINARY_RULE = "must name a program: not empty, and without control characters (NUL included)"
 #: The keys ``[watchdog.ssh]`` took over from ``[watchdog.repair.clock]``, with their new names.
 _MOVED_TO_SSH = MappingProxyType({"ssh_user": "user", "ssh_binary": "binary"})
 
@@ -537,7 +539,9 @@ class SshSettings(BaseModel, frozen=True, extra="forbid"):
     line as ``user@address``, so it must be a plain user name: letters, digits, '.' and '-',
     starting with a letter or digit (ssh would read a leading '-' as an option), at most 253
     characters. ``binary`` is a program name found on ``PATH``,
-    or an absolute path; ``self-check`` looks it up while something that runs ssh is live.
+    or an absolute path; ``self-check`` looks it up while something that runs ssh is live. It is
+    refused when empty or holding a control character: ``execve`` cannot take a NUL in a path, and
+    a call that could not start ssh must fail as one, not raise.
     """
 
     user: str = "root"
@@ -550,6 +554,13 @@ class SshSettings(BaseModel, frozen=True, extra="forbid"):
             raise ValueError(f"must be a user name of {_SHELL_SAFE_NAME_RULE}: it is passed to ssh")
         return value
 
+    @field_validator("binary")
+    @classmethod
+    def _program_name(cls, value: str) -> str:
+        if not value or any(is_control_character(character) for character in value):
+            raise ValueError(_SSH_BINARY_RULE)
+        return value
+
 
 class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
     """How a ``clock-reset`` repair reaches a speaker: ntpd over ssh, as ``[watchdog.ssh]`` logs in.
diff --git a/src/soundtouch_watchdog/adapters/memory/clock.py b/src/soundtouch_watchdog/adapters/memory/clock.py
index c1d439c..9525d08 100644
--- a/src/soundtouch_watchdog/adapters/memory/clock.py
+++ b/src/soundtouch_watchdog/adapters/memory/clock.py
@@ -19,10 +19,13 @@ from typing import TYPE_CHECKING
 from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, child_environment
 from soundtouch_watchdog.application.install_ports import CommandResult
 from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt
+from soundtouch_watchdog.domain.shell import RunEnd
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Mapping, Sequence
 
+    from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
+
 __all__ = ["KnownPrograms", "RecordedCommand", "RecordingClockSetter", "RecordingCommands"]
 
 
@@ -33,36 +36,42 @@ class RecordingClockSetter:
     Attributes:
         source_list: What :meth:`sources` answers.
         returncodes: The exit status per source; a source not named here succeeds (0).
+        ends: How the call to each source ended; a source not named here ran to its end.
         call_budget_s: What the setter says one call may take.
         sources_budget_s: What the setter says finding its sources may take.
         on_set: Called with the speaker's address and the source after each successful call; a
             test uses it to change the fake speaker's clock, as a real ntpd would.
         calls: Each call, as ``(ip, source)``, in order.
         made_for: Each state directory a maker built this setter for, in order (``build_testing``
-            records the one ``serve`` hands it, where the real setter keeps ``known_hosts``).
+            records the one ``serve``'s speaker shell keeps ``known_hosts`` in).
+        shells: Each speaker shell a maker was handed, whether or not it built this setter.
     """
 
     source_list: tuple[str, ...] = ("pool.ntp.org",)
     returncodes: Mapping[str, int] = field(default_factory=dict[str, int])
+    ends: Mapping[str, RunEnd] = field(default_factory=dict[str, RunEnd])
     call_budget_s: float = 30.0
     sources_budget_s: float = 0.0
     on_set: Callable[[str, str], None] | None = None
     calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
     made_for: list[Path] = field(default_factory=list[Path])
+    shells: list[SpeakerShell] = field(default_factory=list["SpeakerShell"])
 
     def sources(self) -> tuple[str, ...]:
         """The scripted sources."""
         return self.source_list
 
     def set_from(self, ip: str, source: str) -> ClockSetAttempt:
-        """Record the call and answer with the scripted exit status."""
+        """Record the call and answer with the scripted exit status and end."""
         self.calls.append((ip, source))
         returncode = self.returncodes.get(source, 0)
-        if returncode == 0 and self.on_set is not None:
-            self.on_set(ip, source)
-        return ClockSetAttempt(
-            source=source, returncode=returncode, detail="" if returncode == 0 else "scripted failure"
+        end = self.ends.get(source, RunEnd.EXITED)
+        attempt = ClockSetAttempt(
+            source=source, returncode=returncode, detail="" if returncode == 0 else "scripted failure", end=end
         )
+        if attempt.ok and self.on_set is not None:
+            self.on_set(ip, source)
+        return attempt
 
 
 @dataclass(frozen=True, slots=True)
diff --git a/src/soundtouch_watchdog/adapters/process.py b/src/soundtouch_watchdog/adapters/process.py
index f36a38c..9456afa 100644
--- a/src/soundtouch_watchdog/adapters/process.py
+++ b/src/soundtouch_watchdog/adapters/process.py
@@ -25,6 +25,7 @@ from types import MappingProxyType
 from typing import IO, TYPE_CHECKING, Protocol
 
 from soundtouch_watchdog.application.install_ports import CommandResult
+from soundtouch_watchdog.domain.shell import RunEnd
 
 if TYPE_CHECKING:
     from collections.abc import Mapping, Sequence
@@ -42,7 +43,7 @@ __all__ = [
     "run_command",
 ]
 
-#: The exit code reported for a command that could not be started (as a shell reports it).
+#: The exit code reported for a command that could not be found (as a shell reports it).
 NOT_FOUND = 127
 #: The exit code reported for a command that ran past its ``timeout_s`` (as timeout(1)).
 TIMED_OUT = 124
@@ -145,7 +146,8 @@ def run_command(
         timeout_s: How long it may run; every caller names its own bound.
 
     Returns:
-        Its exit code and output; 127 when it could not be started, 124 when it ran too long.
+        Its exit code, its output and how it ended: ``NOT_FOUND`` with 127 when it could not be
+        found, ``TIMED_OUT`` with 124 when it ran too long, else ``EXITED`` with its own code.
     """
     try:
         # Every word is a validated account name, a unit name, a fixed property or a path
@@ -162,9 +164,9 @@ def run_command(
             timeout=timeout_s,
         )
     except FileNotFoundError:
-        return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found")
+        return _not_found(argv)
     except subprocess.TimeoutExpired:
-        return CommandResult(returncode=TIMED_OUT, stderr=f"{argv[0]}: no answer within {timeout_s:g} s")
+        return _timed_out(argv, timeout_s)
     return CommandResult(returncode=done.returncode, stdout=done.stdout, stderr=done.stderr)
 
 
@@ -190,8 +192,10 @@ def run_bounded(
         caps: The most bytes of stdout and of stderr kept; one more stops the command.
 
     Returns:
-        Its exit code and output; 127 when it could not be found, 124 when it ran too long, 125
-        when it printed past a cap. The last two carry only a line naming the bound on stderr.
+        Its exit code, its output and how it ended: ``NOT_FOUND`` with 127 when it could not be
+        found, ``TIMED_OUT`` with 124 when it ran too long, ``OVER_CAP`` with 125 when it printed
+        past a cap, else ``EXITED`` with its own code. The runner's own ends carry only a line
+        naming the reason on stderr.
 
     Raises:
         OSError: The program exists but cannot be started (no execute bit, a directory, no ``#!``
@@ -207,7 +211,7 @@ def run_bounded(
             env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
         )
     except FileNotFoundError:
-        return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found")
+        return _not_found(argv)
     deadline = time.monotonic() + timeout_s
     try:
         drained = _drain(_pipe(child.stdout), _pipe(child.stderr), caps=caps, deadline=deadline)
@@ -215,12 +219,23 @@ def run_bounded(
     finally:
         _end(child)
     if drained.over:
-        return CommandResult(returncode=OVER_CAP, stderr=f"{argv[0]}: output over the cap ({drained.over})")
+        over = f"{argv[0]}: output over the cap ({drained.over})"
+        return CommandResult(returncode=OVER_CAP, stderr=over, end=RunEnd.OVER_CAP)
     if exited is None:
-        return CommandResult(returncode=TIMED_OUT, stderr=f"{argv[0]}: no answer within {timeout_s:g} s")
+        return _timed_out(argv, timeout_s)
     return CommandResult(returncode=exited, stdout=_text(drained.stdout), stderr=_text(drained.stderr))
 
 
+def _not_found(argv: Sequence[str]) -> CommandResult:
+    # One text for both runners: install-service and the speaker shell name a missing program alike.
+    return CommandResult(returncode=NOT_FOUND, stderr=f"{argv[0]}: command not found", end=RunEnd.NOT_FOUND)
+
+
+def _timed_out(argv: Sequence[str], timeout_s: float) -> CommandResult:
+    stderr = f"{argv[0]}: no answer within {timeout_s:g} s"
+    return CommandResult(returncode=TIMED_OUT, stderr=stderr, end=RunEnd.TIMED_OUT)
+
+
 @dataclass(frozen=True, slots=True)
 class _Drained:
     stdout: bytes
diff --git a/src/soundtouch_watchdog/adapters/speaker/ssh.py b/src/soundtouch_watchdog/adapters/speaker/ssh.py
index acad560..207eaa7 100644
--- a/src/soundtouch_watchdog/adapters/speaker/ssh.py
+++ b/src/soundtouch_watchdog/adapters/speaker/ssh.py
@@ -5,15 +5,16 @@ password, so the command line re-enables ``ssh-rsa``, never prompts (``BatchMode
 user ssh configuration (``-F /dev/null``). A speaker's host key is learnt on first contact into a
 ``known_hosts`` beside the state file and checked from then on; ssh reads that path in a quoted
 option value, so a state directory ssh would read as something else is refused
-(:func:`known_hosts_problem`). ``ConnectTimeout`` covers only the connect and the banner, so a
+(:func:`known_hosts_problem`): every call through such a shell ends ``NOT_STARTABLE`` without
+starting ssh. ``ConnectTimeout`` covers only the connect and the banner, so a
 speaker that stalls later is cut off by the keep-alives and, at the latest, by the caller's
 timeout; what ssh prints is capped (:func:`~soundtouch_watchdog.adapters.process.run_bounded`).
 
 The command line runs argv-only, never through a shell on this host. Its words are the program,
 ``[watchdog.ssh] binary``, which is free-form; fixed options; the ``known_hosts`` path; the
 validated ``user`` of :class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings` joined to
-the speaker's address; and the caller's command, which the speaker's shell runs, so each caller
-validates the words it puts in it.
+the speaker's address, a parsed :class:`~soundtouch_watchdog.domain.shell.SpeakerAddress`; and the
+caller's command, which the speaker's shell runs, so each caller validates the words it puts in it.
 """
 
 from __future__ import annotations
@@ -22,6 +23,7 @@ from dataclasses import dataclass
 from typing import TYPE_CHECKING
 
 from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded
+from soundtouch_watchdog.domain.shell import RunEnd
 from soundtouch_watchdog.domain.text import strip_control_characters
 
 if TYPE_CHECKING:
@@ -29,11 +31,12 @@ if TYPE_CHECKING:
 
     from soundtouch_watchdog.adapters.config.watchdog import SshSettings
     from soundtouch_watchdog.application.install_ports import CommandResult
+    from soundtouch_watchdog.domain.shell import SpeakerAddress
 
-__all__ = ["CANNOT_EXECUTE", "ShellResult", "SpeakerShell", "known_hosts_problem"]
+__all__ = ["CANNOT_EXECUTE", "HostKeyChanged", "ShellResult", "SpeakerShell", "known_hosts_problem"]
 
-#: The exit status of a call whose ssh could not be started at all (as a shell reports a file it
-#: cannot execute).
+#: The exit status reported beside ``RunEnd.NOT_STARTABLE``: a call whose ssh could not be started
+#: at all (as a shell reports a file it cannot execute).
 CANNOT_EXECUTE = 126
 _HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"
 _KEY_CHANGED = "ssh host key changed"
@@ -59,32 +62,53 @@ _SSH_OPTIONS = (
 )
 
 
+@dataclass(frozen=True, slots=True)
+class HostKeyChanged:
+    """ssh refused because the speaker's host key is not the one it learnt.
+
+    Attributes:
+        fix: The sentence naming the command that forgets the old key.
+    """
+
+    fix: str
+
+
 @dataclass(frozen=True, slots=True, kw_only=True)
 class ShellResult:
     """What one ssh call to a speaker did.
 
     Attributes:
-        returncode: ssh's exit status: the remote command's own, 255 when ssh could not get in,
-            124 when it ran out of time, 125 when it printed past its cap, 126 when it could not be
-            started, 127 when no such program exists.
-        stdout: What the remote command printed, at most the cap; empty for 124 and 125.
+        end: How the call ended. ``EXITED``: ssh ran to its end, and ``returncode`` is ssh's own
+            (255 when it could not get in) or the remote command's, which ssh passes through.
+            ``TIMED_OUT``, ``OVER_CAP``, ``NOT_STARTABLE`` and ``NOT_FOUND``: this host ended it.
+        returncode: ssh's exit status for ``EXITED``; otherwise the code reported beside the end
+            (124, 125, :data:`CANNOT_EXECUTE`, 127), kept for reports.
+        stdout: What the remote command printed, at most the cap; empty unless ``end`` is
+            ``EXITED``, and empty for a changed host key.
+        stderr_tail: One line of stderr, at most 200 characters, its end kept; never taken from
+            stdout, which may hold what the remote command reads (an SSID). For a call this host
+            ended, the runner's own line naming why.
         detail: One line of what went wrong, at most 200 characters: the end of stderr (or of
             stdout when stderr is empty); for a changed host key, that it changed.
-        host_key_changed: ssh refused because the speaker's host key is not the one it learnt.
-        fix: For a changed host key, the sentence naming the command that forgets the old key;
-            ``None`` otherwise.
+        host_key: Set when ssh refused because the speaker's host key changed; ``None`` otherwise.
     """
 
+    end: RunEnd
     returncode: int
     stdout: str = ""
+    stderr_tail: str = ""
     detail: str = ""
-    host_key_changed: bool = False
-    fix: str | None = None
+    host_key: HostKeyChanged | None = None
 
     @property
     def ok(self) -> bool:
-        """ssh got in and the remote command exited 0."""
-        return self.returncode == 0
+        """ssh ran to its end and the remote command exited 0."""
+        return self.end is RunEnd.EXITED and self.returncode == 0
+
+    @property
+    def host_key_changed(self) -> bool:
+        """ssh refused because the speaker's host key is not the one it learnt."""
+        return self.host_key is not None
 
 
 class SpeakerShell:
@@ -93,15 +117,13 @@ class SpeakerShell:
     def __init__(self, ssh: SshSettings, *, state_dir: Path, run: TimedCommandRunner = run_bounded) -> None:
         """Keep the ssh login, the ``known_hosts`` in ``state_dir``, and ``run``, which a test replaces.
 
-        Raises:
-            ValueError: ssh would read the ``known_hosts`` path as another one
-                (:func:`known_hosts_problem`); the settings refuse such a state directory first.
+        A state directory ssh would read as another path (:func:`known_hosts_problem`) is not
+        refused here but on every call: ``serve`` holds one shell while nothing may run ssh, and
+        the settings refuse such a directory only while something that runs ssh is live.
         """
-        problem = known_hosts_problem(state_dir)
-        if problem:
-            raise ValueError(problem)
         self._ssh = ssh
         self._known_hosts = state_dir / "known_hosts"
+        self._problem = known_hosts_problem(state_dir)
         self._run = run
 
     @property
@@ -109,27 +131,29 @@ class SpeakerShell:
         """The file the speakers' host keys are learnt into and checked against."""
         return self._known_hosts
 
-    def run(self, ip: str, command: str, *, timeout_s: float) -> ShellResult:
-        """Run ``command`` on the speaker at ``ip``, within ``timeout_s``.
+    def run(self, address: SpeakerAddress, command: str, *, timeout_s: float) -> ShellResult:
+        """Run ``command`` on the speaker at ``address``, within ``timeout_s``.
 
         Args:
-            ip: The speaker's address.
+            address: The speaker's address.
             command: The command the speaker's shell runs; the caller has validated its words.
             timeout_s: The longest the whole call may take.
 
         Returns:
-            What the call did. Never raises for a failure: an ssh that cannot be started is exit
-            126 with the reason in ``detail``.
+            What the call did. Never raises for a failure: an ssh that cannot be started, or a
+            ``known_hosts`` path ssh would misread, ends ``NOT_STARTABLE`` with exit 126 and the
+            reason in ``detail``.
         """
-        argv = self._argv(ip, command)
+        if self._problem:
+            return _not_started(self._problem)
+        argv = self._argv(address.text, command)
         try:
             result = self._run(argv, timeout_s=timeout_s)
         except OSError as error:
             # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one
             # execve cannot run raises here, and a call never raises for a failure.
-            detail = _tail(f"{argv[0]}: cannot be started: {_reason(error)}")
-            return ShellResult(returncode=CANNOT_EXECUTE, detail=detail)
-        return self._result(ip, result)
+            return _not_started(f"{argv[0]}: cannot be started: {_reason(error)}")
+        return self._result(address.text, result)
 
     def _argv(self, ip: str, command: str) -> list[str]:
         # Quoted: ssh splits an unquoted value at a blank, and accept-new then writes the key to a
@@ -150,10 +174,20 @@ class SpeakerShell:
             # Quoted for this platform's shell, so the command pasted forgets the key in the file ssh
             # keeps it in.
             forget = pasteable_command(["ssh-keygen", "-R", ip, "-f", str(self._known_hosts)])
-            fix = f"the speaker's ssh host key changed; if it was reset, run: {forget}"
-            return ShellResult(returncode=result.returncode, detail=_KEY_CHANGED, host_key_changed=True, fix=fix)
+            host_key = HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
+            return ShellResult(
+                end=result.end,
+                returncode=result.returncode,
+                stderr_tail=_tail(result.stderr),
+                detail=_KEY_CHANGED,
+                host_key=host_key,
+            )
         return ShellResult(
-            returncode=result.returncode, stdout=result.stdout, detail=_tail(result.stderr or result.stdout)
+            end=result.end,
+            returncode=result.returncode,
+            stdout=result.stdout,
+            stderr_tail=_tail(result.stderr),
+            detail=_tail(result.stderr or result.stdout),
         )
 
 
@@ -186,6 +220,12 @@ def known_hosts_problem(state_dir: Path) -> str:
     )
 
 
+def _not_started(reason: str) -> ShellResult:
+    # This host's own line, so it is both what went wrong and the stderr tail: ssh printed nothing.
+    line = _tail(reason)
+    return ShellResult(end=RunEnd.NOT_STARTABLE, returncode=CANNOT_EXECUTE, stderr_tail=line, detail=line)
+
+
 def _reason(error: OSError) -> str:
     # The errno's text alone: str(error) would repeat the path, which the detail already names.
     return error.strerror or type(error).__name__
diff --git a/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py b/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
index 835047e..01850d5 100644
--- a/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
+++ b/src/soundtouch_watchdog/adapters/speaker/ssh_clock.py
@@ -1,8 +1,10 @@
 """Set a speaker's clock over ssh: ``ntpd -q -n -p <source>`` run on the speaker.
 
 The ssh call itself, its hardened command line, its ``known_hosts`` and its bounds, is the speaker
-shell's (:class:`~.ssh.SpeakerShell`); this module adds the ntpd command and where its time sources
-come from. Every word of that command is a validated setting
+shell's (:class:`~.ssh.SpeakerShell`), handed in by the composition root, which builds one shell
+for every ssh ``serve`` runs; this module adds the ntpd command and where its time sources come
+from. The speaker's address reaches ssh only once it parses as a
+:class:`~soundtouch_watchdog.domain.shell.SpeakerAddress`. Every word of the command is a validated setting
 (:class:`~soundtouch_watchdog.adapters.config.watchdog.ClockRepairSettings`), this host's default
 gateway (digits and dots only) or the configured ``fallback_server``.
 """
@@ -14,40 +16,38 @@ from typing import TYPE_CHECKING
 
 from soundtouch_watchdog.adapters.process import TimedCommandRunner, run_bounded
 from soundtouch_watchdog.domain.clock_repair import ClockSetAttempt
+from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress
 
-from .ssh import SpeakerShell
+from .ssh import CANNOT_EXECUTE
 
 if TYPE_CHECKING:
-    from pathlib import Path
+    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings
 
-    from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings
+    from .ssh import SpeakerShell
 
 __all__ = ["GATEWAY_TIMEOUT_S", "SshClockSetter"]
 
 #: How long ``ip route show default`` may take.
 GATEWAY_TIMEOUT_S = 5.0
 _GATEWAY = re.compile(r"default via (\d+\.\d+\.\d+\.\d+)", re.ASCII)
+_REFUSED_ADDRESS = "the speaker's address is not an IP address in canonical form, so ssh is not given it"
 
 
 class SshClockSetter:
     """Sets a speaker's clock by running ntpd on it over ssh, one source per call."""
 
     def __init__(
-        self,
-        settings: ClockRepairSettings,
-        *,
-        ssh: SshSettings,
-        state_dir: Path,
-        run: TimedCommandRunner = run_bounded,
+        self, settings: ClockRepairSettings, *, speaker_shell: SpeakerShell, run: TimedCommandRunner = run_bounded
     ) -> None:
-        """Keep the settings, a speaker shell logging in as ``ssh`` says, and ``run``, which a test replaces.
+        """Keep the settings, the speaker shell every ssh runs through, and ``run`` for the gateway lookup.
 
-        Raises:
-            ValueError: ssh would read the ``known_hosts`` in ``state_dir`` as another path
-                (:func:`~.ssh.known_hosts_problem`); the settings refuse such a state directory first.
+        Args:
+            settings: ``[watchdog.repair.clock]``: the servers and the ssh timeout.
+            speaker_shell: The speaker shell ``serve`` holds; its login and ``known_hosts`` are its own.
+            run: Runs ``ip route show default``; a test replaces it.
         """
         self._settings = settings
-        self._shell = SpeakerShell(ssh, state_dir=state_dir, run=run)
+        self._shell = speaker_shell
         self._run = run
 
     @property
@@ -75,14 +75,23 @@ class SshClockSetter:
             source: The time server, one of :meth:`sources`.
 
         Returns:
-            The attempt: ssh's exit status (255 when it could not get in, 124 when it ran out of
-            time, 125 when it printed past its cap, 126 when it could not be started, 127 when no
-            such program exists; otherwise the remote command's own) and one line
-            of what it said; for a changed host key, that it changed, and as its ``fix`` the
-            sentence naming the command that forgets the old one.
+            The attempt: how the call ended and its exit status, as
+            :attr:`~.ssh.ShellResult.end` and :attr:`~.ssh.ShellResult.returncode` say, and one
+            line of what it said; for a changed host key, that it changed, and as its ``fix`` the
+            sentence naming the command that forgets the old one. An ``ip`` that is no
+            :class:`~soundtouch_watchdog.domain.shell.SpeakerAddress` never reaches ssh: it ends
+            ``NOT_STARTABLE`` with exit 126.
         """
-        done = self._shell.run(ip, f"ntpd -q -n -p {source}", timeout_s=self.call_budget_s)
-        return ClockSetAttempt(source=source, returncode=done.returncode, detail=done.detail, fix=done.fix)
+        try:
+            address = SpeakerAddress(ip)
+        except ValueError:
+            # The value itself stays out of the detail: it went into no command, and it may be anything.
+            return ClockSetAttempt(
+                source=source, returncode=CANNOT_EXECUTE, detail=_REFUSED_ADDRESS, end=RunEnd.NOT_STARTABLE
+            )
+        done = self._shell.run(address, f"ntpd -q -n -p {source}", timeout_s=self.call_budget_s)
+        fix = None if done.host_key is None else done.host_key.fix
+        return ClockSetAttempt(source=source, returncode=done.returncode, detail=done.detail, fix=fix, end=done.end)
 
     def _gateway(self) -> str | None:
         try:
diff --git a/src/soundtouch_watchdog/application/install_ports.py b/src/soundtouch_watchdog/application/install_ports.py
index 553185c..9168812 100644
--- a/src/soundtouch_watchdog/application/install_ports.py
+++ b/src/soundtouch_watchdog/application/install_ports.py
@@ -17,6 +17,8 @@ from dataclasses import dataclass
 from enum import StrEnum
 from typing import TYPE_CHECKING, Protocol
 
+from ..domain.shell import RunEnd
+
 if TYPE_CHECKING:
     from collections.abc import Callable, Sequence
     from pathlib import PurePosixPath
@@ -166,14 +168,18 @@ class CommandResult:
     """What a command run through a port did.
 
     Attributes:
-        returncode: Its exit code.
+        returncode: Its exit code: its own when ``end`` is ``EXITED``, else the runner's code for
+            how it ended (124 timed out, 125 over the cap, 127 not found).
         stdout: What it printed.
-        stderr: What it said on stderr.
+        stderr: What it said on stderr; for a run the runner ended, the runner's one line naming why.
+        end: How the run ended, which the exit code alone cannot say: a program may exit 124 or
+            127 itself.
     """
 
     returncode: int
     stdout: str = ""
     stderr: str = ""
+    end: RunEnd = RunEnd.EXITED
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index 07cb08f..e0e5228 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -23,6 +23,7 @@ if TYPE_CHECKING:
 
     from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
     from ..adapters.email.sender import EmailConfig
+    from ..adapters.speaker.ssh import SpeakerShell
     from ..domain.clock_repair import ClockReading, ClockSetAttempt
     from ..domain.digest import Message
     from ..domain.enums import DeployTarget, OutputFormat
@@ -513,9 +514,12 @@ class BuildServeLoop(Protocol):
 
 
 class MakeClockSetter(Protocol):
-    """Build the clock setter ``serve`` repairs through, or ``None`` when the clock repair is not live."""
+    """Build the clock setter ``serve`` repairs through, or ``None`` when the clock repair is not live.
 
-    def __call__(self, settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None: ...
+    Its ssh runs through ``speaker_shell``, the one speaker shell ``serve`` holds for every ssh it runs.
+    """
+
+    def __call__(self, settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None: ...
 
 
 class MakeRepairWriter(Protocol):
diff --git a/src/soundtouch_watchdog/composition/__init__.py b/src/soundtouch_watchdog/composition/__init__.py
index 5bf5e04..95a7c2e 100644
--- a/src/soundtouch_watchdog/composition/__init__.py
+++ b/src/soundtouch_watchdog/composition/__init__.py
@@ -42,6 +42,7 @@ from ..adapters.notifiers import EmailNotifier, NtfyNotifier, email_configured
 from ..adapters.site_access import SystemClock, site_opener
 from ..adapters.speaker.key_presser import HttpKeyPresser
 from ..adapters.speaker.preset_storer import HttpPresetStorer
+from ..adapters.speaker.ssh import SpeakerShell
 from ..adapters.speaker.ssh_clock import SshClockSetter
 from ..adapters.state import check_serve_instance, probe_state_access, serve_instance_lock, state_store_opener
 from ..adapters.systemd import production_install_ports
@@ -58,7 +59,6 @@ from ..application.serve import ServeLoop, ServePorts, ServeSeams
 # structurally satisfies its corresponding Protocol at type-check time.
 if TYPE_CHECKING:
     from collections.abc import Callable, Mapping, Sequence
-    from pathlib import Path
     from typing import Any
 
     import httpx2
@@ -263,7 +263,7 @@ def release_speaker_runner(*, deadline: ProcessDeadline) -> RunReleaseSpeaker:
     return run_release_speaker_with
 
 
-def clock_setter_for(settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None:
+def clock_setter_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
     """The ssh clock setter ``serve`` repairs reset clocks through, only while that repair is live.
 
     Live means enabled, not a dry run, and ``clock-reset`` in the repair kinds
@@ -271,15 +271,16 @@ def clock_setter_for(settings: WatchdogSettings, /, *, state_dir: Path) -> Clock
     and a pass runs dry runs only. ``check`` and ``accept`` never get one.
 
     Args:
-        settings: The watchdog settings: ``[watchdog.repair]`` and the ssh login of ``[watchdog.ssh]``.
-        state_dir: Where the speakers' ``known_hosts`` is kept: beside the state file.
+        settings: The watchdog settings: ``[watchdog.repair]``.
+        speaker_shell: The speaker shell ``serve`` holds, logging in as ``[watchdog.ssh]`` says and keeping
+            the speakers' ``known_hosts`` beside the state file; every ssh ``serve`` runs goes through it.
 
     Returns:
         The setter, or ``None``.
     """
     if not settings.repair.sets_clocks:
         return None
-    return SshClockSetter(settings.repair.clock, ssh=settings.ssh, state_dir=state_dir)
+    return SshClockSetter(settings.repair.clock, speaker_shell=speaker_shell)
 
 
 def writer_for(settings: WatchdogSettings, /, *, transport: httpx2.BaseTransport | None = None) -> RepairWriter | None:
@@ -385,13 +386,15 @@ def serve_loop_builder(
     anew and closes them after it. The intervals, the deadline budget and the lock-wait bound come
     from the settings (:func:`~..adapters.config.watchdog.serve_config`); ``deadline`` is how a
     pass past its deadline ends the process. ``makers`` (the production ones when ``None``) makes
-    the dead-man heartbeat, only when the settings name its URL, and the clock setter, which keeps
-    the speakers' ``known_hosts`` beside the state file.
+    the dead-man heartbeat, only when the settings name its URL, and the clock setter. Each loop
+    holds one speaker shell, which keeps the speakers' ``known_hosts`` beside the state file, and
+    hands it to every maker whose port runs ssh, so they all share it.
     """
     made = makers if makers is not None else ServeMakers()
 
     def build_serve_loop(settings: WatchdogSettings, *, notifiers: Sequence[Notifier]) -> ServeLoop:
         store = open_state_store(settings, create=True)
+        shell = SpeakerShell(settings.ssh, state_dir=store.path.parent)
         ports = ServePorts(
             open_site=lambda: open_site(settings),
             store=store,
@@ -400,7 +403,7 @@ def serve_loop_builder(
             heartbeat=made.heartbeat(settings.heartbeat) if settings.heartbeat.enabled else None,
             instance=lambda: serve_instance_lock(store.path),
             instance_check=lambda: check_serve_instance(store.path),
-            clock_setter=made.clock_setter(settings, state_dir=store.path.parent),
+            clock_setter=made.clock_setter(settings, speaker_shell=shell),
             repair_writer=made.repair_writer(settings),
             key_presser=made.key_presser(settings),
             preset_storer=made.preset_storer(settings),
@@ -528,7 +531,8 @@ def build_testing(
             ``serve`` and ``test-alert --heartbeat`` ping when the settings name a heartbeat URL, so
             no test reaches a real dead-man service, and the clock setter ``serve`` repairs reset
             clocks through while the settings make the clock repair live, so no test runs ssh; it
-            records each state directory ``serve`` hands it in its ``made_for``.
+            records each speaker shell ``serve`` hands its maker in ``shells``, and the state
+            directory of each one it was built for in ``made_for``.
         host_addresses: What each host name resolves to when the settings check
             ``repair.speaker_service_url``, keyed by the name as it is written there, in lower
             case and with no final dot added (``aftertouch.lan``, ``aftertouch``); a name not in it
@@ -576,12 +580,13 @@ def build_testing(
         # FakeSite.stored_presets, and nothing reaches a network.
         return preset_storer_for(settings, transport=fake.transport())
 
-    def make_clock_setter(settings: WatchdogSettings, /, *, state_dir: Path) -> ClockSetter | None:
-        # The same rule as production, but no test runs ssh, so no known_hosts is kept: the
-        # directory is recorded instead, where the real setter would keep it.
+    def make_clock_setter(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
+        # The same rule as production, but no test runs ssh through it: the shell is recorded, and
+        # the directory its known_hosts is kept in, where the real setter's ssh would use it.
+        setter.shells.append(speaker_shell)
         if not settings.repair.sets_clocks:
             return None
-        setter.made_for.append(state_dir)
+        setter.made_for.append(speaker_shell.known_hosts.parent)
         return setter
 
     # ``repair`` waits out the quiet period and the settle on its own clock: each wait moves it on
diff --git a/src/soundtouch_watchdog/domain/clock_repair.py b/src/soundtouch_watchdog/domain/clock_repair.py
index a77e8b4..ae72048 100644
--- a/src/soundtouch_watchdog/domain/clock_repair.py
+++ b/src/soundtouch_watchdog/domain/clock_repair.py
@@ -19,6 +19,7 @@ from typing import TYPE_CHECKING
 
 from .findings import FindingKind
 from .repair_types import Refusal, RefusalReason
+from .shell import RunEnd
 
 if TYPE_CHECKING:
     from collections.abc import Iterable, Mapping, Sequence
@@ -45,19 +46,11 @@ __all__ = [
 
 #: ssh's own exit status when it could not connect or authenticate.
 _SSH_FAILED = 255
-#: ``timeout``'s exit status when the command ran out of time.
-_TIMED_OUT = 124
-#: The local ssh could not be started (a directory, no execute bit, an execve refusal): the
-#: speaker shell's own code for an ``OSError`` when it runs ssh (``CANNOT_EXECUTE`` in
-#: ``adapters/speaker/ssh.py``).
-_SSH_NOT_STARTABLE = 126
-#: The local ssh binary does not exist: the command runner's code when it cannot find the program
-#: (``NOT_FOUND`` in ``adapters/process.py``).
-_SSH_NOT_FOUND = 127
-#: The exit statuses of an attempt where ssh never got in, so ntpd never ran on the speaker. An
-#: attempt stopped for printing past its cap (125) is not one: only a session that got in prints
-#: that much, so it keeps the speaker's window like any other failed ntpd.
-_NEVER_GOT_IN = frozenset({_SSH_FAILED, _TIMED_OUT, _SSH_NOT_STARTABLE, _SSH_NOT_FOUND})
+#: The ends of a call this host cut short before ssh could have got in, so ntpd never ran on the
+#: speaker: out of time, or no ssh that could be started. A call stopped for printing past its cap
+#: is not one: only a session that got in prints that much, so it keeps the speaker's window like
+#: any other failed ntpd.
+_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND})
 
 
 class ClockRepairResult(StrEnum):
@@ -93,21 +86,24 @@ class ClockSetAttempt:
 
     Attributes:
         source: The time server asked.
-        returncode: The command's exit status.
+        returncode: The command's exit status; for an ``end`` other than ``EXITED``, the code
+            reported beside that end.
         detail: What it printed, in one line.
         fix: What the owner can run to clear the failure, ``None`` when there is nothing to run;
             kept apart from ``detail`` so a report can show it whole however many sources failed.
+        end: How the call ended: ``EXITED`` when ssh ran to its end, whatever its status.
     """
 
     source: str
     returncode: int
     detail: str
     fix: str | None = None
+    end: RunEnd = RunEnd.EXITED
 
     @property
     def ok(self) -> bool:
-        """Did the command succeed?"""
-        return self.returncode == 0
+        """Did the command run to its end and succeed?"""
+        return self.end is RunEnd.EXITED and self.returncode == 0
 
 
 @dataclass(frozen=True, slots=True)
@@ -358,7 +354,16 @@ def report_owed(record: ClockRepairRecord) -> bool:
 
 
 def _never_got_in(attempts: Sequence[ClockSetAttempt]) -> bool:
-    return all(a.returncode in _NEVER_GOT_IN for a in attempts)
+    return all(_attempt_never_got_in(a) for a in attempts)
+
+
+def _attempt_never_got_in(attempt: ClockSetAttempt) -> bool:
+    if attempt.end is not RunEnd.EXITED:
+        return attempt.end in _NEVER_GOT_IN
+    # ssh ran to its end: only its own 255 says it never got in. A remote command's 124 or 127
+    # came from a session that got in. A remote 255 reads the same as ssh's own, a rare case
+    # counted as never got in.
+    return attempt.returncode == _SSH_FAILED
 
 
 def _judge_verify(verify: ClockReading, tolerance_s: int) -> ClockRepairResult:
```

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index 780d9e1..91605d8 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -58,6 +58,17 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   is checked: letters, digits, `.` and `-`, starting with a letter or digit, at most 253
   characters. Before, these refusals (the user one under its old name `ssh_user`) said only "not
   starting with '-'", though a leading `.` was refused too.
+- A clock repair attempt whose ssh got in and whose remote command then exited 124, 126 or 127
+  (for example `sh: ntpd: not found`) now keeps the speaker's `[watchdog.repair] window_s` like
+  any other failed ntpd. Before, these statuses read as this host's own timeout or a missing or
+  unstartable local ssh, so the speaker was tried again on every pass. A local timeout, a local
+  ssh that is missing or cannot be started, and ssh's own exit 255 still count as never got in.
+- `[watchdog.ssh] binary` is refused (exit 78) when it is empty or holds a control character (NUL
+  included): `must name a program: not empty, and without control characters (NUL included)`.
+  Before, a NUL in it made the clock repair's ssh call raise an error instead of failing as an
+  attempt.
+- A speaker address the clock repair would hand to ssh is used only when it is an IP address in
+  its canonical form with no IPv6 zone; any other value fails the attempt without starting ssh.
 
 ### Fixed
 - A 401 on a request the watchdog sends without credentials (the device list, the BMX registry)
diff --git a/CONFIG.md b/CONFIG.md
index 102f283..876067c 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -1186,10 +1186,10 @@ ntp_servers = ["192.0.2.123"]
 `[watchdog.ssh]` (shipped in `68-watchdog-reachability.toml`) says how every ssh the watchdog runs
 logs in to a speaker; today that is the clock repair's.
 
-| Key      | Type   | Default  | What it sets                                                        |
-|----------|--------|----------|---------------------------------------------------------------------|
-| `user`   | string | `"root"` | The user ssh logs in to the speaker as                              |
-| `binary` | string | `"ssh"`  | The ssh client program: a name found on `PATH`, or an absolute path |
+| Key      | Type   | Default  | What it sets                                                                                                                                    |
+|----------|--------|----------|-------------------------------------------------------------------------------------------------------------------------------------------------|
+| `user`   | string | `"root"` | The user ssh logs in to the speaker as                                                                                                          |
+| `binary` | string | `"ssh"`  | The ssh client program: a name found on `PATH`, or an absolute path; refused (exit 78) when empty or holding a control character (NUL included) |
 
 - `user` reaches the command line of the ssh this host runs, as `user@<speaker address>`, so it
   is refused (exit 78) unless it is a name of letters, digits, `.` and `-` that starts with a
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_clock_repair_pass.py tests/test_clock_repair_plan.py tests/test_domain_shell.py tests/test_process_bounded.py tests/test_repair_settings.py tests/test_speaker_shell.py tests/test_ssh_clock.py tests/test_systemd_host.py -q -p no:cacheprovider`

Expected: `669 passed, 1 skipped`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t4.json`:

```json
{
 "tests": [
  "tests/test_domain_shell.py"
 ],
 "arms": [
  {
   "label": "address-not-canonical",
   "file": "src/soundtouch_watchdog/domain/shell.py",
   "old": "        if str(parsed) != self.text:\n",
   "new": "        if False:\n",
   "tests": [
    "tests/test_domain_shell.py"
   ]
  },
  {
   "label": "address-scope-id",
   "file": "src/soundtouch_watchdog/domain/shell.py",
   "old": "        if isinstance(parsed, IPv6Address) and parsed.scope_id is not None:\n",
   "new": "        if False:\n",
   "tests": [
    "tests/test_domain_shell.py"
   ]
  },
  {
   "label": "timeout-end",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "    return CommandResult(returncode=TIMED_OUT, stderr=stderr, end=RunEnd.TIMED_OUT)",
   "new": "    return CommandResult(returncode=TIMED_OUT, stderr=stderr)",
   "tests": [
    "tests/test_process_bounded.py",
    "tests/test_systemd_host.py::test_the_runner_says_how_each_command_ended"
   ]
  },
  {
   "label": "notfound-end",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "stderr=f\"{argv[0]}: command not found\", end=RunEnd.NOT_FOUND)",
   "new": "stderr=f\"{argv[0]}: command not found\")",
   "tests": [
    "tests/test_process_bounded.py",
    "tests/test_systemd_host.py::test_the_runner_says_how_each_command_ended"
   ]
  },
  {
   "label": "overcap-end",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "stderr=over, end=RunEnd.OVER_CAP)",
   "new": "stderr=over)",
   "tests": [
    "tests/test_process_bounded.py"
   ]
  },
  {
   "label": "remote-127-never-got-in",
   "file": "src/soundtouch_watchdog/domain/clock_repair.py",
   "old": "    return attempt.returncode == _SSH_FAILED\n",
   "new": "    return attempt.returncode in {_SSH_FAILED, 127}\n",
   "tests": [
    "tests/test_clock_repair_plan.py"
   ]
  },
  {
   "label": "overcap-never-got-in",
   "file": "src/soundtouch_watchdog/domain/clock_repair.py",
   "old": "_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND})",
   "new": "_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND, RunEnd.OVER_CAP})",
   "tests": [
    "tests/test_clock_repair_plan.py"
   ]
  },
  {
   "label": "attempt-ok-ignores-end",
   "file": "src/soundtouch_watchdog/domain/clock_repair.py",
   "old": "        return self.end is RunEnd.EXITED and self.returncode == 0\n",
   "new": "        return self.returncode == 0\n",
   "tests": [
    "tests/test_clock_repair_plan.py"
   ]
  },
  {
   "label": "stderr-tail-from-stdout",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "            stderr_tail=_tail(result.stderr),\n            detail=_tail(result.stderr or result.stdout),",
   "new": "            stderr_tail=_tail(result.stderr or result.stdout),\n            detail=_tail(result.stderr or result.stdout),",
   "tests": [
    "tests/test_speaker_shell.py"
   ]
  },
  {
   "label": "ok-ignores-end",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        return self.end is RunEnd.EXITED and self.returncode == 0\n",
   "new": "        return self.returncode == 0\n",
   "tests": [
    "tests/test_speaker_shell.py"
   ]
  },
  {
   "label": "known-hosts-unchecked",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        if self._problem:\n",
   "new": "        if False:\n",
   "tests": [
    "tests/test_speaker_shell.py",
    "tests/test_ssh_clock.py"
   ]
  },
  {
   "label": "binary-control-char",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        if not value or any(is_control_character(character) for character in value):",
   "new": "        if not value:",
   "tests": [
    "tests/test_repair_settings.py"
   ]
  },
  {
   "label": "refused-address-reaches-ssh",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
   "old": "            return ClockSetAttempt(\n                source=source, returncode=CANNOT_EXECUTE,",
   "new": "            self._shell.run(SpeakerAddress(\"192.0.2.11\"), f\"ntpd -q -n -p {source}\", timeout_s=self.call_budget_s)\n            return ClockSetAttempt(\n                source=source, returncode=CANNOT_EXECUTE,",
   "tests": [
    "tests/test_ssh_clock.py"
   ]
  },
  {
   "label": "attempt-end-not-copied",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh_clock.py",
   "old": "fix=fix, end=done.end)",
   "new": "fix=fix)",
   "tests": [
    "tests/test_ssh_clock.py"
   ]
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t4.json" --timeout 300 --log-dir "$SCR/arms-t4"`

Expected: `baseline: GREEN`, 14 `KILLED` lines (`address-not-canonical`, `address-scope-id`, `timeout-end`, `notfound-end`, `overcap-end`, `remote-127-never-got-in`, `overcap-never-got-in`, `attempt-ok-ignores-end`, `stderr-tail-from-stdout`, `ok-ignores-end`, `known-hosts-unchecked`, `binary-control-char`, `refused-address-reaches-ssh`, `attempt-end-not-copied`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t4.txt` holding this message:

```text
refactor(speaker): the speaker shell says how a call ended; addresses are typed; one shell is injected (31 Task 4)
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t4.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 5: M2 a speaker's first ssh contact runs alone, process-wide

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `src/soundtouch_watchdog/adapters/speaker/ssh.py`
- Modify: `src/soundtouch_watchdog/domain/clock_repair.py`
- Modify: `src/soundtouch_watchdog/domain/shell.py`
- Test: `tests/test_clock_repair_plan.py`
- Test: `tests/test_domain_shell.py`
- Test (new): `tests/test_first_contact.py`
- Test: `tests/test_speaker_shell.py`
- Test: `tests/test_ssh_clock.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 4's `SpeakerShell`, `SpeakerAddress`, `ShellResult.host_key` and `RunEnd`.
- Produces (read off the built commit):
  - `adapters/speaker/ssh.py`: `KNOWN_HOSTS_CHECK_TIMEOUT_S = 5.0`; `ShellResult(end: RunEnd, returncode: int, stdout: str = ..., stderr_tail: str = ..., detail: str = ..., host_key: HostKeyChanged | None = ..., waited_for_first_contact: bool = ...) with .ok -> bool, .host_key_changed -> bool`; `keygen_beside(binary: str) -> str`
  - `domain/shell.py`: `RunEnd (EXITED, TIMED_OUT, OVER_CAP, NOT_STARTABLE, NOT_FOUND, NOT_STARTED)`

**Out of scope** - do NOT touch, though they look related:
- The probe (Task 9): it reaches the lock only through `SpeakerShell.run`.
- `domain/clock_repair.py` beyond `_NEVER_GOT_IN`: the repair window rules do not change; a call that waited for the lock spends the wait out of its own `timeout_s`, and one that never started ssh keeps no window (D-24).

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- the lock would have to be held across the whole ssh run of an address already known.

- [ ] **Step 1: Write the failing tests**

The lock is process-wide, so the tests drive two shells (or two threads on one shell) through their real `run` with stand-in `ssh` and `ssh-keygen` programs that record when they start and end.

Create `tests/test_first_contact.py`:

```python
"""A speaker's first ssh contact runs alone, process-wide; a speaker already in known_hosts does not wait.

Every test runs real ``#!/bin/sh`` stand-ins named ``ssh`` and ``ssh-keygen`` in one directory; the
shell is given that ``ssh`` by absolute path, so it asks the ``ssh-keygen`` beside it. Each stand-in
appends a line to a log, and the order of the lines tells which runs overlapped: no timestamps.

The registry of addresses found in ``known_hosts`` lives for the whole process, keyed by the
``known_hosts`` path; every test has its own ``tmp_path``, so no test sees another's entries.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import ClockRepairSettings, SshSettings
from soundtouch_watchdog.adapters.memory.clock import RecordingCommands
from soundtouch_watchdog.adapters.process import TIMED_OUT
from soundtouch_watchdog.adapters.speaker.ssh import KNOWN_HOSTS_CHECK_TIMEOUT_S, ShellResult, SpeakerShell
from soundtouch_watchdog.adapters.speaker.ssh_clock import SshClockSetter
from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.os_linux

FIRST = SpeakerAddress("192.0.2.11")
SECOND = SpeakerAddress("192.0.2.12")
#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)


def _program(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _ssh(tmp_path: Path, *, sleep_s: int = 1) -> None:
    # The address is the word before the command: "<user>@<address>".
    _program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {tmp_path / "ssh.log"}\n'
        f"sleep {sleep_s}\n"
        f'echo "end ${{target#*@}}" >> {tmp_path / "ssh.log"}',
    )


def _keygen(tmp_path: Path, *, code: int, body: str = "") -> None:
    # ssh-keygen -F <address> -f <known_hosts>: the address is the second word.
    _program(tmp_path / "ssh-keygen", f'echo "keygen $2" >> {tmp_path / "keygen.log"}\n{body}\nexit {code}')


def _shell(tmp_path: Path) -> SpeakerShell:
    return SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)


def _lines(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _overlapped(lines: list[str]) -> bool:
    running = 0
    for line in lines:
        running += 1 if line.startswith("start ") else -1
        if running > 1:
            return True
    return False


def _at_once(*calls: Callable[[], object]) -> None:
    # Released together, so the calls race for the first-contact lock as a sampler's threads do.
    gate = threading.Barrier(len(calls))

    def go(call: Callable[[], object]) -> None:
        gate.wait()
        call()

    threads = [threading.Thread(target=go, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)


def _probe(shell: SpeakerShell, address: SpeakerAddress) -> Callable[[], ShellResult]:
    return lambda: shell.run(address, "iw dev wlan0 link", timeout_s=10)


def test_two_first_contacts_never_run_at_once(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    shell = _shell(tmp_path)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_speakers_in_known_hosts_run_at_once_and_are_looked_up_once(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=0)
    shell = _shell(tmp_path)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert _overlapped(_lines(tmp_path / "ssh.log"))
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert sorted(_lines(tmp_path / "keygen.log")) == ["keygen 192.0.2.11", "keygen 192.0.2.12"]
    assert len(_lines(tmp_path / "ssh.log")) == 8


def test_a_changed_host_key_sends_the_speaker_back_under_the_lock(tmp_path: Path) -> None:
    (tmp_path / "key-changed").write_text(KEY_CHANGED, encoding="utf-8")
    _program(tmp_path / "ssh", f"cat {tmp_path / 'key-changed'} >&2; exit 255")
    _keygen(tmp_path, code=0)
    shell = _shell(tmp_path)
    assert _probe(shell, FIRST)().host_key is not None
    # The owner ran the printed ssh-keygen -R: the address is no longer in the file.
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    _at_once(_probe(shell, FIRST), _probe(shell, SECOND))
    assert _lines(tmp_path / "keygen.log").count("keygen 192.0.2.11") == 2
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_a_call_that_waits_out_another_speaker_s_first_contact_never_starts_ssh(tmp_path: Path) -> None:
    # Two shells over one known_hosts, each on its own thread, as a sampler's probes run: A's first
    # contact stalls past B's whole timeout, so B never gets the lock and its ssh never starts.
    _ssh(tmp_path, sleep_s=3)
    _keygen(tmp_path, code=1)
    holder = threading.Thread(target=_probe(_shell(tmp_path), FIRST))
    holder.start()
    for _ in range(100):
        if "start 192.0.2.11" in _lines(tmp_path / "ssh.log"):
            break
        time.sleep(0.05)
    waited: list[tuple[ShellResult, float]] = []

    def second() -> None:
        started = time.monotonic()
        result = _shell(tmp_path).run(SECOND, "iw dev wlan0 link", timeout_s=1)
        waited.append((result, time.monotonic() - started))

    waiter = threading.Thread(target=second)
    waiter.start()
    waiter.join(timeout=30)
    holder.join(timeout=30)
    [(result, elapsed)] = waited
    assert (result.end, result.returncode, result.ok) == (RunEnd.NOT_STARTED, TIMED_OUT, False)
    assert result.waited_for_first_contact
    assert result.detail == "ssh not started: waited the whole timeout for another speaker's first ssh contact"
    assert result.stderr_tail == result.detail
    assert 1.0 <= elapsed < 1.5
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "end 192.0.2.11"]


def test_the_known_hosts_lookup_counts_against_the_call_s_timeout(tmp_path: Path) -> None:
    _ssh(tmp_path)
    _keygen(tmp_path, code=0, body="exec sleep 3")
    started = time.monotonic()
    result = _shell(tmp_path).run(FIRST, "iw dev wlan0 link", timeout_s=1)
    elapsed = time.monotonic() - started
    assert (result.end, result.returncode) == (RunEnd.NOT_STARTED, TIMED_OUT)
    assert result.detail == "ssh not started: nothing was left of the call's timeout"
    # The lookup used the time, not a wait for another call: the lock was never contended.
    assert not result.waited_for_first_contact
    assert elapsed < 1.5
    assert _lines(tmp_path / "ssh.log") == []


def _stalls(tmp_path: Path, *, first_s: int, second_s: int) -> None:
    # A stand-in ssh that stalls first_s for FIRST and second_s for SECOND, logging each start
    # and each end it reaches; a call cut off at its bound logs no end.
    _program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {tmp_path / "ssh.log"}\n'
        f'case "$target" in *@{FIRST.text}) sleep {first_s};; *) exec sleep {second_s};; esac\n'
        f'echo "end ${{target#*@}}" >> {tmp_path / "ssh.log"}',
    )


def _second_while_first_holds(tmp_path: Path, *, timeout_s: float) -> tuple[ShellResult, ShellResult, float]:
    # A's first contact on its own thread and shell; B on another shell once A's ssh has started.
    held: list[ShellResult] = []
    holder = threading.Thread(target=lambda: held.append(_probe(_shell(tmp_path), FIRST)()))
    holder.start()
    for _ in range(100):
        if "start 192.0.2.11" in _lines(tmp_path / "ssh.log"):
            break
        time.sleep(0.05)
    started = time.monotonic()
    second = _shell(tmp_path).run(SECOND, "iw dev wlan0 link", timeout_s=timeout_s)
    elapsed = time.monotonic() - started
    holder.join(timeout=30)
    [first] = held
    return first, second, elapsed


def test_a_call_that_waited_and_then_ran_out_of_time_in_ssh_says_it_waited(tmp_path: Path) -> None:
    # A's first contact holds the lock about 2 s; B, another address not in known_hosts, waits for it
    # and gets the second left of its 3 s, too little for its stalling login. ssh started and was
    # cut off, a timeout like any other, but this host took most of B's time: the flag says so.
    _stalls(tmp_path, first_s=2, second_s=5)
    _keygen(tmp_path, code=1)
    first, second, elapsed = _second_while_first_holds(tmp_path, timeout_s=3)
    assert (first.ok, first.waited_for_first_contact) == (True, False)
    assert (second.end, second.returncode, second.waited_for_first_contact) == (RunEnd.TIMED_OUT, TIMED_OUT, True)
    assert 3.0 <= elapsed < 3.5
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "end 192.0.2.11", "start 192.0.2.12"]


def test_a_call_to_a_known_address_never_waits_for_another_s_first_contact(tmp_path: Path) -> None:
    # B's address is in known_hosts: it runs at once while A's first contact holds the lock.
    _stalls(tmp_path, first_s=2, second_s=0)
    _keygen(tmp_path, code=1, body=f'[ "$2" = "{SECOND.text}" ] && exit 0')
    first, second, elapsed = _second_while_first_holds(tmp_path, timeout_s=3)
    assert (first.ok, first.waited_for_first_contact) == (True, False)
    assert (second.ok, second.waited_for_first_contact) == (True, False)
    assert elapsed < 1.0
    assert _lines(tmp_path / "ssh.log") == ["start 192.0.2.11", "start 192.0.2.12", "end 192.0.2.11"]


@pytest.mark.parametrize(
    ("binary", "keygen"),
    [("ssh", "ssh-keygen"), ("/opt/openssh/bin/ssh", "/opt/openssh/bin/ssh-keygen"), ("./ssh", "./ssh-keygen")],
)
def test_the_lookup_asks_the_ssh_keygen_beside_the_configured_ssh(tmp_path: Path, binary: str, keygen: str) -> None:
    commands = RecordingCommands()
    SpeakerShell(SshSettings(binary=binary), state_dir=tmp_path, run=commands).run(
        FIRST, "iw dev wlan0 link", timeout_s=10
    )
    lookup, call = commands.calls
    assert lookup.argv == (keygen, "-F", "192.0.2.11", "-f", str(tmp_path / "known_hosts"))
    assert lookup.timeout_s == pytest.approx(KNOWN_HOSTS_CHECK_TIMEOUT_S, abs=0.5)
    assert call.argv[0] == binary


def test_an_ssh_keygen_that_cannot_be_started_leaves_each_call_to_run_alone(tmp_path: Path) -> None:
    # A directory where ssh-keygen should be: starting it raises, which says nothing about the file.
    _ssh(tmp_path)
    (tmp_path / "ssh-keygen").mkdir()
    shell = _shell(tmp_path)
    results: list[ShellResult] = []
    _at_once(lambda: results.append(_probe(shell, FIRST)()), lambda: results.append(_probe(shell, SECOND)()))
    assert [result.ok for result in results] == [True, True]
    lines = _lines(tmp_path / "ssh.log")
    assert len(lines) == 4
    assert not _overlapped(lines)


def test_the_clock_repair_on_another_shell_waits_for_the_same_first_contact(tmp_path: Path) -> None:
    # Two shells over one known_hosts, as a sampler and the clock repair could hold: one lock between them.
    _ssh(tmp_path)
    _keygen(tmp_path, code=1)
    setter = SshClockSetter(ClockRepairSettings(), speaker_shell=_shell(tmp_path), run=RecordingCommands())
    _at_once(_probe(_shell(tmp_path), FIRST), lambda: setter.set_from(SECOND.text, "192.0.2.1"))
    lines = _lines(tmp_path / "ssh.log")
    assert sorted(lines) == ["end 192.0.2.11", "end 192.0.2.12", "start 192.0.2.11", "start 192.0.2.12"]
    assert not _overlapped(lines)
```

Patch `tests/test_clock_repair_plan.py`, `tests/test_domain_shell.py`, `tests/test_speaker_shell.py`, `tests/test_ssh_clock.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_clock_repair_plan.py b/tests/test_clock_repair_plan.py
index 86a0e85..5b9ec71 100644
--- a/tests/test_clock_repair_plan.py
+++ b/tests/test_clock_repair_plan.py
@@ -204,6 +204,8 @@ TIMED_OUT = _rc(124, end=RunEnd.TIMED_OUT)
 OVER_CAP = _rc(125, end=RunEnd.OVER_CAP)
 NOT_STARTABLE = _rc(126, end=RunEnd.NOT_STARTABLE)
 NOT_FOUND = _rc(127, end=RunEnd.NOT_FOUND)
+# ssh never started: the call's time went waiting for another speaker's first contact.
+NOT_STARTED = _rc(124, end=RunEnd.NOT_STARTED)
 
 
 RIGHT = ClockReading(epoch=NOW + TOLERANCE, read_at=NOW)
@@ -233,6 +235,9 @@ UNREAD = ClockReading(epoch=None, read_at=NOW)
         ([_rc(124)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
         ([TIMED_OUT], RIGHT, ClockRepairResult.NOT_CONNECTED),
         ([NOT_FOUND], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTED], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTED, _rc(255)], RIGHT, ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTED, _rc(1)], RIGHT, ClockRepairResult.NO_SOURCE_ANSWERED),
     ],
 )
 def test_judge(attempts: list[ClockSetAttempt], verify: ClockReading, expected: ClockRepairResult) -> None:
@@ -267,6 +272,7 @@ def test_judging_no_attempt_is_a_programming_error() -> None:
         ([_rc(127)], ClockRepairResult.NO_TIME),
         ([_rc(124)], ClockRepairResult.NO_TIME),
         ([TIMED_OUT], ClockRepairResult.NOT_CONNECTED),
+        ([NOT_STARTED], ClockRepairResult.NOT_CONNECTED),
     ],
 )
 def test_a_budget_stop_is_not_connected_unless_ntpd_ran(
diff --git a/tests/test_domain_shell.py b/tests/test_domain_shell.py
index cd29108..9379608 100644
--- a/tests/test_domain_shell.py
+++ b/tests/test_domain_shell.py
@@ -45,4 +45,11 @@ def test_a_refusal_echoes_the_value_only_as_its_repr() -> None:
 
 
 def test_every_way_a_call_ends_has_its_own_name() -> None:
-    assert [end.value for end in RunEnd] == ["exited", "timed-out", "over-cap", "not-startable", "not-found"]
+    assert [end.value for end in RunEnd] == [
+        "exited",
+        "timed-out",
+        "over-cap",
+        "not-startable",
+        "not-found",
+        "not-started",
+    ]
diff --git a/tests/test_speaker_shell.py b/tests/test_speaker_shell.py
index 9d08807..35b7a96 100644
--- a/tests/test_speaker_shell.py
+++ b/tests/test_speaker_shell.py
@@ -52,8 +52,11 @@ def test_the_command_line_is_the_hardened_one_with_the_callers_command_last(tmp_
     SpeakerShell(SshSettings(user="admin"), state_dir=tmp_path, run=commands).run(
         SPEAKER, "iw dev wlan0 link", timeout_s=7
     )
-    (call,) = commands.calls
-    assert call.timeout_s == 7
+    # The first call is the known_hosts lookup (tests/test_first_contact.py); ssh's is the second.
+    _lookup, call = commands.calls
+    # What is left of the 7 s after the lookup: the whole call stays within its timeout.
+    assert call.timeout_s == pytest.approx(7, abs=0.5)
+    assert call.timeout_s <= 7
     assert call.argv == (
         "ssh",
         "-F",
diff --git a/tests/test_ssh_clock.py b/tests/test_ssh_clock.py
index 9e8246f..510088f 100644
--- a/tests/test_ssh_clock.py
+++ b/tests/test_ssh_clock.py
@@ -99,8 +99,10 @@ def test_the_ssh_call_is_bounded_by_the_configured_timeout_and_uses_the_configur
     settings = ClockRepairSettings(ssh_timeout_s=17)
     setter = _setter(tmp_path, commands, settings, ssh=SshSettings(user="admin", binary="/opt/ssh"))
     setter.set_from("192.0.2.11", "pool.ntp.org")
-    (call,) = commands.calls
-    assert call.timeout_s == 17
+    # The first call is the known_hosts lookup (tests/test_first_contact.py); ssh's is the second.
+    _lookup, call = commands.calls
+    assert call.timeout_s == pytest.approx(17, abs=0.5)
+    assert call.timeout_s <= 17
     assert setter.call_budget_s == 17
     assert call.argv[0] == "/opt/ssh"
     assert call.argv[-2:] == ("admin@192.0.2.11", "ntpd -q -n -p pool.ntp.org")
@@ -111,7 +113,8 @@ def test_the_ssh_child_keeps_this_process_environment(tmp_path: Path, monkeypatc
     monkeypatch.setenv("STW_SSH_PROBE", "kept")
     commands = RecordingCommands()
     _setter(tmp_path, commands).set_from("192.0.2.11", "192.0.2.1")
-    assert commands.calls[0].env["STW_SSH_PROBE"] == "kept"
+    assert commands.calls[-1].argv[0] == "ssh"
+    assert commands.calls[-1].env["STW_SSH_PROBE"] == "kept"
 
 
 def test_exit_code_zero_is_a_successful_attempt(tmp_path: Path) -> None:
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_clock_repair_plan.py tests/test_domain_shell.py tests/test_first_contact.py tests/test_speaker_shell.py tests/test_ssh_clock.py -q -p no:cacheprovider`

Expected: `4 errors` during collection (`cannot import name 'KNOWN_HOSTS_CHECK_TIMEOUT_S'`, `RunEnd` has no `NOT_STARTED`). With that constant alone added (measured while building, before D-24): `9 failed, 1 passed` (six assertions, three unpacks of a keygen call never recorded).

- [ ] **Step 3: Write the implementation**

Patch `src/soundtouch_watchdog/adapters/speaker/ssh.py`, `src/soundtouch_watchdog/domain/clock_repair.py`, `src/soundtouch_watchdog/domain/shell.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/speaker/ssh.py b/src/soundtouch_watchdog/adapters/speaker/ssh.py
index 207eaa7..945485a 100644
--- a/src/soundtouch_watchdog/adapters/speaker/ssh.py
+++ b/src/soundtouch_watchdog/adapters/speaker/ssh.py
@@ -15,14 +15,29 @@ The command line runs argv-only, never through a shell on this host. Its words a
 validated ``user`` of :class:`~soundtouch_watchdog.adapters.config.watchdog.SshSettings` joined to
 the speaker's address, a parsed :class:`~soundtouch_watchdog.domain.shell.SpeakerAddress`; and the
 caller's command, which the speaker's shell runs, so each caller validates the words it puts in it.
+
+A speaker's first contact runs alone in the whole process: with ``StrictHostKeyChecking=accept-new``
+it appends the learnt key to the one ``known_hosts``, and the Wi-Fi sampler's threads and the clock
+repair may each make one at the same time. Concurrent appends of one short line are probably safe,
+but that is argued, not measured; the lock costs one serial login per new speaker. Whether an
+address is in the file is asked of ``ssh-keygen -F`` (the one beside ``[watchdog.ssh] binary`` when
+that names a path), once per process: an address found runs without the lock from then on, one not
+found (or an ``ssh-keygen`` that cannot answer) runs under it. A changed host key forgets the
+address, so the first contact after the owner ran the printed ``ssh-keygen -R`` is alone again.
+The lock is module-level, not per shell: every shell over one ``known_hosts`` must wait for it.
+A call that had to wait for another call's first contact says so in its result
+(``waited_for_first_contact``): its ssh got less than the call's timeout, cut by this host, so a
+timeout that follows is no statement about the speaker.
 """
 
 from __future__ import annotations
 
-from dataclasses import dataclass
+import threading
+import time
+from dataclasses import dataclass, replace
 from typing import TYPE_CHECKING
 
-from soundtouch_watchdog.adapters.process import TimedCommandRunner, pasteable_command, run_bounded
+from soundtouch_watchdog.adapters.process import TIMED_OUT, TimedCommandRunner, pasteable_command, run_bounded
 from soundtouch_watchdog.domain.shell import RunEnd
 from soundtouch_watchdog.domain.text import strip_control_characters
 
@@ -33,11 +48,31 @@ if TYPE_CHECKING:
     from soundtouch_watchdog.application.install_ports import CommandResult
     from soundtouch_watchdog.domain.shell import SpeakerAddress
 
-__all__ = ["CANNOT_EXECUTE", "HostKeyChanged", "ShellResult", "SpeakerShell", "known_hosts_problem"]
+__all__ = [
+    "CANNOT_EXECUTE",
+    "KNOWN_HOSTS_CHECK_TIMEOUT_S",
+    "HostKeyChanged",
+    "ShellResult",
+    "SpeakerShell",
+    "keygen_beside",
+    "known_hosts_problem",
+]
 
 #: The exit status reported beside ``RunEnd.NOT_STARTABLE``: a call whose ssh could not be started
 #: at all (as a shell reports a file it cannot execute).
 CANNOT_EXECUTE = 126
+#: How long ``ssh-keygen -F`` may take to say whether a speaker's address is in ``known_hosts``;
+#: never longer than what is left of the call's own timeout.
+KNOWN_HOSTS_CHECK_TIMEOUT_S = 5.0
+_WAITED = "ssh not started: waited the whole timeout for another speaker's first ssh contact"
+_NO_TIME_LEFT = "ssh not started: nothing was left of the call's timeout"
+# One lock for the process, never one per shell: a sampler's shell and the clock repair's must
+# wait for each other's first contact, as they append to one known_hosts.
+_FIRST_CONTACT = threading.Lock()
+# The (known_hosts, address) pairs ssh-keygen found in the file: one per speaker address seen,
+# so bounded by the speakers configured. Written from several threads, hence its own lock.
+_KNOWN: set[tuple[str, str]] = set()
+_KNOWN_GUARD = threading.Lock()
 _HOST_KEY_CHANGED = "REMOTE HOST IDENTIFICATION HAS CHANGED"
 _KEY_CHANGED = "ssh host key changed"
 _DETAIL_LIMIT = 200
@@ -81,8 +116,11 @@ class ShellResult:
         end: How the call ended. ``EXITED``: ssh ran to its end, and ``returncode`` is ssh's own
             (255 when it could not get in) or the remote command's, which ssh passes through.
             ``TIMED_OUT``, ``OVER_CAP``, ``NOT_STARTABLE`` and ``NOT_FOUND``: this host ended it.
+            ``NOT_STARTED``: ssh was never started, as the call's time went before it could.
         returncode: ssh's exit status for ``EXITED``; otherwise the code reported beside the end
-            (124, 125, :data:`CANNOT_EXECUTE`, 127), kept for reports.
+            (124, 125, :data:`CANNOT_EXECUTE`, 127; 124 for ``NOT_STARTED`` too, as the call's own
+            time bound is what ran out), kept for reports. Only ``end`` tells ``NOT_STARTED`` from
+            ``TIMED_OUT``.
         stdout: What the remote command printed, at most the cap; empty unless ``end`` is
             ``EXITED``, and empty for a changed host key.
         stderr_tail: One line of stderr, at most 200 characters, its end kept; never taken from
@@ -91,6 +129,10 @@ class ShellResult:
         detail: One line of what went wrong, at most 200 characters: the end of stderr (or of
             stdout when stderr is empty); for a changed host key, that it changed.
         host_key: Set when ssh refused because the speaker's host key changed; ``None`` otherwise.
+        waited_for_first_contact: True when the call waited for another call's first contact
+            before ssh started, so ssh had less than the call's timeout (or none: ``NOT_STARTED``).
+            False for a call that took the first-contact lock at once and for every call to an
+            address known to be in ``known_hosts``.
     """
 
     end: RunEnd
@@ -99,6 +141,7 @@ class ShellResult:
     stderr_tail: str = ""
     detail: str = ""
     host_key: HostKeyChanged | None = None
+    waited_for_first_contact: bool = False
 
     @property
     def ok(self) -> bool:
@@ -125,6 +168,7 @@ class SpeakerShell:
         self._known_hosts = state_dir / "known_hosts"
         self._problem = known_hosts_problem(state_dir)
         self._run = run
+        self._keygen = keygen_beside(ssh.binary)
 
     @property
     def known_hosts(self) -> Path:
@@ -134,6 +178,12 @@ class SpeakerShell:
     def run(self, address: SpeakerAddress, command: str, *, timeout_s: float) -> ShellResult:
         """Run ``command`` on the speaker at ``address``, within ``timeout_s``.
 
+        A speaker whose address is not known to be in ``known_hosts`` is contacted under the
+        process-wide first-contact lock, so no two first contacts append to the file at once (argued
+        safe without it, not measured; it costs one serial login per new speaker). The lookup in
+        ``known_hosts`` and the wait for the lock both count against ``timeout_s``; ssh gets what is
+        left.
+
         Args:
             address: The speaker's address.
             command: The command the speaker's shell runs; the caller has validated its words.
@@ -142,13 +192,56 @@ class SpeakerShell:
         Returns:
             What the call did. Never raises for a failure: an ssh that cannot be started, or a
             ``known_hosts`` path ssh would misread, ends ``NOT_STARTABLE`` with exit 126 and the
-            reason in ``detail``.
+            reason in ``detail``. A call that waited its whole timeout for another speaker's first
+            contact, or had none left, ends ``NOT_STARTED`` with exit 124: ssh never started, so
+            nothing about the speaker or its link is known. Every result of a call that had to
+            wait for another call's first contact has ``waited_for_first_contact`` set.
         """
         if self._problem:
             return _not_started(self._problem)
+        deadline = time.monotonic() + timeout_s
+        if self._known(address, deadline=deadline):
+            return self._call(address, command, deadline=deadline)
+        # Only a lock another call holds is a wait: it is what cuts ssh's time short.
+        waited = not _FIRST_CONTACT.acquire(blocking=False)
+        if waited and not _FIRST_CONTACT.acquire(timeout=_left(deadline)):
+            result = _ended_before_ssh(_WAITED)
+        else:
+            try:
+                result = self._call(address, command, deadline=deadline)
+            finally:
+                _FIRST_CONTACT.release()
+        return replace(result, waited_for_first_contact=waited)
+
+    def _known(self, address: SpeakerAddress, *, deadline: float) -> bool:
+        # Only a found address is kept: one not found yet is asked again, as its first contact adds it.
+        pair = (str(self._known_hosts), address.text)
+        with _KNOWN_GUARD:
+            if pair in _KNOWN:
+                return True
+        if not self._listed(address, deadline=deadline):
+            return False
+        with _KNOWN_GUARD:
+            _KNOWN.add(pair)
+        return True
+
+    def _listed(self, address: SpeakerAddress, *, deadline: float) -> bool:
+        argv = [self._keygen, "-F", address.text, "-f", str(self._known_hosts)]
+        try:
+            found = self._run(argv, timeout_s=min(KNOWN_HOSTS_CHECK_TIMEOUT_S, _left(deadline)))
+        except OSError:
+            # An ssh-keygen that cannot start says nothing about the file: the call runs under the lock.
+            return False
+        return found.end is RunEnd.EXITED and found.returncode == 0
+
+    def _call(self, address: SpeakerAddress, command: str, *, deadline: float) -> ShellResult:
+        left = _left(deadline)
+        if left <= 0:
+            # run_bounded would start ssh only to kill it at once.
+            return _ended_before_ssh(_NO_TIME_LEFT)
         argv = self._argv(address.text, command)
         try:
-            result = self._run(argv, timeout_s=timeout_s)
+            result = self._run(argv, timeout_s=left)
         except OSError as error:
             # [watchdog.ssh] binary is free-form: a directory, a file without the execute bit or one
             # execve cannot run raises here, and a call never raises for a failure.
@@ -175,6 +268,9 @@ class SpeakerShell:
             # keeps it in.
             forget = pasteable_command(["ssh-keygen", "-R", ip, "-f", str(self._known_hosts)])
             host_key = HostKeyChanged(fix=f"the speaker's ssh host key changed; if it was reset, run: {forget}")
+            # Once the owner forgets the key, the next contact is a first contact again.
+            with _KNOWN_GUARD:
+                _KNOWN.discard((str(self._known_hosts), ip))
             return ShellResult(
                 end=result.end,
                 returncode=result.returncode,
@@ -220,6 +316,42 @@ def known_hosts_problem(state_dir: Path) -> str:
     )
 
 
+def keygen_beside(binary: str) -> str:
+    """The ``ssh-keygen`` that goes with ``[watchdog.ssh] binary``.
+
+    The one in the same directory when ``binary`` names a path, else ``ssh-keygen`` on ``PATH``, as
+    ssh itself is found. Cut at the last ``/`` as text: a path library would drop a leading ``./``
+    and so turn ``./ssh`` into a ``PATH`` lookup.
+
+    Args:
+        binary: ``[watchdog.ssh] binary``, a name or a path.
+
+    Returns:
+        The program asked whether an address is in ``known_hosts``.
+
+    Examples:
+        >>> keygen_beside("ssh")
+        'ssh-keygen'
+        >>> keygen_beside("/opt/openssh/bin/ssh")
+        '/opt/openssh/bin/ssh-keygen'
+        >>> keygen_beside("./ssh")
+        './ssh-keygen'
+    """
+    directory, slash, _name = binary.rpartition("/")
+    return f"{directory}{slash}ssh-keygen"
+
+
+def _left(deadline: float) -> float:
+    return max(0.0, deadline - time.monotonic())
+
+
+def _ended_before_ssh(line: str) -> ShellResult:
+    # Its own end, never TIMED_OUT: that reads as ssh cut off mid-login, which a caller may count
+    # against the speaker's link, while here nothing reached the speaker. 124 rides beside it as
+    # timeout(1) reports a spent bound, so a report showing the number still reads right.
+    return ShellResult(end=RunEnd.NOT_STARTED, returncode=TIMED_OUT, stderr_tail=line, detail=line)
+
+
 def _not_started(reason: str) -> ShellResult:
     # This host's own line, so it is both what went wrong and the stderr tail: ssh printed nothing.
     line = _tail(reason)
diff --git a/src/soundtouch_watchdog/domain/clock_repair.py b/src/soundtouch_watchdog/domain/clock_repair.py
index ae72048..9219c29 100644
--- a/src/soundtouch_watchdog/domain/clock_repair.py
+++ b/src/soundtouch_watchdog/domain/clock_repair.py
@@ -47,10 +47,11 @@ __all__ = [
 #: ssh's own exit status when it could not connect or authenticate.
 _SSH_FAILED = 255
 #: The ends of a call this host cut short before ssh could have got in, so ntpd never ran on the
-#: speaker: out of time, or no ssh that could be started. A call stopped for printing past its cap
+#: speaker: out of time, no ssh that could be started, or ssh never started because the call's time
+#: went waiting for another speaker's first contact. A call stopped for printing past its cap
 #: is not one: only a session that got in prints that much, so it keeps the speaker's window like
 #: any other failed ntpd.
-_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND})
+_NEVER_GOT_IN = frozenset({RunEnd.TIMED_OUT, RunEnd.NOT_STARTABLE, RunEnd.NOT_FOUND, RunEnd.NOT_STARTED})
 
 
 class ClockRepairResult(StrEnum):
diff --git a/src/soundtouch_watchdog/domain/shell.py b/src/soundtouch_watchdog/domain/shell.py
index 6332719..51a5798 100644
--- a/src/soundtouch_watchdog/domain/shell.py
+++ b/src/soundtouch_watchdog/domain/shell.py
@@ -27,6 +27,9 @@ class RunEnd(StrEnum):
         NOT_STARTABLE: The program exists but could not be started (no execute bit, a directory,
             an ``execve`` refusal), or the caller refused to start it.
         NOT_FOUND: No such program.
+        NOT_STARTED: ssh was never started: the call's time went before it could (a wait for
+            another speaker's first ssh contact, or a ``known_hosts`` lookup that used it up). A
+            local end of its own, never a timeout of ssh: nothing reached the speaker.
     """
 
     EXITED = "exited"
@@ -34,6 +37,7 @@ class RunEnd(StrEnum):
     OVER_CAP = "over-cap"
     NOT_STARTABLE = "not-startable"
     NOT_FOUND = "not-found"
+    NOT_STARTED = "not-started"
 
 
 @dataclass(frozen=True, slots=True)
```

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

````diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index 91605d8..f23ca3d 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -41,6 +41,11 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   alert went out more than `cooldown_s` ago.
 
 ### Changed
+- A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
+  watchdog asks `ssh-keygen -F` (the one beside `[watchdog.ssh] binary` when that is a path)
+  whether a speaker is already in the file and remembers a yes while `serve` runs; the wait for
+  another speaker's first contact counts against the call's own timeout, and a call that waits it
+  out ends as not started, never as a timeout of ssh.
 - **`[watchdog.repair.clock] ssh_user` and `ssh_binary` moved to `[watchdog.ssh] user` and
   `binary`**, shipped in the new `68-watchdog-reachability.toml`: one ssh login for everything the
   watchdog runs over ssh. A configuration that still sets either old key is refused (exit 78) with
diff --git a/CONFIG.md b/CONFIG.md
index 876067c..5853c71 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -1197,6 +1197,13 @@ logs in to a speaker; today that is the clock repair's.
 - A configuration that sets `ssh_user` or `ssh_binary` in `[watchdog.repair.clock]` is refused
   (exit 78), each with a message naming its key here: set `user` and `binary` in `[watchdog.ssh]`
   instead.
+- A speaker's first ssh contact runs alone: while one ssh learns a speaker's key into
+  `known_hosts`, no other ssh to a speaker not yet in that file starts, so no two append to it at
+  once. Whether an address is in the file is asked of `ssh-keygen -F` until it says yes, then not
+  again while `serve` runs (a changed host key asks again): the `ssh-keygen` beside `binary` when
+  `binary` is a path, else the one found on `PATH`. A call that waits its whole timeout for
+  another speaker's first contact ends as not started: ssh never ran, so the clock repair counts
+  it as never got in and keeps no window for that speaker.
 
 ```toml
 [watchdog.ssh]
````

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_clock_repair_plan.py tests/test_domain_shell.py tests/test_first_contact.py tests/test_speaker_shell.py tests/test_ssh_clock.py -q -p no:cacheprovider`

Expected: `194 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t5.json`:

```json
{
 "tests": [
  "tests/test_first_contact.py::test_two_first_contacts_never_run_at_once",
  "tests/test_first_contact.py::test_speakers_in_known_hosts_run_at_once_and_are_looked_up_once",
  "tests/test_first_contact.py::test_a_changed_host_key_sends_the_speaker_back_under_the_lock",
  "tests/test_first_contact.py::test_a_call_that_waits_out_another_speaker_s_first_contact_never_starts_ssh",
  "tests/test_first_contact.py::test_the_known_hosts_lookup_counts_against_the_call_s_timeout",
  "tests/test_first_contact.py::test_the_lookup_asks_the_ssh_keygen_beside_the_configured_ssh[ssh-ssh-keygen]",
  "tests/test_first_contact.py::test_the_lookup_asks_the_ssh_keygen_beside_the_configured_ssh[/opt/openssh/bin/ssh-/opt/openssh/bin/ssh-keygen]",
  "tests/test_first_contact.py::test_the_lookup_asks_the_ssh_keygen_beside_the_configured_ssh[./ssh-./ssh-keygen]",
  "tests/test_first_contact.py::test_an_ssh_keygen_that_cannot_be_started_leaves_each_call_to_run_alone",
  "tests/test_first_contact.py::test_the_clock_repair_on_another_shell_waits_for_the_same_first_contact",
  "tests/test_first_contact.py::test_a_call_that_waited_and_then_ran_out_of_time_in_ssh_says_it_waited",
  "tests/test_first_contact.py::test_a_call_to_a_known_address_never_waits_for_another_s_first_contact",
  "tests/test_clock_repair_plan.py"
 ],
 "arms": [
  {
   "label": "no-lock-for-unknown",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        # Only a lock another call holds is a wait: it is what cuts ssh's time short.\n        waited = not _FIRST_CONTACT.acquire(blocking=False)\n        if waited and not _FIRST_CONTACT.acquire(timeout=_left(deadline)):\n            result = _ended_before_ssh(_WAITED)\n        else:\n            try:\n                result = self._call(address, command, deadline=deadline)\n            finally:\n                _FIRST_CONTACT.release()\n        return replace(result, waited_for_first_contact=waited)\n",
   "new": "        return self._call(address, command, deadline=deadline)\n"
  },
  {
   "label": "per-instance-lock",
   "mutations": [
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "        self._keygen = keygen_beside(ssh.binary)\n",
     "new": "        self._keygen = keygen_beside(ssh.binary)\n        self._first_contact = threading.Lock()\n"
    },
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "_FIRST_CONTACT.acquire(blocking=False)",
     "new": "self._first_contact.acquire(blocking=False)"
    },
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "_FIRST_CONTACT.acquire(timeout=",
     "new": "self._first_contact.acquire(timeout="
    },
    {
     "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
     "old": "_FIRST_CONTACT.release()",
     "new": "self._first_contact.release()"
    }
   ]
  },
  {
   "label": "cache-kept-on-host-key",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "                _KNOWN.discard((str(self._known_hosts), ip))\n",
   "new": "                pass\n"
  },
  {
   "label": "lock-wait-unbounded",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "_FIRST_CONTACT.acquire(timeout=_left(deadline))",
   "new": "_FIRST_CONTACT.acquire()"
  },
  {
   "label": "keygen-rc-ignored",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "return found.end is RunEnd.EXITED and found.returncode == 0",
   "new": "return found.end is RunEnd.EXITED"
  },
  {
   "label": "keygen-not-sibling",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "self._keygen = keygen_beside(ssh.binary)",
   "new": "self._keygen = \"ssh-keygen\""
  },
  {
   "label": "lookup-not-bounded-by-the-call",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "min(KNOWN_HOSTS_CHECK_TIMEOUT_S, _left(deadline))",
   "new": "KNOWN_HOSTS_CHECK_TIMEOUT_S"
  },
  {
   "label": "no-time-left-starts-ssh",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        if left <= 0:\n            # run_bounded would start ssh only to kill it at once.\n            return _ended_before_ssh(_NO_TIME_LEFT)\n",
   "new": ""
  },
  {
   "label": "unstartable-keygen-counts-as-found",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "the call runs under the lock.\n            return False",
   "new": "the call runs under the lock.\n            return True"
  },
  {
   "label": "waited-is-timed-out",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "return ShellResult(end=RunEnd.NOT_STARTED, returncode=TIMED_OUT,",
   "new": "return ShellResult(end=RunEnd.TIMED_OUT, returncode=TIMED_OUT,"
  },
  {
   "label": "not-started-keeps-window",
   "file": "src/soundtouch_watchdog/domain/clock_repair.py",
   "old": "RunEnd.NOT_FOUND, RunEnd.NOT_STARTED})",
   "new": "RunEnd.NOT_FOUND})"
  },
  {
   "label": "waited-flag-never-set",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "        return replace(result, waited_for_first_contact=waited)\n",
   "new": "        return result\n"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t5.json" --timeout 300 --log-dir "$SCR/arms-t5"`

Expected: `baseline: GREEN`, 12 `KILLED` lines (`no-lock-for-unknown`, `per-instance-lock`, `cache-kept-on-host-key`, `lock-wait-unbounded`, `keygen-rc-ignored`, `keygen-not-sibling`, `lookup-not-bounded-by-the-call`, `no-time-left-starts-ssh`, `unstartable-keygen-counts-as-found`, `waited-is-timed-out`, `not-started-keeps-window`, `waited-flag-never-set`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t5.txt` holding this message:

```text
feat(speaker): a speaker's first ssh contact runs alone, process-wide (31 Task 5)

With the Wi-Fi sampler's threads and the clock repair, several ssh processes may
make a first contact at once, and each appends the learnt key to the one
known_hosts (StrictHostKeyChecking=accept-new). Concurrent appends are argued
safe, not measured, so first contacts now run under one module-level lock in
adapters/speaker/ssh.py, shared by every SpeakerShell in the process.

- SpeakerShell.run asks `ssh-keygen -F <address> -f <known_hosts>` (the
  ssh-keygen beside [watchdog.ssh] binary when that is a path, else the one on
  PATH), bounded by KNOWN_HOSTS_CHECK_TIMEOUT_S (5 s) and by what is left of
  timeout_s. Exit 0 registers the (known_hosts, address) pair and the call runs
  unlocked; anything else (not found, a missing file, a timeout, an
  ssh-keygen that cannot start) runs the ssh call holding the lock.
- The lookup and the lock wait count against timeout_s; ssh gets what is left.
  A call that cannot take the lock in time, or has no time left, ends
  with the new RunEnd.NOT_STARTED (returncode 124 beside it) without
  starting ssh, its detail saying why.
- A changed host key drops the pair, so the first contact after the owner ran
  the printed ssh-keygen -R runs under the lock again.
- Memory: the registry holds one pair per speaker address found in the file.

Such a call is its own local end, never TIMED_OUT: nothing reached the
speaker, so a caller must not read it as a timeout of ssh (a Wi-Fi sample
would count it against the link). The clock repair counts NOT_STARTED as
never got in, so it keeps no window; 124 is kept beside it as timeout(1)
reports a spent bound, so reports that print the number read the same.
A call that had to wait for another call's first contact sets
ShellResult.waited_for_first_contact on every result (a lock taken at once and
a known address leave it False), so a timeout after a wait that left ssh too
little time can be told from the speaker's own.

Tests (tests/test_first_contact.py) run real #!/bin/sh stand-ins named ssh and
ssh-keygen that log their runs; the order of the log lines shows overlap.
Two recorder tests now see the lookup before the ssh call.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t5.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 6: M2 [watchdog.wifi] settings, their load refusals, and the ssh lookup while sampling is on

> **As the code now stands (D-30, `f0116a8`; the dedicated review):** the blocks below are Task 6
> as first built. Since D-30 a missing `ssh-keygen` is an `ssh-missing` problem only while sampling
> is on; with sampling off it is a warning in the log. `_ssh_problems` checks `which(ssh.binary)`
> as below and then hands a found ssh to `_keygen_problem(ssh, *, which)`, which returns no problem
> when `which(ssh.keygen) is not None`, logs the warning when `SshNeed.WIFI_SAMPLING not in
> ssh.needed_by`, and otherwise returns one problem: `{SshNeed.WIFI_SAMPLING.state}, but this user
> finds no ssh-keygen program '<keygen>', the one that goes with ssh '<binary>': without it every ssh
> call is a first contact and runs alone under the process-wide lock, so the sampler reaches the
> speakers one at a time (install the ssh-keygen of that ssh client)`. `SshNeed.state` and `.loss`
> are exhaustive matches. The test `test_a_found_ssh_whose_ssh_keygen_is_not_found_is_a_problem_naming_ssh_keygen`
> became `..._is_a_problem_while_sampling_is_on` (sampling alone and with the clock repair) and
> `..._is_only_a_warning_while_sampling_is_off`. The battery arm `keygen-not-looked-up` reads today:
> `"old": "    if which(ssh.keygen) is not None:\n"`, `"new": "    if which(ssh.binary) is not None:\n"`
> (KILLED by the sampling-on test, run in the dedicated review). `[watchdog.wifi] exclude` matches a
> name as written and a device id in any case (`domain.wifi.excludes`), and its refusal names an
> invisible formatting character too.

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/self_check.py`
- Modify: `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Modify: `src/soundtouch_watchdog/application/self_check.py`
- Test: `tests/test_cli_self_check.py`
- Test: `tests/test_watchdog_settings.py`
- Test (new): `tests/test_wifi_settings.py`

**Skills:** none

**Interfaces:**
- Consumes: M1's `SshSettings` at `WatchdogSettings.ssh`; `IntervalSettings.pass_deadline_s`; self-check's ssh lookup (`ProblemKind.SSH_MISSING`); Task 5's `keygen_beside`.
- Produces (read off the built commit):
  - `adapters/config/watchdog.py`: `WifiSettings(enabled: bool = ..., exclude: tuple[str, ...] = ..., sample_interval_s: int = ..., tcp_timeout_s: float = ..., ssh_timeout_s: int = ..., max_parallel: int = ..., retention_days: int = ...) with .probe_s -> float`; `WatchdogSettings(service_url: str = ..., clock_tolerance_s: int = ..., timeouts: Timeouts = ..., admin: AdminCredentials = ..., intervals: Intervals = ..., thresholds: Thresholds = ..., alerts: AlertSettings = ..., heartbeat: HeartbeatSettings = ..., ntfy: NtfySettings = ..., messages: MessagesSettings = ..., state: StateSettings = ..., repair: RepairSettings = ..., ssh: SshSettings = ..., wifi: WifiSettings = ..., service_manager: ServiceManagerSettings = ...)`
  - `application/self_check.py`: `SshNeed (CLOCK_REPAIR, WIFI_SAMPLING)`; `SshUse(binary: str, needed_by: tuple[SshNeed, ...], keygen: str)`; `SelfCheckConfig(notifiers: tuple[str, ...], health_notifiers: tuple[str, ...], heartbeat: bool, site_pass_s: int, stale_after_site_intervals: int, no_notifier: str, sends_nothing: bool, sends_nothing_message: str, ssh: SshUse | None = ..., repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ..., account_ending_chars: int = ..., latch_words: LatchWords, short_listed: bool = ...)`

**Out of scope** - do NOT touch, though they look related:
- The keys of M3 to M5 (`link_back_samples`, `report_at`, `report_days`, `import_jsonl`): each arrives with the milestone that reads it (D-13).
- `install_verdict`: `ssh-missing` keeps failing an install (D-11).

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- a configuration that loads today stops loading with `[watchdog.wifi]` absent or `enabled = false`.

- [ ] **Step 1: Write the failing tests**

Settings are loaded through the real `WatchdogSettings` validation and the real layered loader; self-check runs through its CLI command with the program lookup pointed at a `PATH` in `tmp_path`.

Create `tests/test_wifi_settings.py`:

```python
"""The ``[watchdog.wifi]`` settings: off by default, every bound and both probe-time refusals.

Nothing samples while ``enabled`` is false, yet the values are checked whatever it says: a probe
that cannot fit in one sample interval is refused always, one that outlasts the pass deadline only
while sampling is on (a stop of ``serve`` waits for the running probes). Sampling, like the live
clock repair, keeps the speakers' host keys beside the state file, so a state directory ssh would
read as another path is refused while either is on, naming which.
"""

from __future__ import annotations

import socket
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from soundtouch_watchdog import __init__conf__
from soundtouch_watchdog.adapters.cli.config_load import load_config
from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, load_watchdog_settings
from soundtouch_watchdog.composition import build_production

if TYPE_CHECKING:
    from soundtouch_watchdog.adapters.config.watchdog import WifiSettings

SERVICE = {"service_url": "http://192.0.2.10:8000"}
REACHABILITY_FILE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "soundtouch_watchdog"
    / "adapters"
    / "config"
    / "defaultconfig.d"
    / "68-watchdog-reachability.toml"
)
#: The defaults as the design's section 10 states them, for the keys this release ships.
DEFAULTS = {
    "enabled": False,
    "exclude": (),
    "sample_interval_s": 60,
    "tcp_timeout_s": 3.0,
    "ssh_timeout_s": 30,
    "max_parallel": 8,
    "retention_days": 14,
}
#: Budgets small enough that a 30 s pass deadline outlasts one slow pass (five service calls, a
#: speaker read and a stream probe: 20 s), so the deadline check is the only one that decides.
SHORT_TIMEOUTS = {"service_call_budget_s": 2.0, "speaker_budget_s": 5.0, "stream_budget_s": 5.0}
LIVE_CLOCK_REPAIR = {"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}
WIFI_ON = {"enabled": True}
#: What the state directory refusal names for each user of the speakers' known_hosts.
CLOCK_USES_SSH = "the live clock repair (repair.dry_run and repair.clock.dry_run false) sets clocks over ssh"
WIFI_USES_SSH = "Wi-Fi sampling ([watchdog.wifi] enabled) logs in to the speakers over ssh"


def _settings(**sections: Any) -> WatchdogSettings:
    return load_watchdog_settings({"watchdog": {**SERVICE, **sections}})


def _wifi(**wifi: Any) -> WifiSettings:
    return _settings(wifi=wifi).wifi


def _problems(**sections: Any) -> str:
    with pytest.raises(ValidationError) as refused:
        _settings(**sections)
    return str(refused.value)


# --- defaults -----------------------------------------------------------------------------------


def test_sampling_is_off_by_default_and_the_defaults_are_the_designs() -> None:
    assert WatchdogSettings().wifi.model_dump() == DEFAULTS


def test_the_shipped_reachability_file_carries_the_wifi_table_with_the_models_defaults() -> None:
    shipped = tomllib.loads(REACHABILITY_FILE.read_text(encoding="utf-8"))["watchdog"]["wifi"]
    assert shipped == {**DEFAULTS, "exclude": []}


# --- each bound ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("sample_interval_s", 29),
        ("sample_interval_s", 3601),
        ("tcp_timeout_s", 0),
        ("tcp_timeout_s", -1.0),
        ("tcp_timeout_s", 30.5),
        ("ssh_timeout_s", 4),
        ("ssh_timeout_s", 121),
        ("max_parallel", 0),
        ("max_parallel", 65),
        ("retention_days", 0),
        ("retention_days", 366),
    ],
)
def test_a_wifi_value_out_of_range_is_refused_by_its_key(key: str, value: float) -> None:
    assert f"wifi.{key}" in _problems(wifi={key: value})


@pytest.mark.parametrize(
    "wifi",
    [
        {"sample_interval_s": 30, "ssh_timeout_s": 5},
        {"sample_interval_s": 3600},
        {"tcp_timeout_s": 30, "sample_interval_s": 3600},
        {"tcp_timeout_s": 0.1},
        {"ssh_timeout_s": 5},
        {"ssh_timeout_s": 120, "sample_interval_s": 3600},
        {"max_parallel": 1},
        {"max_parallel": 64},
        {"retention_days": 1},
        {"retention_days": 365},
    ],
    ids=repr,
)
def test_a_wifi_value_at_its_bound_loads(wifi: dict[str, Any]) -> None:
    # The refusals above also pass for a key the model does not know: this pins that each exists.
    loaded = _wifi(**wifi)
    assert {key: getattr(loaded, key) for key in wifi} == wifi


@pytest.mark.parametrize("interval", [70, 3599], ids=["70", "3599"])
def test_a_sample_interval_that_does_not_divide_the_hour_is_refused(interval: int) -> None:
    problems = _problems(wifi={"sample_interval_s": interval})
    assert "wifi.sample_interval_s" in problems
    assert "must divide 3600" in problems


@pytest.mark.parametrize("interval", [30, 45, 60, 3600])
def test_a_sample_interval_that_divides_the_hour_loads(interval: int) -> None:
    # 45 divides 3600 (80 rounds an hour); the shortest probe keeps the sum check out of the way.
    assert _wifi(sample_interval_s=interval, tcp_timeout_s=1.0, ssh_timeout_s=5).sample_interval_s == interval


# --- one probe must fit in one interval, always -------------------------------------------------


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_a_probe_that_fills_its_interval_is_refused_naming_the_three_values(*, enabled: bool) -> None:
    problems = _problems(wifi={"enabled": enabled, "tcp_timeout_s": 3, "ssh_timeout_s": 57})
    assert "wifi" in problems
    assert (
        "tcp_timeout_s (3) plus ssh_timeout_s (57) must be shorter than sample_interval_s (60): "
        "one speaker's probe must fit in one interval"
    ) in problems


def test_a_probe_just_shorter_than_its_interval_loads() -> None:
    loaded = _wifi(enabled=True, tcp_timeout_s=2.5, ssh_timeout_s=57)
    assert (loaded.tcp_timeout_s, loaded.ssh_timeout_s) == (2.5, 57)


# --- one probe must fit in the pass deadline, while sampling is on -------------------------------


def test_sampling_with_a_probe_longer_than_the_pass_deadline_is_refused_naming_its_keys() -> None:
    problems = _problems(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi=WIFI_ON)
    assert (
        "[watchdog.wifi] enabled needs wifi.tcp_timeout_s (3) plus wifi.ssh_timeout_s (30) at most "
        "intervals.pass_deadline_s (30)"
    ) in problems


def test_the_same_probe_loads_while_sampling_is_off() -> None:
    loaded = _settings(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi={"enabled": False})
    assert (loaded.intervals.pass_deadline_s, loaded.wifi.enabled) == (30, False)


def test_sampling_with_a_probe_as_long_as_the_pass_deadline_loads() -> None:
    wifi = {**WIFI_ON, "tcp_timeout_s": 25.0, "ssh_timeout_s": 5}
    loaded = _settings(timeouts=SHORT_TIMEOUTS, intervals={"pass_deadline_s": 30}, wifi=wifi)
    assert loaded.wifi.enabled


# --- exclude ------------------------------------------------------------------------------------


def test_excluded_speakers_load_as_names_or_device_ids_without_surrounding_blanks() -> None:
    assert _wifi(exclude=["Speaker 1", " F0F0F0F0F0F1 "]).exclude == ("Speaker 1", "F0F0F0F0F0F1")


@pytest.mark.parametrize("entry", ["", "   "], ids=["empty", "blanks"])
def test_a_blank_exclude_entry_is_refused_naming_its_position(entry: str) -> None:
    problems = _problems(wifi={"exclude": ["Speaker 1", entry]})
    assert "wifi.exclude" in problems
    assert "entry 2 is blank" in problems


@pytest.mark.parametrize("control", [0x1B, 0x0A, 0x202E, 0x2028], ids=["escape", "newline", "bidi", "line-sep"])
def test_an_exclude_entry_with_a_control_character_is_refused_by_position_never_by_its_text(control: int) -> None:
    entry = f"Speaker{chr(control)}Two"
    problems = _problems(wifi={"exclude": [entry]})
    assert "wifi.exclude" in problems
    assert "entry 1 holds a control character or an invisible formatting character" in problems
    assert "Speaker" not in problems


# --- the real loader: a host file and the environment --------------------------------------------


def _loaded_through_the_layers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, host_file: str, environment: dict[str, str]
) -> WatchdogSettings:
    # The host layer is <etc>/<slug>/hosts/<hostname>.toml; LIB_LAYERED_CONFIG_ETC moves <etc>,
    # and HOME and XDG_CONFIG_HOME keep the developer's own user layer out of the result.
    slug = __init__conf__.LAYEREDCONF_SLUG
    hosts = tmp_path / "etc" / slug / "hosts"
    hosts.mkdir(parents=True)
    (hosts / f"{socket.gethostname()}.toml").write_text(host_file, encoding="utf-8")
    monkeypatch.setenv("LIB_LAYERED_CONFIG_ETC", str(tmp_path / "etc"))
    for name in ("HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "user"))
    prefix = slug.upper().replace("-", "_")
    for key, value in environment.items():
        monkeypatch.setenv(f"{prefix}___WATCHDOG__WIFI__{key}", value)
    config, refused = load_config(
        build_production(), profile=None, env_file=str(tmp_path / "absent.env"), set_overrides=()
    )
    assert refused == ""
    return load_watchdog_settings(config.as_dict())


@pytest.mark.usefixtures("clear_config_cache")
def test_sampling_switched_on_in_a_host_file_loads_with_the_environments_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_file = '[watchdog]\nservice_url = "http://192.0.2.10:8000"\n\n[watchdog.wifi]\nenabled = true\n'
    environment = {"EXCLUDE": '["Speaker 2"]', "TCP_TIMEOUT_S": "2.5"}
    wifi = _loaded_through_the_layers(monkeypatch, tmp_path, host_file=host_file, environment=environment).wifi
    assert (wifi.enabled, wifi.exclude, wifi.tcp_timeout_s, wifi.sample_interval_s) == (True, ("Speaker 2",), 2.5, 60)


@pytest.mark.usefixtures("clear_config_cache")
def test_an_interval_from_the_environment_that_does_not_divide_the_hour_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host_file = "[watchdog.wifi]\nenabled = true\n"
    with pytest.raises(ValidationError) as refused:
        _loaded_through_the_layers(monkeypatch, tmp_path, host_file=host_file, environment={"SAMPLE_INTERVAL_S": "70"})
    assert "wifi.sample_interval_s" in str(refused.value)


# --- the speakers' known_hosts ------------------------------------------------------------------


def _state_ssh_misreads(tmp_path: Path) -> dict[str, str]:
    # ssh reads '%' in its UserKnownHostsFile option as a token.
    return {"directory": str(tmp_path / "100%")}


def test_a_state_directory_ssh_would_misread_is_refused_while_only_sampling_is_on(tmp_path: Path) -> None:
    problems = _problems(state=_state_ssh_misreads(tmp_path), wifi=WIFI_ON)
    assert f"{WIFI_USES_SSH}, and state.directory cannot hold its known_hosts" in problems
    assert "clock" not in problems
    assert "a percent sign" in problems


def test_a_state_directory_ssh_would_misread_names_both_users_while_both_are_on(tmp_path: Path) -> None:
    problems = _problems(
        state=_state_ssh_misreads(tmp_path),
        wifi=WIFI_ON,
        repair=LIVE_CLOCK_REPAIR,
        intervals={"pass_deadline_s": 400},
    )
    assert f"{CLOCK_USES_SSH} and {WIFI_USES_SSH}, and state.directory cannot hold their known_hosts" in problems


def test_a_state_directory_ssh_would_misread_loads_while_nothing_runs_ssh(tmp_path: Path) -> None:
    assert _settings(state=_state_ssh_misreads(tmp_path), wifi={"enabled": False}).state.directory.endswith("100%")
```

Patch `tests/test_cli_self_check.py`, `tests/test_watchdog_settings.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_cli_self_check.py b/tests/test_cli_self_check.py
index fde1941..b32ca4f 100644
--- a/tests/test_cli_self_check.py
+++ b/tests/test_cli_self_check.py
@@ -876,6 +876,8 @@ def test_a_read_only_state_file_is_no_problem_as_a_save_replaces_it_through_the_
 #: no speaker_service_url; every enabled repair needs a pass deadline that holds its budget.
 _LIVE_CLOCK_REPAIR: dict[str, Any] = {"enabled": True, "dry_run": False, "kinds": ["clock-reset"]}
 _SSH = "/opt/ssh/bin/ssh"
+#: The ssh-keygen beside it, which the speaker shell asks whether a speaker is in known_hosts.
+_KEYGEN = "/opt/ssh/bin/ssh-keygen"
 
 
 def _clock_data(tmp_path: Path, **repair: Any) -> dict[str, Any]:
@@ -902,11 +904,14 @@ def test_a_live_clock_repair_whose_ssh_this_user_does_not_find_is_a_problem(
 
 
 def test_a_live_clock_repair_whose_configured_ssh_is_found_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
-    # Only the configured program is found: looking up any other name would report it missing.
+    # Only the configured program and its ssh-keygen are found: looking up any other name would
+    # report it missing.
     data = _clock_data(tmp_path)
     data["watchdog"]["ssh"] = {"binary": _SSH}
     _saved(data)
-    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {_SSH: _SSH}))
+    result = cli_runner.invoke(
+        cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {_SSH: _SSH, _KEYGEN: _KEYGEN})
+    )
     assert result.exit_code == 0, result.output
     assert _kinds(result) == []
 
@@ -926,6 +931,89 @@ def test_a_clock_repair_that_is_not_live_reports_no_missing_ssh(
     assert _kinds(result) == []
 
 
+# --- Wi-Fi sampling's ssh -----------------------------------------------------------------------
+
+#: What follows the name of what needs ssh, as the clock repair's problem said it before sampling.
+_NO_SSH = "but this user finds no ssh program 'ssh': serve cannot "
+_INSTALL_HINT = " (install an ssh client, or name the one to run in [watchdog.ssh] binary)"
+
+
+def _ssh_data(tmp_path: Path, *, clock: bool, sampling: bool) -> dict[str, Any]:
+    repair = _LIVE_CLOCK_REPAIR if clock else {}
+    return _data(tmp_path, intervals={"pass_deadline_s": 400}, repair=repair, wifi={"enabled": sampling})
+
+
+@pytest.mark.parametrize(
+    ("clock", "sampling", "said"),
+    [
+        pytest.param(False, True, f"Wi-Fi sampling is on, {_NO_SSH}sample the speakers' Wi-Fi", id="sampling"),
+        pytest.param(True, False, f"the clock repair is live, {_NO_SSH}set a reset clock", id="clock-repair"),
+        pytest.param(
+            True,
+            True,
+            f"the clock repair is live and Wi-Fi sampling is on, {_NO_SSH}set a reset clock or sample the "
+            "speakers' Wi-Fi",
+            id="both",
+        ),
+    ],
+)
+def test_ssh_not_found_while_something_runs_it_is_a_problem_naming_what_needs_it(
+    cli_runner: CliRunner, tmp_path: Path, *, clock: bool, sampling: bool, said: str
+) -> None:
+    data = _ssh_data(tmp_path, clock=clock, sampling=sampling)
+    _saved(data)
+    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {}))
+    assert result.exit_code == 1, result.output
+    (problem,) = _envelope(result)["data"]["problems"]
+    assert (problem["kind"], problem["message"]) == ("ssh-missing", said + _INSTALL_HINT)
+
+
+def test_neither_the_clock_repair_nor_sampling_on_looks_for_no_ssh(cli_runner: CliRunner, tmp_path: Path) -> None:
+    data = _ssh_data(tmp_path, clock=False, sampling=False)
+    _saved(data)
+    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {}))
+    assert result.exit_code == 0, result.output
+    assert _kinds(result) == []
+
+
+def test_sampling_whose_configured_ssh_is_found_is_no_problem(cli_runner: CliRunner, tmp_path: Path) -> None:
+    # Only the configured program and its ssh-keygen are found: looking up any other name would
+    # report it missing.
+    data = _ssh_data(tmp_path, clock=False, sampling=True)
+    data["watchdog"]["ssh"] = {"binary": _SSH}
+    _saved(data)
+    result = cli_runner.invoke(
+        cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {_SSH: _SSH, _KEYGEN: _KEYGEN})
+    )
+    assert result.exit_code == 0, result.output
+    assert _kinds(result) == []
+
+
+@pytest.mark.parametrize(
+    ("clock", "sampling", "states"),
+    [
+        pytest.param(False, True, "Wi-Fi sampling is on", id="sampling"),
+        pytest.param(True, False, "the clock repair is live", id="clock-repair"),
+    ],
+)
+def test_a_found_ssh_whose_ssh_keygen_is_not_found_is_a_problem_naming_ssh_keygen(
+    cli_runner: CliRunner, tmp_path: Path, *, clock: bool, sampling: bool, states: str
+) -> None:
+    # Without it the speaker shell cannot tell a known speaker: every call is a first contact.
+    data = _ssh_data(tmp_path, clock=clock, sampling=sampling)
+    data["watchdog"]["ssh"] = {"binary": _SSH}
+    _saved(data)
+    result = cli_runner.invoke(cli_mod.cli, ["self-check", "--json"], obj=_finding(data, {_SSH: _SSH}))
+    assert result.exit_code == 1, result.output
+    (problem,) = _envelope(result)["data"]["problems"]
+    assert (problem["kind"], problem["message"]) == (
+        "ssh-missing",
+        f"{states}, but this user finds no ssh-keygen program '{_KEYGEN}', the one that goes with ssh "
+        f"'{_SSH}': without it every ssh call is a first contact and runs alone under the process-wide "
+        "lock, so serve reaches the speakers one at a time (install the ssh-keygen of that ssh client)",
+    )
+
+
 # --- the lock -----------------------------------------------------------------------------------
 
 
diff --git a/tests/test_watchdog_settings.py b/tests/test_watchdog_settings.py
index 90bfa29..0bee058 100644
--- a/tests/test_watchdog_settings.py
+++ b/tests/test_watchdog_settings.py
@@ -68,7 +68,7 @@ SHIPPED_GROUPS: dict[str, set[str]] = {
         "watchdog.repair.wedged",
     },
     "67-watchdog-service-manager.toml": {"watchdog.service_manager"},
-    "68-watchdog-reachability.toml": {"watchdog.ssh"},
+    "68-watchdog-reachability.toml": {"watchdog.ssh", "watchdog.wifi"},
 }
 
 
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_cli_self_check.py tests/test_watchdog_settings.py tests/test_wifi_settings.py -q -p no:cacheprovider`

Expected: `55 failed, 246 passed` (no `wifi` attribute, `[watchdog.wifi]` refused as an extra key, the self-check texts that do not name sampling or `ssh-keygen` yet).

- [ ] **Step 3: Write the implementation**

Patch `src/soundtouch_watchdog/adapters/cli/commands/self_check.py`, `src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml`, `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/application/self_check.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/commands/self_check.py b/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
index 3c89896..9e0a7d6 100644
--- a/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
+++ b/src/soundtouch_watchdog/adapters/cli/commands/self_check.py
@@ -11,11 +11,14 @@ import rich_click as click
 from click.exceptions import Exit
 
 from soundtouch_watchdog.adapters.config.watchdog import account_repair_policy, message_routing, serve_stop_sizing
+from soundtouch_watchdog.adapters.speaker.ssh import keygen_beside
 from soundtouch_watchdog.application.check import CheckVerdict
 from soundtouch_watchdog.application.self_check import (
     ProblemKind,
     SelfCheckConfig,
     SelfCheckVerdict,
+    SshNeed,
+    SshUse,
     run_self_check,
     state_refusal,
 )
@@ -83,8 +86,8 @@ def cli_self_check(ctx: click.Context, *, speakers: int, streams: int, as_json:
     It checks the configuration, that a notifier is configured, that one configured notifier
     carries both the ``account-short`` alert and the repair reports while account repair is on (dry
     run included; refused otherwise, with no notifier at all among it), that this user finds the
-    clock repair's ssh program while that repair is live, that this user may read and write the state
-    file and its directory and take the state lock, and whether another process holds the lock now
+    ssh program while the clock repair is live or Wi-Fi sampling is on, that this user may read and
+    write the state file and its directory and take the state lock, and whether another process holds the lock now
     (never waited for). The state is read without the lock and nothing in it is changed: a corrupt
     file is left for serve. Then: the last completed pass and its age, failing passes, a corrupt
     state not yet reported, alerting keys, failing notifiers, each repair kind's mode (live or dry
@@ -134,8 +137,7 @@ def cli_self_check(ctx: click.Context, *, speakers: int, streams: int, as_json:
         no_notifier=NO_NOTIFIER,
         sends_nothing=routing.sends_nothing,
         sends_nothing_message=SENDS_NOTHING,
-        # The rule that builds serve's clock setter (composition.clock_setter_for): ssh only then.
-        clock_ssh=settings.ssh.binary if settings.repair.sets_clocks else None,
+        ssh=_ssh_use(settings),
         repair_modes=settings.repair.repair_modes,
         account_ending_chars=settings.alerts.account_ending_chars,
         latch_words=latch_words(settings.repair.kinds),
@@ -165,6 +167,26 @@ def cli_self_check(ctx: click.Context, *, speakers: int, streams: int, as_json:
     ctx.exit(_EXIT[report.verdict])
 
 
+def _ssh_use(settings: WatchdogSettings) -> SshUse | None:
+    """The ssh ``serve`` runs under these settings and what runs it; ``None`` while nothing does.
+
+    The clock repair runs it while it sets clocks (the rule that builds serve's clock setter,
+    composition.clock_setter_for), the Wi-Fi sampler while it is enabled. The ``ssh-keygen`` looked
+    up beside it is the one the speaker shell runs (:func:`~.speaker.ssh.keygen_beside`).
+    """
+    needs = tuple(
+        need
+        for need, on in (
+            (SshNeed.CLOCK_REPAIR, settings.repair.sets_clocks),
+            (SshNeed.WIFI_SAMPLING, settings.wifi.enabled),
+        )
+        if on
+    )
+    if not needs:
+        return None
+    return SshUse(binary=settings.ssh.binary, needed_by=needs, keygen=keygen_beside(settings.ssh.binary))
+
+
 def _state_problems(cli_ctx: CLIContext, settings: WatchdogSettings) -> tuple[RefusalProblem, ...]:
     """What the report would call configuration about the state file, read as the report reads it, changing nothing.
 
diff --git a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
index 5c01c47..eb33807 100644
--- a/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
+++ b/src/soundtouch_watchdog/adapters/config/defaultconfig.d/68-watchdog-reachability.toml
@@ -1,13 +1,14 @@
 # ==============================================================================
-# Watchdog reachability - how the watchdog logs in to a speaker over ssh
+# Watchdog reachability - how the watchdog logs in to a speaker over ssh, and the
+# Wi-Fi sampler that does so every minute
 # ==============================================================================
 #
 # Environment variables and .env keys are named as in 60-watchdog-site.toml, e.g.
 #   SOUNDTOUCH_WATCHDOG___WATCHDOG__SSH__USER=root
 #
 [watchdog.ssh]
-# Every ssh the watchdog runs logs in as this table says: today the clock repair's
-# ([watchdog.repair.clock]). A configuration that still sets ssh_user or ssh_binary in
+# Every ssh the watchdog runs logs in as this table says: the clock repair's
+# ([watchdog.repair.clock]) and the Wi-Fi sampler's ([watchdog.wifi]). A configuration that still sets ssh_user or ssh_binary in
 # [watchdog.repair.clock] is refused (exit 78) with a message naming the key here.
 
 # Purpose: The user ssh logs in to a speaker as
@@ -18,3 +19,40 @@ user = "root"
 # Purpose: The ssh client program, a name found on PATH or an absolute path
 # Type: string, not empty, without control characters (NUL included)
 binary = "ssh"
+
+[watchdog.wifi]
+# The Wi-Fi sampler: while enabled, serve probes every Wi-Fi speaker once per sample interval
+# (a TCP connect to port 8090, then one ssh call reading the speaker's link). Nothing is sampled
+# while enabled is false; every value below is checked all the same. Turn it on per site, in that
+# site's host configuration. tcp_timeout_s + ssh_timeout_s (one speaker's worst case) must be
+# shorter than sample_interval_s, and while enabled it must not exceed
+# [watchdog.intervals] pass_deadline_s (a stop of serve waits for the probes already running).
+# While enabled, the state directory holds the speakers' known_hosts, as for the clock repair.
+
+# Purpose: Sample the Wi-Fi speakers' link
+# Type: boolean
+enabled = false
+
+# Purpose: Speakers never sampled, each by its name or its device id
+# Type: list of strings, each non-blank and free of control characters
+exclude = []
+
+# Purpose: Seconds between two samples of a speaker, on the wall-clock grid
+# Type: integer, 30..3600, dividing 3600 (so the grid and the hourly cells line up)
+sample_interval_s = 60
+
+# Purpose: Seconds port 8090 has to accept the connect for the speaker to count as reachable
+# Type: number, above 0 and at most 30
+tcp_timeout_s = 3.0
+
+# Purpose: Seconds one ssh call to the speaker may take, whole
+# Type: integer, 5..120
+ssh_timeout_s = 30
+
+# Purpose: Speakers probed at once; more are probed in waves
+# Type: integer, 1..64
+max_parallel = 8
+
+# Purpose: Days of samples kept
+# Type: integer, 1..365
+retention_days = 14
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index 56f6927..dcc9456 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -95,6 +95,7 @@ __all__ = [
     "Timeouts",
     "WatchdogSettings",
     "WedgedRepairSettings",
+    "WifiSettings",
     "account_repair_policy",
     "alert_policy",
     "budget_advice",
@@ -562,6 +563,78 @@ class SshSettings(BaseModel, frozen=True, extra="forbid"):
         return value
 
 
+#: The sample interval must divide this, so the sampling grid and the hourly cells of the report line up.
+_HOUR_S = 3600
+
+
+class WifiSettings(BaseModel, frozen=True, extra="forbid"):
+    """Whether ``serve`` samples the Wi-Fi speakers' link, and how: ``[watchdog.wifi]``.
+
+    Nothing samples while ``enabled`` is false; every value is checked all the same, so switching
+    it on at a site never meets a refusal the shipped file hid. One speaker's probe is a TCP
+    connect bounded by ``tcp_timeout_s`` and one ssh call bounded by ``ssh_timeout_s``, so their
+    sum is its worst case: it must be shorter than ``sample_interval_s``, or a round of one speaker
+    could never fit its interval. While sampling is on it must not exceed the pass deadline either
+    (checked by :class:`WatchdogSettings`, which sees the deadline). ``sample_interval_s`` divides
+    3600, so the grid and the hourly cells line up. ``exclude`` holds speaker names or device ids
+    never sampled, each kept without surrounding blanks; a blank entry, or one holding a control
+    or invisible formatting character, is refused by its position (its text may not print safely).
+    The whole list is held, one string per entry, as the configuration writes it.
+
+    Examples:
+        >>> WifiSettings().enabled, WifiSettings().sample_interval_s
+        (False, 60)
+        >>> WifiSettings(exclude=(" Speaker 1 ",)).exclude
+        ('Speaker 1',)
+    """
+
+    enabled: bool = False
+    exclude: tuple[str, ...] = ()
+    sample_interval_s: int = Field(default=60, ge=30, le=_HOUR_S)
+    tcp_timeout_s: float = Field(default=3.0, gt=0, le=30)
+    ssh_timeout_s: int = Field(default=30, ge=5, le=120)
+    max_parallel: int = Field(default=8, ge=1, le=64)
+    retention_days: int = Field(default=14, ge=1, le=365)
+
+    @field_validator("exclude")
+    @classmethod
+    def _named_entries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
+        cleaned = tuple(entry.strip() for entry in value)
+        for position, entry in enumerate(cleaned, start=1):
+            if not entry:
+                raise ValueError(f"entry {position} is blank; remove it")
+            # The position, never the text: a refused entry is what may not print safely.
+            if any(is_control_character(character) for character in entry):
+                raise ValueError(f"entry {position} holds a control character or an invisible formatting character")
+        return cleaned
+
+    @field_validator("sample_interval_s")
+    @classmethod
+    def _divides_the_hour(cls, value: int) -> int:
+        if _HOUR_S % value:
+            raise ValueError(f"must divide {_HOUR_S}, so the sampling grid and the hourly cells line up")
+        return value
+
+    @model_validator(mode="after")
+    def _one_probe_fits_one_interval(self) -> WifiSettings:
+        if self.tcp_timeout_s + self.ssh_timeout_s >= self.sample_interval_s:
+            raise ValueError(
+                f"tcp_timeout_s ({self.tcp_timeout_s:g}) plus ssh_timeout_s ({self.ssh_timeout_s}) must be shorter "
+                f"than sample_interval_s ({self.sample_interval_s}): one speaker's probe must fit in one interval"
+            )
+        return self
+
+    @property
+    def probe_s(self) -> float:
+        """One speaker's worst case: the TCP connect's bound plus the ssh call's.
+
+        Examples:
+            >>> WifiSettings().probe_s
+            33.0
+        """
+        return self.tcp_timeout_s + self.ssh_timeout_s
+
+
 class ClockRepairSettings(BaseModel, frozen=True, extra="forbid"):
     """How a ``clock-reset`` repair reaches a speaker: ntpd over ssh, as ``[watchdog.ssh]`` logs in.
 
@@ -1090,6 +1163,7 @@ class WatchdogSettings(BaseModel, frozen=True, extra="forbid", hide_input_in_err
     state: StateSettings = Field(default_factory=StateSettings)
     repair: RepairSettings = Field(default_factory=RepairSettings)
     ssh: SshSettings = Field(default_factory=SshSettings)
+    wifi: WifiSettings = Field(default_factory=WifiSettings)
     service_manager: ServiceManagerSettings = Field(default_factory=ServiceManagerSettings)
 
     @field_validator("service_url")
@@ -1125,7 +1199,12 @@ class WatchdogSettings(BaseModel, frozen=True, extra="forbid", hide_input_in_err
         # every check here together, so following the messages loads.
         problems = [
             problem
-            for problem in (_delivery_problem(self), *_repair_problems(self), _known_hosts_problem(self))
+            for problem in (
+                _delivery_problem(self),
+                *_repair_problems(self),
+                _wifi_deadline_problem(self),
+                _known_hosts_problem(self),
+            )
             if problem
         ]
         if problems:
@@ -1242,6 +1321,8 @@ def _press_problem(settings: WatchdogSettings, *, slow_s: float) -> list[str]:
 #: What makes the clock repair live, as a refusal names it: the master switch, unless
 #: ``repair.clock.dry_run`` holds it dry.
 _LIVE_CLOCK_REPAIR = "the live clock repair (repair.dry_run and repair.clock.dry_run false)"
+#: What switches Wi-Fi sampling on, as a refusal names it.
+_WIFI_ON = "[watchdog.wifi] enabled"
 
 
 def _one_live_speaker_s(settings: WatchdogSettings) -> float:
@@ -1511,15 +1592,41 @@ def repair_warnings(settings: WatchdogSettings) -> tuple[str, ...]:
     )
 
 
+def _wifi_deadline_problem(settings: WatchdogSettings) -> str:
+    # A stop of serve waits for the probes already running, at most one speaker's worst case.
+    # serve's stop latency, which sizes the unit's TimeoutStopSec (serve_stop_sizing), is never
+    # below the pass deadline (application/serve.py stop_latency_s adds the waves, the delivery
+    # and the lock waits to it), so that wait fits inside it only while the worst case does not
+    # exceed the deadline. Nothing waits while sampling is off.
+    wifi, deadline = settings.wifi, settings.intervals.pass_deadline_s
+    if not wifi.enabled or wifi.probe_s <= deadline:
+        return ""
+    return (
+        f"{_WIFI_ON} needs wifi.tcp_timeout_s ({wifi.tcp_timeout_s:g}) plus wifi.ssh_timeout_s "
+        f"({wifi.ssh_timeout_s}) at most intervals.pass_deadline_s ({deadline}): a stop of serve waits for the "
+        "probes already running, inside the stop timeout sized from the pass deadline"
+    )
+
+
 def _known_hosts_problem(settings: WatchdogSettings) -> str:
-    # The live clock repair keeps the speakers' host keys beside the state file and hands ssh
-    # that path, so a state directory ssh would read as another path is refused while it is live.
-    if not settings.repair.sets_clocks:
+    # The live clock repair and the Wi-Fi sampler keep the speakers' host keys beside the state
+    # file and hand ssh that path, so a state directory ssh would read as another path is refused
+    # while either runs ssh.
+    users = [
+        said
+        for said, on in (
+            (f"{_LIVE_CLOCK_REPAIR} sets clocks over ssh", settings.repair.sets_clocks),
+            (f"Wi-Fi sampling ({_WIFI_ON}) logs in to the speakers over ssh", settings.wifi.enabled),
+        )
+        if on
+    ]
+    if not users:
         return ""
     problem = known_hosts_problem(state_file(settings.state).parent)
     if not problem:
         return ""
-    return f"{_LIVE_CLOCK_REPAIR} sets clocks over ssh, and state.directory cannot hold its known_hosts: {problem}"
+    whose = "its" if len(users) == 1 else "their"
+    return f"{' and '.join(users)}, and state.directory cannot hold {whose} known_hosts: {problem}"
 
 
 def _room_for(settings: WatchdogSettings, deadline: int) -> str:
diff --git a/src/soundtouch_watchdog/application/self_check.py b/src/soundtouch_watchdog/application/self_check.py
index db56eaf..c0a9aba 100644
--- a/src/soundtouch_watchdog/application/self_check.py
+++ b/src/soundtouch_watchdog/application/self_check.py
@@ -23,9 +23,10 @@ see whether the watchdog is alive. So it judges the user it runs as, and changes
   removed, and the state file is opened for writing and closed untouched. A state file this user
   may not write is no problem: a save replaces it through the directory. A probe file that could
   not be removed is a problem naming it.
-* While the clock repair is live (``serve`` then sets reset clocks over ssh), whether this user
-  finds its ssh program (:class:`~.ports.Which`); otherwise ssh is not looked for, as ``serve``
-  never runs it then.
+* While the clock repair is live (``serve`` then sets reset clocks over ssh) or Wi-Fi sampling is
+  on (``serve`` then logs in to the Wi-Fi speakers over ssh), whether this user finds the ssh
+  program and the ``ssh-keygen`` that goes with it (:class:`~.ports.Which`), naming what needs
+  them; otherwise neither is looked for, as ``serve`` never runs them then.
 * What the state says: the last completed pass and its age against the site interval, a failing
   streak and whether it was reported, a corrupt notice no message carried yet, the alert keys that
   are alerting, the notifiers that keep failing, and the account repair: whether it is latched off
@@ -89,6 +90,8 @@ __all__ = [
     "SelfCheckReport",
     "SelfCheckVerdict",
     "ShortPresence",
+    "SshNeed",
+    "SshUse",
     "StateAccess",
     "StateSummary",
     "run_self_check",
@@ -134,10 +137,56 @@ class ProblemKind(StrEnum):
     NOTIFIER_FAILING = "notifier-failing"
     #: Every message is switched off for every configured notifier: serve would send nothing.
     SENDS_NOTHING = "sends-nothing"
-    #: The clock repair is live, but this user finds no program by its ssh's name.
+    #: The clock repair is live or Wi-Fi sampling is on, but this user finds no program by the ssh's name.
     SSH_MISSING = "ssh-missing"
 
 
+class SshNeed(StrEnum):
+    """What in ``serve`` runs ssh, as a problem names it."""
+
+    CLOCK_REPAIR = "the clock repair"
+    WIFI_SAMPLING = "Wi-Fi sampling"
+
+    @property
+    def state(self) -> str:
+        """The state that makes it run ssh: what the ``ssh-missing`` problem names first.
+
+        Examples:
+            >>> SshNeed.CLOCK_REPAIR.state, SshNeed.WIFI_SAMPLING.state
+            ('the clock repair is live', 'Wi-Fi sampling is on')
+        """
+        return f"{self.value} is live" if self is SshNeed.CLOCK_REPAIR else f"{self.value} is on"
+
+    @property
+    def loss(self) -> str:
+        """What ``serve`` cannot do without ssh.
+
+        Examples:
+            >>> SshNeed.WIFI_SAMPLING.loss
+            "sample the speakers' Wi-Fi"
+        """
+        return "set a reset clock" if self is SshNeed.CLOCK_REPAIR else "sample the speakers' Wi-Fi"
+
+
+@dataclass(frozen=True, slots=True, kw_only=True)
+class SshUse:
+    """The ssh program ``serve`` runs, and what runs it.
+
+    Attributes:
+        binary: The ssh program as configured: a name looked up on ``PATH``, or an absolute path.
+        needed_by: What runs it, in a fixed order (the clock repair first); never empty, since
+            nothing running ssh is no use at all (``None`` in :class:`SelfCheckConfig`).
+        keygen: The ``ssh-keygen`` the speaker shell asks whether a speaker is in ``known_hosts``
+            (the one beside ``binary`` when that is a path). Named by whoever builds this from the
+            settings, as that rule lives in the speaker shell's adapter, which this layer cannot
+            import.
+    """
+
+    binary: str
+    needed_by: tuple[SshNeed, ...]
+    keygen: str
+
+
 class SelfCheckVerdict(StrEnum):
     """The most severe thing found: the command's exit code follows it."""
 
@@ -201,8 +250,8 @@ class SelfCheckConfig:
             (:attr:`~.routing.MessageRouting.sends_nothing`).
         sends_nothing_message: What to say then; names the configuration's own keys, so the
             configuration's side supplies it.
-        clock_ssh: The ssh program the clock repair runs while it is live, as configured; ``None``
-            while it is not, when ``serve`` builds no clock setter and runs no ssh.
+        ssh: The ssh program ``serve`` runs and what runs it, while the clock repair is live or
+            Wi-Fi sampling is on; ``None`` while neither, when ``serve`` runs no ssh.
         repair_modes: Each kind repair acts on, with its effective mode; empty while repair is off.
         account_ending_chars: How many last characters of an account id the report shows.
         latch_words: What the site latch stops, as the configured kinds name it.
@@ -219,7 +268,7 @@ class SelfCheckConfig:
     no_notifier: str
     sends_nothing: bool
     sends_nothing_message: str
-    clock_ssh: str | None = None
+    ssh: SshUse | None = None
     repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
     account_ending_chars: int = ACCOUNT_ENDING_CHARS
     latch_words: LatchWords
@@ -355,20 +404,20 @@ class SelfCheckReport:
 def run_self_check(
     store: StateStore, *, probe: ProbeStateAccess, which: Which, config: SelfCheckConfig, now: int
 ) -> SelfCheckReport:
-    """Check the notifiers, the clock repair's ssh and the state as this user meets them; see the module.
+    """Check the notifiers, the ssh ``serve`` runs and the state as this user meets them; see the module.
 
     Args:
         store: The state store; one that may not create the state file.
         probe: Proves whether this user may write the state.
-        which: Finds a program as this user's ``PATH`` does; asked only while the clock repair is live.
-        config: The notifiers, the heartbeat, the site interval and the clock repair's ssh.
+        which: Finds a program as this user's ``PATH`` does; asked only while something runs ssh.
+        config: The notifiers, the heartbeat, the site interval and the ssh ``serve`` runs.
         now: Epoch seconds of the check, the last pass's age is measured from.
 
     Returns:
         What was found, every problem listed.
     """
     report = SelfCheckReport(state_path=store.path, checked_at=now, config=config)
-    found = (*_configuration_problems(config), *_ssh_problems(config.clock_ssh, which=which))
+    found = (*_configuration_problems(config), *_ssh_problems(config.ssh, which=which))
     try:
         checked = _checked_state(store, probe=probe, config=config, now=now)
     except _REFUSALS as exc:
@@ -385,15 +434,29 @@ def _configuration_problems(config: SelfCheckConfig) -> tuple[Problem, ...]:
     return ()
 
 
-def _ssh_problems(clock_ssh: str | None, *, which: Which) -> tuple[Problem, ...]:
-    """The clock repair is live and this user finds no program by its ssh's name."""
-    if clock_ssh is None or which(clock_ssh) is not None:
+def _ssh_problems(ssh: SshUse | None, *, which: Which) -> tuple[Problem, ...]:
+    """Something in ``serve`` runs ssh and this user finds no ssh, or no ssh-keygen; the message names what."""
+    if ssh is None:
         return ()
-    message = (
-        f"the clock repair is live, but this user finds no ssh program {clock_ssh!r}: serve cannot set a "
-        "reset clock (install an ssh client, or name the one to run in [watchdog.ssh] binary)"
-    )
-    return (Problem(ProblemKind.SSH_MISSING, message),)
+    states = " and ".join(need.state for need in ssh.needed_by)
+    if which(ssh.binary) is None:
+        losses = " or ".join(need.loss for need in ssh.needed_by)
+        message = (
+            f"{states}, but this user finds no ssh program {ssh.binary!r}: serve cannot {losses} "
+            "(install an ssh client, or name the one to run in [watchdog.ssh] binary)"
+        )
+        return (Problem(ProblemKind.SSH_MISSING, message),)
+    if which(ssh.keygen) is None:
+        # serve still runs, so the message says what it costs: the shell cannot tell a speaker it
+        # knows, and the first-contact lock then serialises every call.
+        message = (
+            f"{states}, but this user finds no ssh-keygen program {ssh.keygen!r}, the one that goes with ssh "
+            f"{ssh.binary!r}: without it every ssh call is a first contact and runs alone under the "
+            "process-wide lock, so serve reaches the speakers one at a time (install the ssh-keygen of "
+            "that ssh client)"
+        )
+        return (Problem(ProblemKind.SSH_MISSING, message),)
+    return ()
 
 
 def state_refusal(store: StateStore) -> Problem | None:
```

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

````diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index f23ca3d..fc7c4d4 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -40,6 +40,23 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   registry clean. Roll back once the registry reads clean again and the recovery of any such
   alert went out more than `cooldown_s` ago.
 
+### Added
+- **`[watchdog.wifi]`**, shipped in `68-watchdog-reachability.toml` and off by default
+  (`enabled = false`): the settings of the Wi-Fi sampler, `exclude`, `sample_interval_s`,
+  `tcp_timeout_s`, `ssh_timeout_s`, `max_parallel` and `retention_days`. They are checked whether
+  or not sampling is on, and refused (exit 78): a `sample_interval_s` that does not divide 3600;
+  `tcp_timeout_s` plus `ssh_timeout_s` not shorter than `sample_interval_s`; while sampling is on,
+  that sum above `[watchdog.intervals] pass_deadline_s`; and an `exclude` entry that is blank or
+  holds a control character, named by its position.
+- While sampling is on, `self-check` looks up the ssh program as it does while the clock repair is
+  live, and its `ssh-missing` problem names what needs ssh: the clock repair, Wi-Fi sampling, or
+  both. Its JSON is unchanged. A state directory ssh would misread is refused while sampling is
+  on too, naming the sampler.
+- While the clock repair is live or sampling is on, `self-check` also looks up the `ssh-keygen`
+  that goes with the ssh program (beside `[watchdog.ssh] binary` when that is a path); an ssh found
+  without it is an `ssh-missing` problem naming `ssh-keygen`, as without it every ssh call is a
+  first contact and runs alone.
+
 ### Changed
 - A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
   watchdog asks `ssh-keygen -F` (the one beside `[watchdog.ssh] binary` when that is a path)
diff --git a/CONFIG.md b/CONFIG.md
index 5853c71..e102799 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -559,7 +559,7 @@ The `defaultconfig.toml` and files in `defaultconfig.d/` (bundled with the packa
 | `65-watchdog-notifiers.toml`       | `[watchdog.ntfy]`, `[watchdog.heartbeat]`                                                                                          |
 | `66-watchdog-repair.toml`          | `[watchdog.repair]`, `[watchdog.repair.clock]`, `[watchdog.repair.account]`, `[watchdog.repair.short]`, `[watchdog.repair.wedged]` |
 | `67-watchdog-service-manager.toml` | `[watchdog.service_manager]`                                                                                                       |
-| `68-watchdog-reachability.toml`    | `[watchdog.ssh]`                                                                                                                   |
+| `68-watchdog-reachability.toml`    | `[watchdog.ssh]`, `[watchdog.wifi]`                                                                                                |
 
 The file names group the settings; the table names are what a configuration, an environment
 variable or `--set` addresses, so a value set in `config.toml` works whichever file ships it.
@@ -1143,8 +1143,9 @@ Switching it on, step by step:
 3. Watch the dry-run reports for a week, then set `dry_run = false`. The dry-run week shows
    which clocks the watchdog would set, and nothing about ssh: a dry run never runs it.
 4. Run `self-check` as the user `serve` runs as: while the clock repair is live it reports an
-   `ssh-missing` problem (exit 1) when that user finds no program by the `[watchdog.ssh] binary` name. It
-   only looks the program up; it does not log in to a speaker.
+   `ssh-missing` problem (exit 1) when that user finds no program by the `[watchdog.ssh] binary` name,
+   or finds it but not the `ssh-keygen` that goes with it (beside `binary` when that is a path). It
+   only looks the programs up; it does not log in to a speaker.
 5. Only a live report from `serve` itself shows that ssh works where `serve` runs (its user, its
    `PATH`, its service sandbox). Before relying on the repair, for example before retiring a
    clock keeper (INSTALL.md), get one: power-cycle one speaker and read the report of the next
@@ -1184,7 +1185,7 @@ ntp_servers = ["192.0.2.123"]
 ## Logging in to a speaker over ssh
 
 `[watchdog.ssh]` (shipped in `68-watchdog-reachability.toml`) says how every ssh the watchdog runs
-logs in to a speaker; today that is the clock repair's.
+logs in to a speaker: the clock repair's and the Wi-Fi sampler's (see "Wi-Fi sampling" below).
 
 | Key      | Type   | Default  | What it sets                                                                                                                                    |
 |----------|--------|----------|-------------------------------------------------------------------------------------------------------------------------------------------------|
@@ -1213,6 +1214,56 @@ binary = "/usr/bin/ssh"
 
 ---
 
+## Wi-Fi sampling
+
+`[watchdog.wifi]` (shipped in `68-watchdog-reachability.toml`) switches on and tunes the Wi-Fi
+sampler: while `enabled` is true, `serve` probes every Wi-Fi speaker once per sample interval, a
+TCP connect to its port 8090 and then one ssh call (logged in as `[watchdog.ssh]` says) reading its
+link. Nothing is sampled while `enabled` is false, which is the default. Turn it on per site, in
+that site's host configuration (`hosts/<hostname>.toml`, see "Configuration Layers"), not in a file
+every site shares.
+
+| Key                 | Type            | Default | What it sets                                                               |
+|---------------------|-----------------|---------|----------------------------------------------------------------------------|
+| `enabled`           | boolean         | `false` | Sample the Wi-Fi speakers                                                  |
+| `exclude`           | list of strings | `[]`    | Speakers never sampled, each by its name or its device id                  |
+| `sample_interval_s` | integer         | `60`    | Seconds between two samples of a speaker, on the wall-clock grid: 30..3600 |
+| `tcp_timeout_s`     | number          | `3.0`   | Seconds port 8090 has to accept the connect: above 0, at most 30           |
+| `ssh_timeout_s`     | integer         | `30`    | Seconds one ssh call to the speaker may take, whole: 5..120                |
+| `max_parallel`      | integer         | `8`     | Speakers probed at once, 1..64; more are probed in waves                   |
+| `retention_days`    | integer         | `14`    | Days of samples kept: 1..365                                               |
+
+Every value is checked whether or not sampling is on, so switching it on never meets a refusal the
+shipped file hid. Besides each key's range, these are refused (exit 78):
+
+- `sample_interval_s` that does not divide 3600: the sampling grid and the hourly cells must line
+  up, so 30, 45, 60 or 120 load and 70 does not.
+- `tcp_timeout_s` plus `ssh_timeout_s` not shorter than `sample_interval_s`, whether or not sampling
+  is on: their sum is one speaker's worst case, which must fit in one interval. The refusal names
+  the three values.
+- While `enabled` is true, `tcp_timeout_s` plus `ssh_timeout_s` above
+  `[watchdog.intervals] pass_deadline_s`: a stop of `serve` waits for the probes already running,
+  and the stop timeout `install-service` gives the unit is never shorter than the pass deadline.
+- An `exclude` entry that is blank, or that holds a control character or an invisible formatting
+  character; the refusal names the entry's position, not its text.
+
+While sampling is on, as while the clock repair is live, the speakers' host keys are kept in
+`known_hosts` in the state directory, so a state directory ssh would read as another path is refused
+(see "Repair: the speaker clock"), and `self-check` reports an `ssh-missing` problem (exit 1) when
+the user it runs as finds no program by the `[watchdog.ssh] binary` name, or finds it but not the
+`ssh-keygen` that goes with it: without that `ssh-keygen` every ssh call is a first contact and runs
+alone, so the speakers are sampled one at a time. Both messages name what needs ssh: the clock
+repair, Wi-Fi sampling, or both.
+
+```toml
+# In the site's hosts/<hostname>.toml: sample every Wi-Fi speaker but one
+[watchdog.wifi]
+enabled = true
+exclude = ["Speaker 2"]
+```
+
+---
+
 ## Customization Best Practices
 
 **Do NOT modify deployed configuration files directly.** `config-deploy --force` replaces them
````

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_cli_self_check.py tests/test_watchdog_settings.py tests/test_wifi_settings.py -q -p no:cacheprovider`

Expected: `301 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t6.json`:

```json
{
 "tests": [
  "tests/test_wifi_settings.py",
  "tests/test_cli_self_check.py"
 ],
 "arms": [
  {
   "label": "not-a-divisor",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        if _HOUR_S % value:",
   "new": "        if False:"
  },
  {
   "label": "sum-ge-to-gt",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "self.tcp_timeout_s + self.ssh_timeout_s >= self.sample_interval_s:",
   "new": "self.tcp_timeout_s + self.ssh_timeout_s > self.sample_interval_s:"
  },
  {
   "label": "deadline-check-off",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "    if not wifi.enabled or wifi.probe_s <= deadline:",
   "new": "    if True:"
  },
  {
   "label": "deadline-check-when-disabled-only",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "    if not wifi.enabled or wifi.probe_s <= deadline:",
   "new": "    if wifi.enabled or wifi.probe_s <= deadline:"
  },
  {
   "label": "lookup-ignores-sampling",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/self_check.py",
   "old": "(SshNeed.WIFI_SAMPLING, settings.wifi.enabled),",
   "new": "(SshNeed.WIFI_SAMPLING, False),"
  },
  {
   "label": "known-hosts-ignores-sampling",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "logs in to the speakers over ssh\", settings.wifi.enabled),",
   "new": "logs in to the speakers over ssh\", False),"
  },
  {
   "label": "exclude-control-char",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "            if any(is_control_character(character) for character in entry):",
   "new": "            if False:"
  },
  {
   "label": "keygen-not-looked-up",
   "file": "src/soundtouch_watchdog/application/self_check.py",
   "old": "    if which(ssh.keygen) is None:\n",
   "new": "    if which(ssh.binary) is None:\n"
  },
  {
   "label": "keygen-not-beside",
   "file": "src/soundtouch_watchdog/adapters/cli/commands/self_check.py",
   "old": "keygen=keygen_beside(settings.ssh.binary)",
   "new": "keygen=\"ssh-keygen\""
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t6.json" --timeout 300 --log-dir "$SCR/arms-t6"`

Expected: `baseline: GREEN`, 9 `KILLED` lines (`not-a-divisor`, `sum-ge-to-gt`, `deadline-check-off`, `deadline-check-when-disabled-only`, `lookup-ignores-sampling`, `known-hosts-ignores-sampling`, `exclude-control-char`, `keygen-not-looked-up`, `keygen-not-beside`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t6.txt` holding this message:

```text
feat(wifi): [watchdog.wifi] settings, their load refusals, and the ssh lookup while sampling is on (31 Task 6)

[watchdog.wifi] ships in 68-watchdog-reachability.toml with enabled = false and only the keys
this milestone uses: exclude, sample_interval_s, tcp_timeout_s, ssh_timeout_s, max_parallel,
retention_days. Refused at load whether or not sampling is on: an interval that does not divide
3600, a probe (tcp_timeout_s + ssh_timeout_s) not shorter than the interval, and an exclude entry
that is blank or holds a control character (named by position, never by text). Refused while
sampling is on: a probe longer than intervals.pass_deadline_s, since a stop of serve waits for
the running probes and the stop latency is never below the pass deadline.

The known_hosts state-directory check and self-check's ssh lookup apply while sampling is on as
well as while the clock repair is live; both messages name what needs ssh. SelfCheckConfig's
clock_ssh becomes ssh: SshUse | None (binary plus needed_by, a tuple of SshNeed). The clock-only
ssh-missing text is unchanged, the kind stays ssh-missing, install_verdict is untouched, and the
self-check JSON does not carry the field, so it is unchanged.

self-check also looks up the ssh-keygen the speaker shell runs (keygen_beside of
[watchdog.ssh] binary), carried in SshUse.keygen, which the CLI side fills since the
application layer cannot import the adapter. An ssh found without that ssh-keygen is an
ssh-missing problem naming ssh-keygen: without it every ssh call is a first contact and
runs alone under the process-wide lock.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t6.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 7: M2 the pure Wi-Fi rules: probe outcome, interface name, iw parsers, sample and set types

**Files:**
- Create: `src/soundtouch_watchdog/domain/wifi.py`
- Test: `tests/fixtures/README.md`
- Test (new): `tests/fixtures/wifi/iw_link_connected.txt`
- Test (new): `tests/fixtures/wifi/iw_link_not_connected.txt`
- Test (new): `tests/fixtures/wifi/iw_station_dump.txt`
- Test (new): `tests/test_domain_wifi.py`
- Test: `tests/test_fixtures_redacted.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 4's `RunEnd` (with Task 5's `NOT_STARTED`) and `SpeakerAddress` (`domain/shell.py`).
- Produces (read off the built commit):
  - `domain/wifi.py`: `STATION_MARKER = '===STATION==='`; `SshOutcome (OK, LOST, HOSTKEY, UNUSABLE)`; `got_in(stdout: str) -> bool`; `classify(end: RunEnd, returncode: int, *, host_key_changed: bool, got_in: bool, waited_for_first_contact: bool=False) -> SshOutcome`; `Interface(name: str)`; `probe_command(interface: Interface) -> str`; `IwLink(connected: bool, bssid: str | None = ..., ssid: str | None = ..., freq_mhz: int | None = ..., signal_dbm: int | None = ..., tx_bitrate_mbit: float | None = ...)`; `StationDump(signal_dbm: int | None = ..., signal_avg_dbm: int | None = ..., tx_bitrate_mbit: float | None = ..., rx_bitrate_mbit: float | None = ..., tx_retries: int | None = ..., tx_failed: int | None = ..., tx_packets: int | None = ..., rx_packets: int | None = ..., inactive_ms: int | None = ...)`; `parse_iw_link(text: str) -> IwLink`; `parse_station_dump(text: str) -> StationDump`; `split_probe_output(stdout: str) -> tuple[str, str]`; `link_key(bssid: str | None, freq_mhz: int | None) -> str | None`; `WifiSpeaker(device_id: str, name: str, address: SpeakerAddress, interface: Interface)`; `ProbeResult(reachable: bool, outcome: SshOutcome, stdout: str, stderr_tail: str, took_ms: int)`; `Sample(device_id: str, ts: int, name: str, ip: str, reachable: bool, ssh_outcome: SshOutcome, connected: bool | None, bssid: str | None, ssid: str | None, freq_mhz: int | None, signal_dbm: int | None, signal_avg_dbm: int | None, tx_bitrate_mbit: float | None, rx_bitrate_mbit: float | None, tx_retries: int | None, tx_failed: int | None, tx_packets: int | None, rx_packets: int | None, inactive_ms: int | None, error: str | None, took_ms: int)`; `build_sample(speaker: WifiSpeaker, *, ts: int, probe: ProbeResult) -> Sample`; `NetworkState (WIFI, WIRED, UNANSWERED, UNCLEAR)`; `NetworkInterface(kind: str, name: str, state: str, ip: str)`; `NetworkInfo(interfaces: tuple[NetworkInterface, ...])`; `NetworkJudgement(state: NetworkState, interface: Interface | None = ..., refused_name_length: int | None = ...)`; `judge_network(info: NetworkInfo | None) -> NetworkJudgement`; `WifiSetEntry(device_id: str, name: str, ip: str, state: NetworkState, interface: Interface | None)`

**Out of scope** - do NOT touch, though they look related:
- Any I/O: the module is pure and imports no adapter (import-linter's domain contract).
- The table layout: Task 8 stores what `Sample` holds.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- a parser needs anything beyond the standard library.

- [ ] **Step 1: Write the failing tests**

Pure functions over text: the `iw` fixtures are real captures with the private values replaced (`tests/fixtures/wifi/`), and the redaction gate learns the `ssid` attribute before they land.

Create `tests/test_domain_wifi.py`:

```python
"""The pure Wi-Fi rules: how a probe ended, the interface name, the ``iw`` parsers and the sample.

The ``iw`` fixtures under ``tests/fixtures/wifi/`` are re-typed in the exact format of a capture of
``iw dev wlan0 link`` and ``iw dev wlan0 station dump`` taken on a SoundTouch speaker (tabs kept,
including the station dump's ``signal:`` key, which carries two spaces and a tab where every other key
has one tab), with the BSSID moved into the ``f0:f0`` namespace and the SSID replaced by the
placeholder. Two numbers differ from the capture on purpose: the station dump's ``signal`` and ``tx
bitrate`` are not the link view's, so a test can tell which source a sample's value came from.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from soundtouch_watchdog.domain.shell import RunEnd, SpeakerAddress
from soundtouch_watchdog.domain.wifi import (
    STATION_MARKER,
    Interface,
    IwLink,
    NetworkInfo,
    NetworkInterface,
    NetworkState,
    ProbeResult,
    SshOutcome,
    StationDump,
    WifiSpeaker,
    build_sample,
    classify,
    got_in,
    judge_network,
    link_key,
    parse_iw_link,
    parse_station_dump,
    probe_command,
    split_probe_output,
)

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8")
NOT_CONNECTED = (FIXTURES / "iw_link_not_connected.txt").read_text(encoding="utf-8")
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
PROBE_STDOUT = f"{LINK}{STATION_MARKER}\n{STATION}"

SPEAKER = WifiSpeaker(
    device_id="F0F000000001", name="Speaker 1", address=SpeakerAddress("192.0.2.5"), interface=Interface("wlan0")
)

# ---------------------------------------------------------------------------------------------- classify

#: The local ends other than a timeout, each with the code reported beside it.
_OTHER_LOCAL_ENDS = [
    (RunEnd.OVER_CAP, 125),
    (RunEnd.NOT_STARTABLE, 126),
    (RunEnd.NOT_FOUND, 127),
    (RunEnd.NOT_STARTED, 124),
]


@pytest.mark.parametrize(
    ("end", "returncode", "expected"),
    [
        (RunEnd.EXITED, 0, SshOutcome.OK),
        (RunEnd.EXITED, 1, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 124, SshOutcome.UNUSABLE),
        # ssh passes the remote command's status through: a remote 255 is not ssh's own 255.
        (RunEnd.EXITED, 255, SshOutcome.UNUSABLE),
        (RunEnd.TIMED_OUT, 124, SshOutcome.UNUSABLE),
        *[(end, code, SshOutcome.UNUSABLE) for end, code in _OTHER_LOCAL_ENDS],
    ],
)
def test_classify_after_getting_in(end: RunEnd, returncode: int, expected: SshOutcome) -> None:
    assert classify(end, returncode, host_key_changed=False, got_in=True) is expected


@pytest.mark.parametrize(
    ("end", "returncode", "expected"),
    [
        (RunEnd.TIMED_OUT, 124, SshOutcome.LOST),
        (RunEnd.EXITED, 255, SshOutcome.LOST),
        (RunEnd.EXITED, 0, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 1, SshOutcome.UNUSABLE),
        (RunEnd.EXITED, 124, SshOutcome.UNUSABLE),
        *[(end, code, SshOutcome.UNUSABLE) for end, code in _OTHER_LOCAL_ENDS],
        (RunEnd.NOT_FOUND, 255, SshOutcome.UNUSABLE),
    ],
)
def test_classify_without_getting_in(end: RunEnd, returncode: int, expected: SshOutcome) -> None:
    assert classify(end, returncode, host_key_changed=False, got_in=False) is expected


@pytest.mark.parametrize("returncode", [0, 124, 255])
def test_a_call_whose_ssh_never_started_is_unusable_never_lost(returncode: int) -> None:
    # Its time went waiting for another speaker's first contact: nothing reached this speaker, so
    # nothing is known about its link (lost must mean the link).
    assert classify(RunEnd.NOT_STARTED, returncode, host_key_changed=False, got_in=False) is SshOutcome.UNUSABLE


@pytest.mark.parametrize(
    ("end", "returncode", "was_in", "waited", "expected"),
    [
        # This host cut the call's time short: a timeout after the wait says nothing about the link.
        (RunEnd.TIMED_OUT, 124, False, True, SshOutcome.UNUSABLE),
        # A quick answer after the wait came from the speaker: it keeps its reading.
        (RunEnd.EXITED, 255, False, True, SshOutcome.LOST),
        (RunEnd.EXITED, 0, True, True, SshOutcome.OK),
        (RunEnd.NOT_STARTED, 124, False, True, SshOutcome.UNUSABLE),
        # No wait: a timeout is the link's.
        (RunEnd.TIMED_OUT, 124, False, False, SshOutcome.LOST),
    ],
)
def test_a_call_that_waited_for_another_speaker_s_first_contact(
    end: RunEnd, returncode: int, was_in: bool, waited: bool, expected: SshOutcome
) -> None:
    outcome = classify(end, returncode, host_key_changed=False, got_in=was_in, waited_for_first_contact=waited)
    assert outcome is expected


@pytest.mark.parametrize("end", list(RunEnd))
@pytest.mark.parametrize("returncode", [0, 255])
@pytest.mark.parametrize("was_in", [True, False])
def test_a_changed_host_key_wins_over_everything(end: RunEnd, returncode: int, was_in: bool) -> None:
    assert classify(end, returncode, host_key_changed=True, got_in=was_in) is SshOutcome.HOSTKEY


def test_a_remote_255_after_the_marker_is_unusable_not_lost() -> None:
    stdout = f"{NOT_CONNECTED}{STATION_MARKER}\n"
    assert classify(RunEnd.EXITED, 255, host_key_changed=False, got_in=got_in(stdout)) is SshOutcome.UNUSABLE


def test_ssh_s_own_255_without_the_marker_is_lost() -> None:
    assert classify(RunEnd.EXITED, 255, host_key_changed=False, got_in=got_in("")) is SshOutcome.LOST


# ------------------------------------------------------------------------------------------------ got_in


@pytest.mark.parametrize(
    "stdout",
    [
        PROBE_STDOUT,
        PROBE_STDOUT.replace("\n", "\r\n"),
        PROBE_STDOUT.replace("\n", "\r"),
        f"{STATION_MARKER}  \t\r\n",
        STATION_MARKER,
    ],
)
def test_got_in_finds_the_marker_line(stdout: str) -> None:
    assert got_in(stdout)


@pytest.mark.parametrize(
    "stdout",
    ["", LINK, f"x{STATION_MARKER}\n", f"{STATION_MARKER} done\n", f"echo {STATION_MARKER}\n", "===STATION==\n"],
)
def test_got_in_refuses_anything_but_the_whole_line(stdout: str) -> None:
    assert not got_in(stdout)


# --------------------------------------------------------------------------------------------- Interface


@pytest.mark.parametrize("name", ["wlan0", "wlan9"])
def test_interface_accepts_wlan_and_one_digit(name: str) -> None:
    assert Interface(name).name == name


_REFUSED_NAMES = ["wlan0;reboot", "wlan0\n", "wlan10", "eth0", "WLAN0", "", "wlan" + chr(0x0662), " wlan0"]


@pytest.mark.parametrize("name", _REFUSED_NAMES, ids=repr)
def test_interface_refuses_anything_else(name: str) -> None:
    with pytest.raises(ValueError, match="Interface") as caught:
        Interface(name)
    # The refusal names the length only: the value would reach a root shell on the speaker.
    assert str(caught.value) == (
        f"Interface refused: not 'wlan' and one digit 0 to 9; the value has {len(name)} characters"
    )


def test_the_probe_command_names_the_interface_and_the_marker() -> None:
    assert probe_command(Interface("wlan1")) == ("iw dev wlan1 link; echo ===STATION===; iw dev wlan1 station dump")


# --------------------------------------------------------------------------------------------- parsers


def test_parse_iw_link_reads_the_association() -> None:
    assert parse_iw_link(LINK) == IwLink(
        connected=True,
        bssid="f0:f0:00:00:00:01",
        ssid="Example-SSID",
        freq_mhz=5520,
        signal_dbm=-19,
        tx_bitrate_mbit=150.0,
    )


@pytest.mark.parametrize("ending", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_parse_iw_link_tolerates_other_line_endings(ending: str) -> None:
    assert parse_iw_link(LINK.replace("\n", ending)) == parse_iw_link(LINK)


@pytest.mark.parametrize("text", [NOT_CONNECTED, NOT_CONNECTED.replace("\n", "\r\n"), ""])
def test_parse_iw_link_not_connected(text: str) -> None:
    assert parse_iw_link(text) == IwLink(connected=False)


def test_parse_iw_link_keeps_absent_fields_none() -> None:
    # An empty SSID line must not swallow the next line as the SSID.
    text = "Connected to f0:f0:00:00:00:02 (on wlan0)\n\tSSID: \n\tfreq: 2437\n"
    assert parse_iw_link(text) == IwLink(connected=True, bssid="f0:f0:00:00:00:02", freq_mhz=2437)


def test_parse_iw_link_ignores_a_malformed_bitrate() -> None:
    text = "Connected to f0:f0:00:00:00:02 (on wlan0)\n\ttx bitrate: . MBit/s\n"
    assert parse_iw_link(text).tx_bitrate_mbit is None


def test_parse_station_dump_reads_the_counters() -> None:
    assert parse_station_dump(STATION) == StationDump(
        signal_dbm=-21,
        signal_avg_dbm=-24,
        tx_bitrate_mbit=135.0,
        rx_bitrate_mbit=65.0,
        tx_retries=3,
        tx_failed=2,
        tx_packets=6507,
        rx_packets=20620,
        inactive_ms=10,
    )


@pytest.mark.parametrize("ending", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_parse_station_dump_tolerates_other_line_endings(ending: str) -> None:
    assert parse_station_dump(STATION.replace("\n", ending)) == parse_station_dump(STATION)


@pytest.mark.parametrize("text", ["", "\n", "\tsignal:  \t-21 dBm\n"])
def test_an_empty_station_dump_reads_nothing(text: str) -> None:
    assert parse_station_dump(text) == StationDump()


def test_split_probe_output_cuts_at_the_marker_line() -> None:
    # The newline that ends the last link line belongs to the marker line, so it is not kept.
    assert split_probe_output(PROBE_STDOUT) == (LINK.removesuffix("\n"), STATION)
    assert split_probe_output(PROBE_STDOUT.replace("\n", "\r\n")) == (LINK.removesuffix("\n"), STATION)


def test_split_probe_output_without_the_marker_keeps_everything_before() -> None:
    assert split_probe_output("Not connected.\r\n") == ("Not connected.\n", "")


@pytest.mark.parametrize(
    ("bssid", "freq_mhz", "expected"),
    [("f0:f0:00:00:00:5f", 5300, "5f@5300"), (None, 5300, None), ("f0:f0:00:00:00:5f", None, None), (None, None, None)],
)
def test_link_key(bssid: str | None, freq_mhz: int | None, expected: str | None) -> None:
    assert link_key(bssid, freq_mhz) == expected


# ---------------------------------------------------------------------------------------------- sample


def _probe(outcome: SshOutcome, stdout: str = PROBE_STDOUT, stderr_tail: str = "") -> ProbeResult:
    return ProbeResult(reachable=True, outcome=outcome, stdout=stdout, stderr_tail=stderr_tail, took_ms=812)


def test_an_ok_sample_takes_station_values_first() -> None:
    sample = build_sample(SPEAKER, ts=1_700_000_040, probe=_probe(SshOutcome.OK))
    assert (sample.device_id, sample.name, sample.ip, sample.ts, sample.took_ms) == (
        "F0F000000001",
        "Speaker 1",
        "192.0.2.5",
        1_700_000_040,
        812,
    )
    assert (sample.reachable, sample.ssh_outcome, sample.connected) == (True, SshOutcome.OK, True)
    assert (sample.bssid, sample.ssid, sample.freq_mhz) == ("f0:f0:00:00:00:01", "Example-SSID", 5520)
    # The station dump carries the averaging window, so its signal and bitrate win over the link view's.
    assert (sample.signal_dbm, sample.tx_bitrate_mbit) == (-21, 135.0)
    assert (sample.signal_avg_dbm, sample.rx_bitrate_mbit, sample.tx_retries, sample.tx_failed) == (-24, 65.0, 3, 2)
    assert (sample.tx_packets, sample.rx_packets, sample.inactive_ms, sample.error) == (6507, 20620, 10, None)


def test_an_ok_sample_falls_back_to_the_link_view() -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.OK, stdout=f"{LINK}{STATION_MARKER}\n"))
    assert (sample.signal_dbm, sample.tx_bitrate_mbit, sample.signal_avg_dbm) == (-19, 150.0, None)


def test_an_ok_sample_of_a_speaker_not_connected() -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.OK, stdout=f"{NOT_CONNECTED}{STATION_MARKER}\n"))
    assert (sample.connected, sample.bssid, sample.signal_dbm) == (False, None, None)


@pytest.mark.parametrize("outcome", [SshOutcome.LOST, SshOutcome.HOSTKEY, SshOutcome.UNUSABLE])
def test_a_sample_that_is_not_ok_reads_no_link(outcome: SshOutcome) -> None:
    sample = build_sample(SPEAKER, ts=60, probe=_probe(outcome, stderr_tail="Connection timed out"))
    assert sample.ssh_outcome is outcome
    assert sample.error == "Connection timed out"
    link_fields = (sample.connected, sample.bssid, sample.ssid, sample.freq_mhz, sample.signal_dbm)
    assert link_fields == (None, None, None, None, None)
    station_fields = (sample.tx_bitrate_mbit, sample.tx_failed, sample.rx_packets, sample.inactive_ms)
    assert station_fields == (None, None, None, None)


def test_the_error_is_never_taken_from_stdout() -> None:
    # stdout holds the SSID and the BSSID; only ssh's stderr may become the stored error.
    sample = build_sample(SPEAKER, ts=60, probe=_probe(SshOutcome.UNUSABLE, stdout=PROBE_STDOUT))
    assert sample.error in {"", None}
    assert "Example-SSID" not in (sample.error or "")
    assert sample.ssid is None


# ----------------------------------------------------------------------------------------- the set


def _iface(name: str, state: str, kind: str = "WIFI_INTERFACE") -> NetworkInterface:
    return NetworkInterface(kind=kind, name=name, state=state, ip="192.0.2.5")


_ETH_DOWN = _iface("eth0", "NETWORK_ETHERNET_DISCONNECTED", "ETHERNET_INTERFACE")
_ETH_UP = _iface("eth0", "NETWORK_ETHERNET_CONNECTED", "ETHERNET_INTERFACE")
_WLAN0_UP = _iface("wlan0", "NETWORK_WIFI_CONNECTED")
_WLAN0_DOWN = _iface("wlan0", "NETWORK_WIFI_DISCONNECTED")
_WLAN1_DOWN = _iface("wlan1", "NETWORK_WIFI_DISCONNECTED")


def test_no_answer_is_unanswered() -> None:
    judgement = judge_network(None)
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (
        NetworkState.UNANSWERED,
        None,
        None,
    )


def test_a_connected_wifi_interface_is_wifi() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_ETH_DOWN, _WLAN0_UP, _WLAN1_DOWN)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (
        NetworkState.WIFI,
        Interface("wlan0"),
        None,
    )


def test_a_connected_wifi_interface_with_a_refused_name_is_unclear() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_iface("wlan0;reboot", "NETWORK_WIFI_CONNECTED"),)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.UNCLEAR, None, 12)


def test_a_connected_ethernet_interface_is_wired() -> None:
    judgement = judge_network(NetworkInfo(interfaces=(_ETH_UP, _WLAN0_DOWN)))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.WIRED, None, None)


@pytest.mark.parametrize("interfaces", [(), (_ETH_DOWN, _WLAN0_DOWN, _WLAN1_DOWN)], ids=["none", "all-down"])
def test_an_answer_with_nothing_connected_is_unclear(interfaces: tuple[NetworkInterface, ...]) -> None:
    judgement = judge_network(NetworkInfo(interfaces=interfaces))
    assert (judgement.state, judgement.interface, judgement.refused_name_length) == (NetworkState.UNCLEAR, None, None)
```

Patch `tests/fixtures/README.md`, `tests/fixtures/wifi/iw_link_connected.txt`, `tests/fixtures/wifi/iw_link_not_connected.txt`, `tests/fixtures/wifi/iw_station_dump.txt`, `tests/test_fixtures_redacted.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/fixtures/README.md b/tests/fixtures/README.md
index abbfa25..4adf90e 100644
--- a/tests/fixtures/README.md
+++ b/tests/fixtures/README.md
@@ -51,6 +51,19 @@ provenance, not a substitute for that check.
 | `clock_time_2015.xml`           | derived from `clock_time_ok.xml`: `utcTime="1436214410"`                                                                                                                                                                                  | the 2015-07-06 reset a power cut produces                                                 |
 | `clock_time_fw20.xml`           | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/clockTime` body                                               |
 
+## wifi/
+
+Re-typed, not run through `redact_captures.py`: the format (line by line, tabs kept, including the
+station dump's `signal:` key with two spaces and a tab) is that of `iw` output captured on a
+SoundTouch speaker; the BSSID is in the `f0:f0` namespace and the SSID is the placeholder
+`Example-SSID`.
+
+| File                        | Provenance                                                                                                               | Stands for                                                    |
+|-----------------------------|--------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------|
+| `iw_link_connected.txt`     | re-typed in the captured format                                                                                          | `iw dev wlan0 link` of an associated speaker                  |
+| `iw_link_not_connected.txt` | re-typed in the captured format                                                                                          | `iw dev wlan0 link` of a speaker with no association          |
+| `iw_station_dump.txt`       | re-typed in the captured format; `signal` and `tx bitrate` differ from the link view's, so a test can tell the two apart | `iw dev wlan0 station dump` of the same speaker's one station |
+
 ## former_companions/
 
 `60-watchdog-0.1.0.toml` and `60-watchdog-0.1.1.toml` are the bytes `config-deploy` of those releases
@@ -64,6 +77,7 @@ commit. They hold only the package's own defaults and examples, nothing captured
 * 12-hex device ids and MAC addresses become `F0F0` followed by a counter.
 * Serial numbers become `SERIAL-<n>`; account ids become `1000001`, `1000002`, ...
 * Speaker (room) names become `Speaker 1`, `Speaker 2`, ... everywhere they occur.
+* Wi-Fi network names (SSIDs) become `Example-SSID` (or `Example-SSID-<n>`).
 * A preset location's `data=` blob is never touched: its base64-encoded JSON holds only a
   public internet radio station name and stream URL (for example `Superfly FM`,
   `TechnikumCity`, `OE3 direct`, `88.6 direct`, `FFH Schlagerkult Direct`, `Monte Carlo 102.1`),
diff --git a/tests/fixtures/wifi/iw_link_connected.txt b/tests/fixtures/wifi/iw_link_connected.txt
new file mode 100644
index 0000000..9c36ad4
--- /dev/null
+++ b/tests/fixtures/wifi/iw_link_connected.txt
@@ -0,0 +1,11 @@
+Connected to f0:f0:00:00:00:01 (on wlan0)
+	SSID: Example-SSID
+	freq: 5520
+	RX: 4886202 bytes (20618 packets)
+	TX: 2305505 bytes (6504 packets)
+	signal: -19 dBm
+	tx bitrate: 150.0 MBit/s MCS 7 40MHz short GI
+
+	bss flags:	short-slot-time
+	dtim period:	1
+	beacon int:	100
diff --git a/tests/fixtures/wifi/iw_link_not_connected.txt b/tests/fixtures/wifi/iw_link_not_connected.txt
new file mode 100644
index 0000000..f7551cd
--- /dev/null
+++ b/tests/fixtures/wifi/iw_link_not_connected.txt
@@ -0,0 +1 @@
+Not connected.
diff --git a/tests/fixtures/wifi/iw_station_dump.txt b/tests/fixtures/wifi/iw_station_dump.txt
new file mode 100644
index 0000000..80bda22
--- /dev/null
+++ b/tests/fixtures/wifi/iw_station_dump.txt
@@ -0,0 +1,18 @@
+Station f0:f0:00:00:00:01 (on wlan0)
+	inactive time:	10 ms
+	rx bytes:	4886650
+	rx packets:	20620
+	tx bytes:	2306427
+	tx packets:	6507
+	tx retries:	3
+	tx failed:	2
+	signal:  	-21 dBm
+	signal avg:	-24 dBm
+	tx bitrate:	135.0 MBit/s MCS 6 40MHz short GI
+	rx bitrate:	65.0 MBit/s MCS 7
+	authorized:	yes
+	authenticated:	yes
+	preamble:	long
+	WMM/WME:	yes
+	MFP:		no
+	TDLS peer:	no
diff --git a/tests/test_fixtures_redacted.py b/tests/test_fixtures_redacted.py
index cd03660..bb6556b 100644
--- a/tests/test_fixtures_redacted.py
+++ b/tests/test_fixtures_redacted.py
@@ -4,8 +4,10 @@ The fixtures are redacted copies of real speaker and service bodies. This test i
 keeps a future capture from being committed unredacted: it fails on any RFC 1918 address, any
 device id, MAC or serial that is not in the redacted namespace the tool writes, any account id or
 speaker (room) name that is not a placeholder, any linked-streaming-account name in a
-``sourceAccount`` XML attribute or ``SourceAccount``/``sourceAccount`` JSON key, and any separated
-MAC address outside the redacted namespace.
+``sourceAccount`` XML attribute or ``SourceAccount``/``sourceAccount`` JSON key, any separated
+MAC address outside the redacted namespace, and any Wi-Fi network name (an XML ``ssid`` attribute or
+an ``iw`` ``SSID:`` line) that is not the placeholder. Text captures (``.txt``) are checked as well as
+JSON and XML.
 """
 
 from __future__ import annotations
@@ -47,9 +49,16 @@ _SOURCE_ACCOUNT_ALLOWED = re.compile(r"^$|^AUX$|^[A-Za-z0-9]*UserName$")
 # namespace; the backreference on the separator keeps a match from mixing colons and hyphens.
 _SEPARATED_MAC = re.compile(r"[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}")
 
+# A Wi-Fi network name sits in a /networkInfo XML ``ssid`` attribute (the lookbehind keeps a
+# ``bssid`` attribute out) or on an ``iw dev <if> link`` ``SSID:`` line. Only the placeholder or an
+# empty value may be committed; fullmatch, so a trailing newline inside a value is not waved through.
+_SSID_XML = re.compile(r'(?<![A-Za-z])ssid="([^"]*)"')
+_SSID_IW = re.compile(r"^[ \t]*SSID:[ \t]*(.*?)[ \t\r]*$", re.MULTILINE)
+_SSID_ALLOWED = re.compile(r"(?:Example-SSID(?:-[0-9]+)?)?")
+
 
 def _fixture_files() -> list[Path]:
-    return sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix in {".json", ".xml"})
+    return sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix in {".json", ".xml", ".txt"})
 
 
 def _extract_account_ids(text: str) -> list[str]:
@@ -84,6 +93,14 @@ def _invalid_macs(text: str) -> list[str]:
     return [mac for mac in _extract_separated_macs(text) if not mac.upper().startswith(("F0:F0", "F0-F0"))]
 
 
+def _extract_ssids(text: str) -> list[str]:
+    return _SSID_XML.findall(text) + _SSID_IW.findall(text)
+
+
+def _invalid_ssids(text: str) -> list[str]:
+    return [value for value in _extract_ssids(text) if not _SSID_ALLOWED.fullmatch(value)]
+
+
 def test_there_are_fixtures_to_check() -> None:
     assert len(_fixture_files()) >= 10
 
@@ -129,6 +146,12 @@ def test_no_leaked_separated_macs(path: Path) -> None:
     assert _invalid_macs(text) == []
 
 
+@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
+def test_ssids_are_placeholders(path: Path) -> None:
+    text = path.read_text(encoding="utf-8")
+    assert _invalid_ssids(text) == []
+
+
 # Negative controls: each helper must fail closed on a planted leak. These are unit tests on
 # crafted strings, not fixture files, so the RED they prove is permanent and needs no file
 # mutation to demonstrate.
@@ -195,3 +218,21 @@ def test_separated_mac_helper_rejects_leak() -> None:
 def test_separated_mac_helper_accepts_redacted_namespace() -> None:
     assert _invalid_macs("F0:F0:00:00:00:01") == []
     assert _invalid_macs("F0-F0-00-00-00-01") == []
+
+
+def test_ssid_helper_rejects_leak() -> None:
+    assert _invalid_ssids('<interface type="WIFI_INTERFACE" ssid="HomeNet-5G" />') == ["HomeNet-5G"]
+    assert _invalid_ssids("Connected to f0:f0:00:00:00:01 (on wlan0)\n\tSSID: HomeNet-5G\n") == ["HomeNet-5G"]
+    assert _invalid_ssids("\tSSID: Example-SSID-guest\r\n") == ["Example-SSID-guest"]
+    assert _invalid_ssids('ssid="Example-SSID\n"') == ["Example-SSID\n"]
+
+
+def test_ssid_helper_accepts_placeholders() -> None:
+    assert _invalid_ssids('<interface ssid="Example-SSID" />') == []
+    assert _invalid_ssids('<interface ssid="Example-SSID-2" ssid="" />') == []
+    assert _invalid_ssids("\tSSID: Example-SSID\r\n\tSSID:\n") == []
+
+
+def test_ssid_helper_ignores_bssid_attribute() -> None:
+    # A BSSID is a MAC, which the separated-MAC rule judges; read as an SSID it would be flagged twice.
+    assert _extract_ssids('bssid="f0:f0:00:00:00:01"') == []
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_domain_wifi.py tests/test_fixtures_redacted.py -q -p no:cacheprovider`

Expected: `2 errors` during collection, `No module named 'soundtouch_watchdog.domain.wifi'`. The assertion-level RED is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/domain/wifi.py`:

```python
"""The pure Wi-Fi rules: how one probe of a speaker ended, what its ``iw`` output says, and the set.

A probe is one ssh login running :func:`probe_command`: ``iw dev <if> link``, a marker line, then
``iw dev <if> station dump``. This module judges such a call (:func:`classify`), reads its output
(:func:`parse_iw_link`, :func:`parse_station_dump`) and builds the stored row (:func:`build_sample`).
It also holds the types the Wi-Fi set is made of: the interface name (:class:`Interface`), one probed
speaker (:class:`WifiSpeaker`) and the judgement of a speaker's ``/networkInfo`` answer
(:func:`judge_network`).

Pure: no I/O, no logging. Every function holds at most one probe's output and copies of it (the
speaker shell caps stdout at 64 KiB), so its memory is bounded by that cap, not by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from .shell import RunEnd, SpeakerAddress

__all__ = [
    "STATION_MARKER",
    "Interface",
    "IwLink",
    "NetworkInfo",
    "NetworkInterface",
    "NetworkJudgement",
    "NetworkState",
    "ProbeResult",
    "Sample",
    "SshOutcome",
    "StationDump",
    "WifiSetEntry",
    "WifiSpeaker",
    "build_sample",
    "classify",
    "got_in",
    "judge_network",
    "link_key",
    "parse_iw_link",
    "parse_station_dump",
    "probe_command",
    "split_probe_output",
]

#: The line the probe echoes between the two ``iw`` calls. Only a session that got in prints it.
STATION_MARKER = "===STATION==="

#: ssh's own exit status when it could not connect or log in.
_SSH_FAILED = 255

#: The one accepted shape of an interface name. ``fullmatch``: ``match`` would accept
#: ``wlan0;reboot``, and a ``$`` anchor ``wlan0\n``. ``re.ASCII`` keeps any later ``\d`` ASCII too.
_INTERFACE_NAME = re.compile(r"wlan[0-9]", re.ASCII)

# The iw parsers. ``[ \t]`` instead of ``\s``: ``\s`` crosses a line end, so an empty ``SSID:`` would
# take the next line as its value. Numbers are spelled out, so a ``.`` alone never reaches float().
_LINK_BSSID = re.compile(r"^Connected to ((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", re.MULTILINE | re.ASCII)
_LINK_SSID = re.compile(r"^[ \t]*SSID:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
_LINK_FREQ = re.compile(r"^[ \t]*freq:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_SIGNAL = re.compile(r"^[ \t]*signal:[ \t]*(-?[0-9]+)[ \t]*dBm", re.MULTILINE | re.ASCII)
_TX_BITRATE = re.compile(r"^[ \t]*tx bitrate:[ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*MBit/s", re.MULTILINE | re.ASCII)
_STATION = re.compile(r"^Station ", re.MULTILINE)
_SIGNAL_AVG = re.compile(r"^[ \t]*signal avg:[ \t]*(-?[0-9]+)[ \t]*dBm", re.MULTILINE | re.ASCII)
_RX_BITRATE = re.compile(r"^[ \t]*rx bitrate:[ \t]*([0-9]+(?:\.[0-9]+)?)[ \t]*MBit/s", re.MULTILINE | re.ASCII)
_TX_RETRIES = re.compile(r"^[ \t]*tx retries:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_TX_FAILED = re.compile(r"^[ \t]*tx failed:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_TX_PACKETS = re.compile(r"^[ \t]*tx packets:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_RX_PACKETS = re.compile(r"^[ \t]*rx packets:[ \t]*([0-9]+)", re.MULTILINE | re.ASCII)
_INACTIVE = re.compile(r"^[ \t]*inactive time:[ \t]*([0-9]+)[ \t]*ms", re.MULTILINE | re.ASCII)

_WIFI_CONNECTED = "NETWORK_WIFI_CONNECTED"
_ETHERNET_CONNECTED = "NETWORK_ETHERNET_CONNECTED"


class SshOutcome(StrEnum):
    """How one probe's ssh call ended, as the Wi-Fi rules count it.

    Attributes:
        OK: ssh got in and ``iw`` exited 0: the output describes the link.
        LOST: ssh could not get in or ran out of time: the link is in doubt.
        HOSTKEY: ssh refused because the speaker's host key changed; says nothing about the link.
        UNUSABLE: anything else (no ssh program, output over the cap, a remote ``iw`` that failed);
            says nothing about the link.
    """

    OK = "ok"
    LOST = "lost"
    HOSTKEY = "hostkey"
    UNUSABLE = "unusable"


def _lines(text: str) -> list[str]:
    """Split ``text`` into lines, taking ``\\r\\n``, a lone ``\\r`` and ``\\n`` as line ends."""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _is_marker(line: str) -> bool:
    return line.rstrip(" \t") == STATION_MARKER


def got_in(stdout: str) -> bool:
    """Tell whether the probe's ssh session got in: a line of its stdout is the marker.

    Args:
        stdout: The probe's stdout, as capped by the speaker shell.

    Returns:
        True when one line, its trailing blanks and ``\\r`` dropped, equals :data:`STATION_MARKER`.

    Examples:
        >>> got_in("Not connected.\\r\\n===STATION===\\r\\n")
        True
        >>> got_in("echo ===STATION===")
        False
    """
    return any(_is_marker(line) for line in _lines(stdout))


def classify(
    end: RunEnd, returncode: int, *, host_key_changed: bool, got_in: bool, waited_for_first_contact: bool = False
) -> SshOutcome:
    """Judge one probe's ssh call.

    ssh passes the remote command's exit status through, so a remote ``iw`` exiting 255 has ssh's
    own number; whether the session got in is therefore read from the marker, not from the status.
    ``lost`` means the link: only an ssh that was started and could not get in counts. A call whose
    ssh never started (``NOT_STARTED``: its time went waiting for another speaker's first contact)
    says nothing about this speaker, so it is ``unusable`` whatever the status beside it. Nor does
    a timeout of a call that first waited for another speaker's first contact: this host cut its
    time short, not the speaker, so it is ``unusable`` too; a quick answer after such a wait (ssh's
    255, any other exit) came from the speaker and keeps its reading.

    ================  =======  ===============================================  ==========
    host key changed  got in   end and status                                   outcome
    ================  =======  ===============================================  ==========
    yes               any      any                                              hostkey
    no                yes      EXITED 0                                         ok
    no                yes      anything else                                    unusable
    no                no       TIMED_OUT without a wait for another speaker's   lost
                               first contact, or EXITED 255
    no                no       anything else (TIMED_OUT after such a wait,      unusable
                               OVER_CAP, NOT_STARTABLE, NOT_FOUND,
                               NOT_STARTED, EXITED with another status, 0 too)
    ================  =======  ===============================================  ==========

    Args:
        end: How the runner saw the call end.
        returncode: The call's exit status.
        host_key_changed: Whether ssh refused over a changed host key.
        got_in: Whether stdout holds the marker line (:func:`got_in`).
        waited_for_first_contact: Whether the call waited for another speaker's first ssh contact
            before its ssh started, so ssh had less than the call's timeout.

    Returns:
        The outcome.

    Examples:
        >>> classify(RunEnd.EXITED, 0, host_key_changed=False, got_in=True)
        <SshOutcome.OK: 'ok'>
        >>> classify(RunEnd.EXITED, 255, host_key_changed=False, got_in=True)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.EXITED, 255, host_key_changed=False, got_in=False)
        <SshOutcome.LOST: 'lost'>
        >>> classify(RunEnd.TIMED_OUT, 124, host_key_changed=False, got_in=False)
        <SshOutcome.LOST: 'lost'>
        >>> classify(RunEnd.TIMED_OUT, 124, host_key_changed=False, got_in=False, waited_for_first_contact=True)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.NOT_FOUND, 127, host_key_changed=False, got_in=False)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.NOT_STARTED, 124, host_key_changed=False, got_in=False)
        <SshOutcome.UNUSABLE: 'unusable'>
        >>> classify(RunEnd.EXITED, 255, host_key_changed=True, got_in=False)
        <SshOutcome.HOSTKEY: 'hostkey'>
    """
    if host_key_changed:
        return SshOutcome.HOSTKEY
    if got_in:
        return SshOutcome.OK if end is RunEnd.EXITED and returncode == 0 else SshOutcome.UNUSABLE
    if end is RunEnd.EXITED and returncode == _SSH_FAILED:
        return SshOutcome.LOST
    if end is RunEnd.TIMED_OUT and not waited_for_first_contact:
        return SshOutcome.LOST
    return SshOutcome.UNUSABLE


@dataclass(frozen=True, slots=True)
class Interface:
    """A speaker's Wi-Fi interface name, as the probe may put it in a remote shell command.

    The only constructor parses: the whole value must be ``wlan`` and one ASCII digit. The name
    comes from the speaker's own ``/networkInfo`` answer and ends up in a command a root shell on the
    speaker runs, so anything else is refused, and the refusal names the value's length only.

    Attributes:
        name: The interface name, e.g. ``wlan0``.

    Raises:
        ValueError: ``name`` is not ``wlan`` and one digit 0 to 9.

    Examples:
        >>> Interface("wlan0").name
        'wlan0'
        >>> Interface("wlan0;reboot")
        Traceback (most recent call last):
        ...
        ValueError: Interface refused: not 'wlan' and one digit 0 to 9; the value has 12 characters
    """

    name: str

    def __post_init__(self) -> None:
        """Refuse any name but ``wlan0`` to ``wlan9``."""
        if _INTERFACE_NAME.fullmatch(self.name) is None:
            msg = f"Interface refused: not 'wlan' and one digit 0 to 9; the value has {len(self.name)} characters"
            raise ValueError(msg)


def probe_command(interface: Interface) -> str:
    """Build the one remote command a probe runs.

    Args:
        interface: The speaker's Wi-Fi interface.

    Returns:
        The link view, the marker line, then the station dump.

    Examples:
        >>> probe_command(Interface("wlan0"))
        'iw dev wlan0 link; echo ===STATION===; iw dev wlan0 station dump'
    """
    name = interface.name
    return f"iw dev {name} link; echo {STATION_MARKER}; iw dev {name} station dump"


@dataclass(frozen=True, slots=True, kw_only=True)
class IwLink:
    """What ``iw dev <if> link`` says; a field is None where the output does not carry it.

    Attributes:
        connected: Whether the interface is associated (``Not connected.`` reads False).
        bssid: The access point's BSSID.
        ssid: The network name.
        freq_mhz: The channel's frequency.
        signal_dbm: The signal level.
        tx_bitrate_mbit: The transmit bitrate.
    """

    connected: bool
    bssid: str | None = None
    ssid: str | None = None
    freq_mhz: int | None = None
    signal_dbm: int | None = None
    tx_bitrate_mbit: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StationDump:
    """What ``iw dev <if> station dump`` says of the first station; None where it is absent.

    Attributes:
        signal_dbm: The signal level.
        signal_avg_dbm: The signal level averaged by the driver.
        tx_bitrate_mbit: The transmit bitrate.
        rx_bitrate_mbit: The receive bitrate.
        tx_retries: Transmit retries since association.
        tx_failed: Failed transmits since association.
        tx_packets: Packets sent since association.
        rx_packets: Packets received since association.
        inactive_ms: Milliseconds since the station was last active.
    """

    signal_dbm: int | None = None
    signal_avg_dbm: int | None = None
    tx_bitrate_mbit: float | None = None
    rx_bitrate_mbit: float | None = None
    tx_retries: int | None = None
    tx_failed: int | None = None
    tx_packets: int | None = None
    rx_packets: int | None = None
    inactive_ms: int | None = None


def _text(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.search(text)
    return found.group(1) if found else None


def _int(pattern: re.Pattern[str], text: str) -> int | None:
    found = _text(pattern, text)
    return int(found) if found is not None else None


def _float(pattern: re.Pattern[str], text: str) -> float | None:
    found = _text(pattern, text)
    return float(found) if found is not None else None


def _normalised(text: str) -> str:
    return "\n".join(_lines(text))


def parse_iw_link(text: str) -> IwLink:
    """Read the output of ``iw dev <if> link``.

    A speaker that is not associated answers ``Not connected.`` and exits 0, so that is a reading,
    not a failure.

    Args:
        text: The link view; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The association, or ``IwLink(connected=False)`` when there is none.

    Examples:
        >>> parse_iw_link("Not connected.")
        IwLink(connected=False, bssid=None, ssid=None, freq_mhz=None, signal_dbm=None, tx_bitrate_mbit=None)
        >>> parse_iw_link("Connected to f0:f0:00:00:00:01 (on wlan0)\\r\\n\\tfreq: 2437\\r\\n").freq_mhz
        2437
    """
    text = _normalised(text)
    bssid = _text(_LINK_BSSID, text)
    if bssid is None:
        return IwLink(connected=False)
    return IwLink(
        connected=True,
        bssid=bssid,
        ssid=_text(_LINK_SSID, text),
        freq_mhz=_int(_LINK_FREQ, text),
        signal_dbm=_int(_SIGNAL, text),
        tx_bitrate_mbit=_float(_TX_BITRATE, text),
    )


def parse_station_dump(text: str) -> StationDump:
    """Read the output of ``iw dev <if> station dump``: the counters the link view lacks.

    A key and its value are parted by a tab, except ``signal:``, which the firmware writes with two
    spaces and a tab; the patterns take any run of blanks. On a station interface the dump lists the
    one access point; with more stations, the first one's values are read.

    Args:
        text: The station dump; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The readings, all None when the dump lists no station.

    Examples:
        >>> parse_station_dump("Station f0:f0:00:00:00:01 (on wlan0)\\n\\ttx failed:\\t2\\n").tx_failed
        2
        >>> parse_station_dump("") == StationDump()
        True
    """
    text = _normalised(text)
    if _STATION.search(text) is None:
        return StationDump()
    return StationDump(
        signal_dbm=_int(_SIGNAL, text),
        signal_avg_dbm=_int(_SIGNAL_AVG, text),
        tx_bitrate_mbit=_float(_TX_BITRATE, text),
        rx_bitrate_mbit=_float(_RX_BITRATE, text),
        tx_retries=_int(_TX_RETRIES, text),
        tx_failed=_int(_TX_FAILED, text),
        tx_packets=_int(_TX_PACKETS, text),
        rx_packets=_int(_RX_PACKETS, text),
        inactive_ms=_int(_INACTIVE, text),
    )


def split_probe_output(stdout: str) -> tuple[str, str]:
    """Cut a probe's stdout at the first marker line.

    Args:
        stdout: The probe's stdout; ``\\r\\n`` and a lone ``\\r`` are taken as line ends.

    Returns:
        The link view (before the marker line) and the station dump (after it), with ``\\n`` line
        ends; the whole output and ``""`` when there is no marker line.

    Examples:
        >>> split_probe_output("Not connected.\\r\\n===STATION===\\r\\n")
        ('Not connected.', '')
    """
    lines = _lines(stdout)
    for index, line in enumerate(lines):
        if _is_marker(line):
            return "\n".join(lines[:index]), "\n".join(lines[index + 1 :])
    return "\n".join(lines), ""


def link_key(bssid: str | None, freq_mhz: int | None) -> str | None:
    """Name the radio a speaker is linked to: the BSSID's last octet and the channel's frequency.

    Args:
        bssid: The access point's BSSID.
        freq_mhz: The frequency.

    Returns:
        ``<last octet>@<MHz>``, or None when either is missing.

    Examples:
        >>> link_key("f0:f0:00:00:00:5f", 5300)
        '5f@5300'
        >>> link_key("f0:f0:00:00:00:5f", None) is None
        True
    """
    if bssid is None or freq_mhz is None:
        return None
    return f"{bssid[-2:]}@{freq_mhz}"


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSpeaker:
    """One speaker the sampler probes.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name, as read on the last site pass.
        address: The address ssh is given.
        interface: The Wi-Fi interface the probe reads.
    """

    device_id: str
    name: str
    address: SpeakerAddress
    interface: Interface


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeResult:
    """What one probe of one speaker found, before it becomes a :class:`Sample`.

    Attributes:
        reachable: Whether port 8090 took a TCP connect within the bound.
        outcome: How the ssh call ended (:func:`classify`).
        stdout: The ssh call's stdout (holds the SSID and the BSSID).
        stderr_tail: One line of ssh's stderr, the only text a sample's ``error`` is taken from.
        took_ms: The probe's wall time.
    """

    reachable: bool
    outcome: SshOutcome
    stdout: str
    stderr_tail: str
    took_ms: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    """One speaker at one grid minute: the stored row (design table 4.3, in its order).

    The link and station fields are None unless ``ssh_outcome`` is ``ok``; ``error`` is None when it
    is ``ok``.

    Attributes:
        device_id: The speaker's device id.
        ts: The grid minute, epoch seconds.
        name: The speaker's name.
        ip: The address probed.
        reachable: Whether port 8090 took a TCP connect within the bound.
        ssh_outcome: How the ssh call ended.
        connected: Whether the interface was associated.
        bssid: The access point's BSSID.
        ssid: The network name.
        freq_mhz: The channel's frequency.
        signal_dbm: The signal level, the station dump's or else the link view's.
        signal_avg_dbm: The averaged signal level.
        tx_bitrate_mbit: The transmit bitrate, the station dump's or else the link view's.
        rx_bitrate_mbit: The receive bitrate.
        tx_retries: Transmit retries since association.
        tx_failed: Failed transmits since association.
        tx_packets: Packets sent since association.
        rx_packets: Packets received since association.
        inactive_ms: Milliseconds since the station was last active.
        error: One line of ssh's stderr when the outcome is not ``ok``.
        took_ms: The probe's wall time.
    """

    device_id: str
    ts: int
    name: str
    ip: str
    reachable: bool
    ssh_outcome: SshOutcome
    connected: bool | None
    bssid: str | None
    ssid: str | None
    freq_mhz: int | None
    signal_dbm: int | None
    signal_avg_dbm: int | None
    tx_bitrate_mbit: float | None
    rx_bitrate_mbit: float | None
    tx_retries: int | None
    tx_failed: int | None
    tx_packets: int | None
    rx_packets: int | None
    inactive_ms: int | None
    error: str | None
    took_ms: int


def _prefer[T](first: T | None, fallback: T | None) -> T | None:
    """Take ``first`` unless it is absent.

    The station dump's signal and bitrate win over the link view's: they carry the driver's
    averaging window, and the dump is the only source of the counters anyway.
    """
    return first if first is not None else fallback


def _readings(probe: ProbeResult) -> tuple[IwLink | None, StationDump]:
    """Parse the probe's output, or read nothing when the call says nothing about the link."""
    if probe.outcome is not SshOutcome.OK:
        return None, StationDump()
    link_text, station_text = split_probe_output(probe.stdout)
    return parse_iw_link(link_text), parse_station_dump(station_text)


def build_sample(speaker: WifiSpeaker, *, ts: int, probe: ProbeResult) -> Sample:
    """Build the stored row of one probe.

    Args:
        speaker: The speaker probed.
        ts: The grid minute the round belongs to.
        probe: What the probe found.

    Returns:
        The sample: link and station fields only for an ``ok`` outcome, ``error`` (ssh's stderr
        tail, never stdout) only for any other.
    """
    link, station = _readings(probe)
    seen = link or IwLink(connected=False)
    return Sample(
        device_id=speaker.device_id,
        ts=ts,
        name=speaker.name,
        ip=speaker.address.text,
        reachable=probe.reachable,
        ssh_outcome=probe.outcome,
        connected=None if link is None else link.connected,
        bssid=seen.bssid,
        ssid=seen.ssid,
        freq_mhz=seen.freq_mhz,
        signal_dbm=_prefer(station.signal_dbm, seen.signal_dbm),
        signal_avg_dbm=station.signal_avg_dbm,
        tx_bitrate_mbit=_prefer(station.tx_bitrate_mbit, seen.tx_bitrate_mbit),
        rx_bitrate_mbit=station.rx_bitrate_mbit,
        tx_retries=station.tx_retries,
        tx_failed=station.tx_failed,
        tx_packets=station.tx_packets,
        rx_packets=station.rx_packets,
        inactive_ms=station.inactive_ms,
        error=None if probe.outcome is SshOutcome.OK else probe.stderr_tail,
        took_ms=probe.took_ms,
    )


class NetworkState(StrEnum):
    """What a speaker's ``/networkInfo`` answer says about how it is connected.

    Attributes:
        WIFI: A Wi-Fi interface is connected and its name is accepted: the speaker is sampled.
        WIRED: No Wi-Fi interface is connected, an Ethernet one is: the speaker is not sampled.
        UNANSWERED: No answer: the speaker's row in the set is kept as the last good read left it.
        UNCLEAR: An answer, but neither a usable Wi-Fi link nor a wired one, or a connected Wi-Fi
            interface whose name :class:`Interface` refuses: the speaker is left out.
    """

    WIFI = "wifi"
    WIRED = "wired"
    UNANSWERED = "unanswered"
    UNCLEAR = "unclear"


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkInterface:
    """One ``<interface>`` of a ``/networkInfo`` answer.

    Attributes:
        kind: The XML ``type`` attribute.
        name: The interface name, as the speaker wrote it (not yet an :class:`Interface`).
        state: The XML ``state`` attribute, e.g. ``NETWORK_WIFI_CONNECTED``.
        ip: The XML ``ipAddress`` attribute.
    """

    kind: str
    name: str
    state: str
    ip: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkInfo:
    """A speaker's ``/networkInfo`` answer, reduced to its interfaces.

    Attributes:
        interfaces: The interfaces, in the answer's order.
    """

    interfaces: tuple[NetworkInterface, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkJudgement:
    """What :func:`judge_network` decided for one speaker.

    Attributes:
        state: How the speaker is connected.
        interface: The Wi-Fi interface to probe, for ``WIFI`` only.
        refused_name_length: The length of a connected Wi-Fi interface's refused name, for the
            warning that must not show the name itself.
    """

    state: NetworkState
    interface: Interface | None = None
    refused_name_length: int | None = None


def _accepted(name: str) -> Interface | None:
    """Parse ``name`` with :class:`Interface`, its only constructor, or None when it refuses."""
    try:
        return Interface(name)
    except ValueError:
        return None


def _wifi_judgement(info: NetworkInfo) -> NetworkJudgement | None:
    """Judge the connected Wi-Fi interfaces: the first accepted name wins over a refused one."""
    names = [item.name for item in info.interfaces if item.state == _WIFI_CONNECTED]
    accepted = [interface for interface in map(_accepted, names) if interface is not None]
    if accepted:
        return NetworkJudgement(state=NetworkState.WIFI, interface=accepted[0])
    if names:
        return NetworkJudgement(state=NetworkState.UNCLEAR, refused_name_length=len(names[0]))
    return None


def judge_network(info: NetworkInfo | None) -> NetworkJudgement:
    """Decide from a speaker's ``/networkInfo`` answer whether the sampler probes it.

    Args:
        info: The parsed answer, or None when the speaker did not answer.

    Returns:
        ``UNANSWERED`` for no answer; ``WIFI`` with the interface for a connected Wi-Fi interface
        whose name is accepted; ``UNCLEAR`` with the name's length for one whose name is refused;
        else ``WIRED`` for a connected Ethernet interface; else ``UNCLEAR``.

    Examples:
        >>> judge_network(None).state
        <NetworkState.UNANSWERED: 'unanswered'>
        >>> wifi = NetworkInterface(kind="WIFI_INTERFACE", name="wlan0", state="NETWORK_WIFI_CONNECTED", ip="")
        >>> judge_network(NetworkInfo(interfaces=(wifi,))).interface
        Interface(name='wlan0')
    """
    if info is None:
        return NetworkJudgement(state=NetworkState.UNANSWERED)
    wifi = _wifi_judgement(info)
    if wifi is not None:
        return wifi
    if any(item.state == _ETHERNET_CONNECTED for item in info.interfaces):
        return NetworkJudgement(state=NetworkState.WIRED)
    return NetworkJudgement(state=NetworkState.UNCLEAR)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiSetEntry:
    """One speaker's line for the Wi-Fi set, as a site pass writes it.

    Attributes:
        device_id: The speaker's device id.
        name: The speaker's name.
        ip: The speaker's address.
        state: How the speaker is connected.
        interface: The Wi-Fi interface to probe, for ``WIFI`` only.
    """

    device_id: str
    name: str
    ip: str
    state: NetworkState
    interface: Interface | None
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_domain_wifi.py tests/test_fixtures_redacted.py -q -p no:cacheprovider`

Expected: `348 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t7.json`:

```json
{
 "tests": [
  "tests/test_domain_wifi.py"
 ],
 "arms": [
  {
   "label": "fullmatch-to-match",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "if _INTERFACE_NAME.fullmatch(self.name) is None:",
   "new": "if _INTERFACE_NAME.match(self.name) is None:"
  },
  {
   "label": "digit-class-unicode",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "r\"wlan[0-9]\", re.ASCII)",
   "new": "r\"wlan\\d\")"
  },
  {
   "label": "marker-ignored",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "return any(_is_marker(line) for line in _lines(stdout))",
   "new": "return True"
  },
  {
   "label": "remote-255-lost",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "returncode == 0 else SshOutcome.UNUSABLE",
   "new": "returncode == 0 else (SshOutcome.LOST if returncode == _SSH_FAILED else SshOutcome.UNUSABLE)"
  },
  {
   "label": "timeout-unusable",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "    if end is RunEnd.TIMED_OUT and not waited_for_first_contact:\n        return SshOutcome.LOST\n",
   "new": ""
  },
  {
   "label": "hostkey-after-got-in",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "    if host_key_changed:\n        return SshOutcome.HOSTKEY\n    if got_in:\n        return SshOutcome.OK if end is RunEnd.EXITED and returncode == 0 else SshOutcome.UNUSABLE\n",
   "new": "    if got_in:\n        return SshOutcome.OK if end is RunEnd.EXITED and returncode == 0 else SshOutcome.UNUSABLE\n    if host_key_changed:\n        return SshOutcome.HOSTKEY\n"
  },
  {
   "label": "station-before-link",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "return first if first is not None else fallback",
   "new": "return fallback if fallback is not None else first"
  },
  {
   "label": "error-from-stdout",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "else probe.stderr_tail,",
   "new": "else probe.stdout,"
  },
  {
   "label": "redaction-ssid-rule-dropped",
   "file": "tests/test_fixtures_redacted.py",
   "old": "return [value for value in _extract_ssids(text) if not _SSID_ALLOWED.fullmatch(value)]",
   "new": "return []",
   "tests": [
    "tests/test_fixtures_redacted.py"
   ]
  },
  {
   "label": "judge-refused-name-as-wifi",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "NetworkJudgement(state=NetworkState.UNCLEAR, refused_name_length=len(names[0]))",
   "new": "NetworkJudgement(state=NetworkState.WIFI, refused_name_length=len(names[0]))"
  },
  {
   "label": "not-started-lost",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "    if end is RunEnd.TIMED_OUT and not waited_for_first_contact:\n",
   "new": "    if end is RunEnd.NOT_STARTED or (end is RunEnd.TIMED_OUT and not waited_for_first_contact):\n"
  },
  {
   "label": "waited-timeout-lost",
   "file": "src/soundtouch_watchdog/domain/wifi.py",
   "old": "    if end is RunEnd.TIMED_OUT and not waited_for_first_contact:\n",
   "new": "    if end is RunEnd.TIMED_OUT:\n"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t7.json" --timeout 300 --log-dir "$SCR/arms-t7"`

Expected: `baseline: GREEN`, 12 `KILLED` lines (`fullmatch-to-match`, `digit-class-unicode`, `marker-ignored`, `remote-255-lost`, `timeout-unusable`, `hostkey-after-got-in`, `station-before-link`, `error-from-stdout`, `redaction-ssid-rule-dropped`, `judge-refused-name-as-wifi`, `not-started-lost`, `waited-timeout-lost`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t7.txt` holding this message:

```text
feat(wifi): the pure Wi-Fi rules: probe outcome, interface name, iw parsers, sample and set types (31 Task 7)

New domain/wifi.py, pure (no I/O, no logging):

- SshOutcome and classify(end, returncode, *, host_key_changed, got_in): a changed host key is
  hostkey; a session that got in (the ===STATION=== marker line in stdout) is ok only for EXITED 0,
  else unusable, since ssh passes a remote status through (D-5); not got in, TIMED_OUT and ssh's
  own 255 are lost, everything else unusable.
- Interface: the only constructor accepts re.fullmatch(r"wlan[0-9]", value, re.ASCII); the
  refusal names the value's length, never the value (D-4). probe_command(interface).
- IwLink, StationDump, parse_iw_link, parse_station_dump, split_probe_output: the old sampler's
  patterns, with [ \t] for \s (an empty SSID line no longer takes the next line as its value) and
  spelled-out numbers (a lone "." never reaches float()); \r\n and a lone \r are line ends.
- link_key(bssid, freq_mhz): "<last octet>@<MHz>", None when either is missing.
- Sample (design table 4.3, in its order), ProbeResult and build_sample(speaker, *, ts, probe):
  link and station fields only for ok, the station dump's signal and bitrate before the link
  view's, error only for other outcomes and only from ssh's stderr tail.
- WifiSpeaker, NetworkState, NetworkInterface, NetworkInfo, NetworkJudgement, judge_network and
  WifiSetEntry for the set.

The fixture redaction gate now scans .txt fixtures and refuses any SSID (an XML ssid attribute or
an iw SSID: line) other than Example-SSID(-N) or empty. Three iw fixtures under
tests/fixtures/wifi/, re-typed in the captured format with the BSSID in f0:f0.

Memory: every function holds one probe's output and copies of it, bounded by the shell's 64 KiB
stdout cap.

classify's docstring, table and a doctest name NOT_STARTED -> unusable, and a test pins
it for any returncode: a call whose ssh never started (its time went waiting for another
speaker's first contact) says nothing about the link, and lost must mean the link (D-5).
The code already mapped every end but TIMED_OUT and ssh's 255 to unusable, so it is kept.
classify also takes waited_for_first_contact: a TIMED_OUT without getting in after a
wait for another speaker's first contact is unusable, as this host cut its time short, while
ssh's 255 or any other exit after such a wait keeps its reading.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t7.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 8: M2 the watchdog's SQLite store: open, migrations, the round write, retention, the Wi-Fi set

**Files:**
- Create: `src/soundtouch_watchdog/adapters/store/__init__.py`
- Create: `src/soundtouch_watchdog/adapters/store/sqlite.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/domain/errors.py`
- Test (new): `tests/test_store_sqlite.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 7's `Sample`, `WifiSpeaker`, `WifiSetEntry`, `Interface`, `NetworkState`; Task 4's `SpeakerAddress`.
- Produces (read off the built commit):
  - `adapters/store/sqlite.py`: `DB_FILE_NAME = 'watchdog.sqlite'`; `SQLITE_FLOOR = (3, 30, 0)`; `SCHEMA_V1 = "\nCREATE TABLE schema_version (\n    version    INTEGER NOT...`; `MIGRATIONS = ((1, SCHEMA_V1),)`; `WAL_SIZE_LIMIT = 4 * 1024 * 1024`; `fault_of(error: sqlite3.Error) -> StoreFault`; `require_sqlite(version_info: tuple[int, int, int]) -> None`; `RoundWritten(inserted: int, ignored: int)`; `StoredWifiSet(speakers: tuple[WifiSpeaker, ...], skipped: int)`; `WatchdogDb(connection: sqlite3.Connection) with .open(path: Path, *, read_only: bool=False, busy_timeout_ms: int=5000, now: Callable[[], int]=_epoch_now) -> Self, .close() -> None, .write_round(samples: Sequence[Sample]) -> RoundWritten, .prune(device_id: str, *, before: int) -> int, .vacuum() -> None, .device_ids() -> tuple[str, ...], .wifi_speakers() -> StoredWifiSet, .record_wifi_set(entries: Sequence[WifiSetEntry], *, read_at: int) -> None`
  - `application/ports.py`: `SampleSink with .write_round(samples: Sequence[Sample]) -> RoundWritten, .prune(device_id: str, *, before: int) -> int, .vacuum() -> None, .device_ids() -> tuple[str, ...]`; `WifiSetStore with .wifi_speakers() -> StoredWifiSet, .record_wifi_set(entries: Sequence[WifiSetEntry], *, read_at: int) -> None`
  - `domain/errors.py`: `SqliteTooOldError(found: tuple[int, int, int], *, floor: tuple[int, int, int])`; `DatabaseMissingError(path: Path)`; `DatabaseNewerError(path: Path, *, stored: int, known: int)`; `DatabaseOlderError(path: Path, *, stored: int, known: int)`; `StoreFault (BUSY, FULL, DAMAGED, OTHER)`; `WifiStoreError(detail: str, *, fault: StoreFault)`

**Out of scope** - do NOT touch, though they look related:
- Damage at start (Task 10) and while `serve` runs (Task 12's capped warning).
- The report's read queries (M3).
- Opening the file from `serve` (Task 13): nothing calls the store yet.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- the SQLite the test interpreter links is older than 3.30.

- [ ] **Step 1: Write the failing tests**

A real file in `tmp_path` and real connections; concurrency (the migration race, the busy timeout) with a second real connection holding the write lock.

Create `tests/test_store_sqlite.py`:

```python
"""The watchdog's SQLite store: open, migrations, the round write, retention and the Wi-Fi set.

Every test runs a real ``sqlite3`` database in ``tmp_path``. Locks are taken by a second real
connection, never simulated. The file-mode test sets the process umask: that is process-global
state, an edge of the operating system, so it is set and restored around the one test that needs it.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import sqlite3
import stat
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from soundtouch_watchdog.adapters.store.sqlite import (
    DB_FILE_NAME,
    MIGRATIONS,
    SCHEMA_V1,
    SQLITE_FLOOR,
    RoundWritten,
    WatchdogDb,
    fault_of,
    require_sqlite,
)
from soundtouch_watchdog.domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import (
    Interface,
    NetworkState,
    Sample,
    SshOutcome,
    WifiSetEntry,
    WifiSpeaker,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from soundtouch_watchdog.application.ports import SampleSink, WifiSetStore

pytestmark = pytest.mark.os_linux

NOW = 1_800_000_000
MINUTE = 1_800_000_060
SPEAKER_1 = "F0F000000001"
SPEAKER_2 = "F0F000000002"


def _sample(device_id: str = SPEAKER_1, ts: int = MINUTE, **changes: Any) -> Sample:
    base = Sample(
        device_id=device_id,
        ts=ts,
        name="Speaker 1",
        ip="192.0.2.5",
        reachable=True,
        ssh_outcome=SshOutcome.OK,
        connected=True,
        bssid="f0:f0:00:00:00:5f",
        ssid="Example-SSID",
        freq_mhz=5300,
        signal_dbm=-61,
        signal_avg_dbm=-60,
        tx_bitrate_mbit=65.0,
        rx_bitrate_mbit=72.2,
        tx_retries=3,
        tx_failed=1,
        tx_packets=1000,
        rx_packets=2000,
        inactive_ms=40,
        error=None,
        took_ms=120,
    )
    return dataclasses.replace(base, **changes)


# Each refusal test catches SQLite's own error too, so a refusal that escapes untranslated fails an
# assertion naming it rather than erroring out of the test.
_REFUSALS = (WifiStoreError, sqlite3.Error)


def _open(path: Path, *, read_only: bool = False, busy_timeout_ms: int = 5000) -> WatchdogDb:
    return WatchdogDb.open(path, read_only=read_only, busy_timeout_ms=busy_timeout_ms, now=lambda: NOW)


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / DB_FILE_NAME


def _rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    connection = sqlite3.connect(path, autocommit=True)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------------------------------------------------- open


def test_a_new_file_holds_schema_version_1_the_four_tables_and_its_pragmas(tmp_path: Path) -> None:
    path = _db_path(tmp_path)

    with _open(path):
        pass

    assert _rows(path, "SELECT version, applied_at FROM schema_version") == [(1, NOW)]
    tables = _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    assert tables == [("import_done",), ("sample",), ("schema_version",), ("wifi_speaker",)]
    assert _rows(path, "PRAGMA auto_vacuum") == [(2,)]
    assert _rows(path, "PRAGMA journal_mode") == [("wal",)]


def test_a_second_open_migrates_nothing(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    with _open(path):
        pass

    assert _rows(path, "SELECT count(*) FROM schema_version") == [(1,)]
    assert MIGRATIONS[-1][0] == 1


def test_the_sample_table_has_one_column_per_sample_field_in_order(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    columns = [row[1] for row in _rows(path, "PRAGMA table_info(sample)")]

    assert columns == [field.name for field in dataclasses.fields(Sample)]


def test_a_version_0_file_already_in_wal_mode_still_gets_incremental_vacuum(tmp_path: Path) -> None:
    # A file left between its first journal_mode write and its first table (a crash at creation):
    # page 1 exists, so the auto_vacuum pragma alone no longer takes effect.
    path = _db_path(tmp_path)
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.close()
    assert _rows(path, "PRAGMA auto_vacuum") == [(0,)]

    with _open(path):
        pass

    assert _rows(path, "PRAGMA auto_vacuum") == [(2,)]
    assert _rows(path, "SELECT version FROM schema_version") == [(1,)]


def _make_version_2(path: Path) -> None:
    with _open(path):
        pass
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (2, ?)", (NOW,))
    connection.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_a_newer_file_is_refused_naming_both_versions_and_left_untouched(tmp_path: Path, *, read_only: bool) -> None:
    path = _db_path(tmp_path)
    _make_version_2(path)
    before = _sha256(path)

    with pytest.raises(DatabaseNewerError) as refused:
        _open(path, read_only=read_only)

    assert (refused.value.stored, refused.value.known) == (2, 1)
    assert "version 2" in str(refused.value)
    assert "1" in str(refused.value)
    assert _sha256(path) == before
    assert _rows(path, "SELECT version FROM schema_version ORDER BY version") == [(1,), (2,)]


def test_a_read_only_open_refuses_a_missing_file_and_creates_none(tmp_path: Path) -> None:
    path = _db_path(tmp_path)

    # WifiStoreError too: without the check, SQLite's own refusal would be what the open raises.
    with pytest.raises((DatabaseMissingError, WifiStoreError)) as refused:
        _open(path, read_only=True)

    assert isinstance(refused.value, DatabaseMissingError)
    assert not path.exists()


def test_a_read_only_open_refuses_a_file_not_yet_migrated(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    path.touch()

    with pytest.raises(DatabaseOlderError) as refused:
        _open(path, read_only=True)

    assert (refused.value.stored, refused.value.known) == (0, 1)


def test_a_read_only_open_cannot_write(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path):
        pass

    with _open(path, read_only=True) as reader, pytest.raises(_REFUSALS) as refused:
        reader.write_round([_sample()])

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.OTHER
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)


def test_sqlite_older_than_the_floor_is_refused_naming_both_versions() -> None:
    with pytest.raises(SqliteTooOldError) as refused:
        require_sqlite((3, 29, 9))

    assert "3.29.9" in str(refused.value)
    assert "3.30.0" in str(refused.value)


def _refusal(version: tuple[int, int, int]) -> SqliteTooOldError | None:
    try:
        require_sqlite(version)
    except SqliteTooOldError as refused:
        return refused
    return None


def test_sqlite_at_the_floor_and_the_linked_one_are_accepted() -> None:
    assert SQLITE_FLOOR == (3, 30, 0)
    assert _refusal((3, 30, 0)) is None
    assert _refusal(sqlite3.sqlite_version_info) is None


def test_the_file_its_wal_and_its_shm_are_0600_under_a_umask_of_022(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    previous = os.umask(0o022)
    try:
        with _open(path) as db:
            db.write_round([_sample()])
            modes = {
                name: stat.S_IMODE(path.with_name(f"{path.name}{name}").stat().st_mode) for name in ("", "-wal", "-shm")
            }
    finally:
        os.umask(previous)

    assert modes == {"": 0o600, "-wal": 0o600, "-shm": 0o600}


def test_the_context_manager_closes_the_connection(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        pass

    # A closed connection is the caller's bug, not a fault of the store: it is never a WifiStoreError.
    with pytest.raises((sqlite3.ProgrammingError, WifiStoreError)) as misused:
        db.device_ids()

    assert isinstance(misused.value, sqlite3.ProgrammingError), misused.value


# -------------------------------------------------------------------------------------- connections


@pytest.mark.parametrize("read_only", [True, False])
def test_a_reader_that_has_read_sees_a_row_committed_after_that_read(tmp_path: Path, *, read_only: bool) -> None:
    path = _db_path(tmp_path)
    with _open(path) as writer, _open(path, read_only=read_only) as reader:
        assert reader.device_ids() == ()

        writer.write_round([_sample()])

        assert reader.device_ids() == (SPEAKER_1,)


#: What journal_size_limit cuts the -wal back to: one default autocheckpoint of 1000 4-KiB pages.
_WAL_LIMIT = 4 * 1024 * 1024
#: A filler written by another connection, so the -wal grows well past the limit first.
_FILLER = 10 * 1024 * 1024


@pytest.mark.parametrize("reopened", [False, True], ids=["fresh", "reopened"])
def test_the_wal_shrinks_back_to_the_limit_after_a_checkpoint(tmp_path: Path, *, reopened: bool) -> None:
    # The limit is a setting of each connection, never stored in the file: a reopened file needs it
    # set again. Another connection (with no limit) grows the -wal to its high-water mark and its
    # autocheckpoint copies it all back; the next write through the store restarts the -wal, and
    # only a limit cuts the file back then.
    path = _db_path(tmp_path)
    if reopened:
        _open(path).close()
    wal = path.with_name(f"{path.name}-wal")
    with _open(path) as db:
        other = sqlite3.connect(path, autocommit=True)
        try:
            other.execute("CREATE TABLE filler (data BLOB)")
            other.execute("INSERT INTO filler VALUES (randomblob(?))", (_FILLER,))
        finally:
            other.close()
        grown = wal.stat().st_size
        db.write_round([_sample()])
        shrunk = wal.stat().st_size
    assert grown > _FILLER
    assert 0 < shrunk <= _WAL_LIMIT


# ------------------------------------------------------------------------------------------- writes


def test_write_round_counts_inserted_and_ignored_and_keeps_the_row_stored_first(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        first = db.write_round([_sample(), _sample(SPEAKER_2)])
        again = db.write_round([_sample(signal_dbm=-90, took_ms=999), _sample(SPEAKER_2, ts=MINUTE + 60)])

    assert first == RoundWritten(inserted=2, ignored=0)
    assert again == RoundWritten(inserted=1, ignored=1)
    kept = _rows(path, "SELECT signal_dbm, took_ms FROM sample WHERE device_id = 'F0F000000001'")
    assert kept == [(-61, 120)]


def test_write_round_stores_every_field_as_given(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    lost = _sample(ssh_outcome=SshOutcome.LOST, connected=None, bssid=None, error="Connection timed out")
    with _open(path) as db:
        db.write_round([lost])

    row = _rows(path, "SELECT * FROM sample")[0]

    assert row[4:7] == (1, "lost", None)
    assert row[-2:] == ("Connection timed out", 120)


def _hold_write_lock(path: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(path, autocommit=True)
    holder.execute("BEGIN IMMEDIATE")
    return holder


def test_write_round_waits_for_the_busy_timeout_then_raises_busy(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path, busy_timeout_ms=200) as db:
        holder = _hold_write_lock(path)
        started = time.monotonic()
        try:
            with pytest.raises(_REFUSALS) as refused:
                db.write_round([_sample()])
            elapsed = time.monotonic() - started
        finally:
            holder.close()
        assert isinstance(refused.value, WifiStoreError), refused.value
        assert db.write_round([_sample()]) == RoundWritten(inserted=1, ignored=0)

    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert fault_of(refused.value.__cause__) is StoreFault.BUSY
    assert 0.15 <= elapsed <= 2.0


def test_a_migration_waits_for_the_write_lock_even_after_reading_the_version(tmp_path: Path) -> None:
    # A migration reads the stored version inside its transaction (two first opens race otherwise):
    # a deferred BEGIN takes a read snapshot there, and its first write then fails BUSY at once
    # instead of waiting for the lock.
    path = _db_path(tmp_path)
    _make_empty_wal_file(path)
    holder = _hold_write_lock(path)
    started = time.monotonic()
    try:
        with pytest.raises(_REFUSALS) as refused:
            _open(path, busy_timeout_ms=200)
        elapsed = time.monotonic() - started
    finally:
        holder.close()

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert 0.15 <= elapsed <= 2.0


def _make_empty_wal_file(path: Path) -> None:
    """A file with no table yet, already incremental and in WAL mode, as a first open leaves it."""
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.close()


def test_a_second_first_open_finds_the_migration_done_while_it_waited(tmp_path: Path) -> None:
    # Another process holds the write lock and migrates the new file; this open read version 0
    # before it waited for the lock, so it must read the version again once it holds the lock.
    path = _db_path(tmp_path)
    _make_empty_wal_file(path)
    holder = _hold_write_lock(path)
    opened: list[bool] = []
    failed: list[BaseException] = []

    def first_open() -> None:
        try:
            # A connection is closed in the thread that opened it.
            _open(path, busy_timeout_ms=5000).close()
            opened.append(True)
        except BaseException as error:  # handed to the test's thread, which asserts on it
            failed.append(error)

    waiter = threading.Thread(target=first_open)
    waiter.start()
    # Long enough for the open to read version 0 and block on the lock; were it slower, it would
    # read version 1 before its transaction and pass the same way.
    time.sleep(0.5)
    holder.executescript(SCHEMA_V1)
    holder.execute("INSERT INTO schema_version (version, applied_at) VALUES (1, ?)", (NOW - 60,))
    holder.execute("COMMIT")
    holder.close()
    waiter.join(timeout=10)

    assert failed == []
    assert opened == [True]
    assert _rows(path, "SELECT version, applied_at FROM schema_version") == [(1, NOW - 60)]


# ------------------------------------------------------------------------------------------- faults


def _error_with(code: int) -> sqlite3.Error:
    error = sqlite3.OperationalError("synthetic")
    error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize(
    ("code", "fault"),
    [
        (5, StoreFault.BUSY),
        (6, StoreFault.BUSY),
        (5 | (2 << 8), StoreFault.BUSY),
        (13, StoreFault.FULL),
        (11, StoreFault.DAMAGED),
        (11 | (1 << 8), StoreFault.DAMAGED),
        (26, StoreFault.DAMAGED),
        (8, StoreFault.OTHER),
        (1, StoreFault.OTHER),
    ],
)
def test_fault_of_reads_the_primary_result_code(code: int, fault: StoreFault) -> None:
    assert fault_of(_error_with(code)) is fault


def test_fault_of_an_error_without_a_code_is_other() -> None:
    assert fault_of(sqlite3.OperationalError("no code")) is StoreFault.OTHER


def test_a_file_that_is_no_database_reads_as_damaged(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    path.write_bytes(b"this is not an SQLite database " * 200)

    with pytest.raises(_REFUSALS) as refused:
        _open(path)

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.DAMAGED
    assert isinstance(refused.value.__cause__, sqlite3.DatabaseError)
    assert "damaged" in str(refused.value)
    assert "file is not a database" in str(refused.value)


def test_the_error_names_its_fault_and_the_databases_own_message() -> None:
    refused = WifiStoreError("database is locked", fault=StoreFault.BUSY)

    assert (refused.fault, refused.detail) == (StoreFault.BUSY, "database is locked")
    assert "busy" in str(refused)
    assert "database is locked" in str(refused)


def _drop(path: Path, table: str) -> None:
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"DROP TABLE {table}")
    connection.close()


def _write_lock_is_free(path: Path) -> bool:
    """Whether another connection takes the write lock at once (no transaction was left open)."""
    probe = sqlite3.connect(path, timeout=0, autocommit=True)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
    except sqlite3.OperationalError:
        return False
    finally:
        probe.close()
    return True


def _call_write_round(db: WatchdogDb) -> object:
    return db.write_round([_sample()])


def _call_prune(db: WatchdogDb) -> object:
    return db.prune(SPEAKER_1, before=MINUTE)


def _call_device_ids(db: WatchdogDb) -> object:
    return db.device_ids()


def _call_wifi_speakers(db: WatchdogDb) -> object:
    return db.wifi_speakers()


def _call_record_wifi_set(db: WatchdogDb) -> object:
    db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
    return None


@pytest.mark.parametrize(
    ("table", "call"),
    [
        ("sample", _call_write_round),
        ("sample", _call_prune),
        ("sample", _call_device_ids),
        ("wifi_speaker", _call_wifi_speakers),
        ("wifi_speaker", _call_record_wifi_set),
    ],
    ids=["write_round", "prune", "device_ids", "wifi_speakers", "record_wifi_set"],
)
def test_every_method_serve_calls_raises_the_domain_error_with_sqlites_as_its_cause(
    tmp_path: Path, table: str, call: Callable[[WatchdogDb], object]
) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        _drop(path, table)

        with pytest.raises(_REFUSALS) as refused:
            call(db)

        assert isinstance(refused.value, WifiStoreError), refused.value
        assert _write_lock_is_free(path)

    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert refused.value.fault is fault_of(refused.value.__cause__)
    assert f"no such table: {table}" in str(refused.value)


def test_vacuum_raises_busy_when_another_writer_holds_the_lock(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path, busy_timeout_ms=200) as db:
        holder = _hold_write_lock(path)
        started = time.monotonic()
        try:
            with pytest.raises(_REFUSALS) as refused:
                db.vacuum()
            elapsed = time.monotonic() - started
        finally:
            holder.close()

    assert isinstance(refused.value, WifiStoreError), refused.value
    assert refused.value.fault is StoreFault.BUSY
    assert isinstance(refused.value.__cause__, sqlite3.OperationalError)
    assert 0.15 <= elapsed <= 2.0


# ---------------------------------------------------------------------------------------- retention


def test_prune_deletes_only_that_devices_rows_older_than_before(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.write_round([_sample(ts=MINUTE), _sample(SPEAKER_2, ts=MINUTE)])
        db.write_round([_sample(ts=MINUTE + 60), _sample(SPEAKER_2, ts=MINUTE + 60)])

        deleted = db.prune(SPEAKER_1, before=MINUTE + 60)
        ids = db.device_ids()

    assert deleted == 1
    assert ids == (SPEAKER_1, SPEAKER_2)
    assert _rows(path, "SELECT device_id, ts FROM sample ORDER BY device_id, ts") == [
        (SPEAKER_1, MINUTE + 60),
        (SPEAKER_2, MINUTE),
        (SPEAKER_2, MINUTE + 60),
    ]


def test_vacuum_returns_every_free_page_after_a_large_delete(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    long_error = "e" * 200
    with _open(path) as db:
        for minute in range(40):
            db.write_round([_sample(ts=MINUTE + 60 * minute + second, error=long_error) for second in range(50)])
        db.prune(SPEAKER_1, before=MINUTE + 60 * 40)
        freed = _rows(path, "PRAGMA freelist_count")[0][0]

        db.vacuum()

        left = _rows(path, "PRAGMA freelist_count")[0][0]
    assert isinstance(freed, int)
    assert freed > 10
    assert left == 0


# ---------------------------------------------------------------------------------------- Wi-Fi set


def _entry(
    state: NetworkState, *, device_id: str = SPEAKER_1, ip: str = "192.0.2.5", name: str = "Speaker 1"
) -> WifiSetEntry:
    interface = Interface("wlan0") if state is NetworkState.WIFI else None
    return WifiSetEntry(device_id=device_id, name=name, ip=ip, state=state, interface=interface)


def _set_rows(path: Path) -> list[tuple[object, ...]]:
    return _rows(path, "SELECT device_id, name, ip, interface, wifi, read_at FROM wifi_speaker ORDER BY device_id")


def test_record_wifi_set_writes_wifi_and_wired_and_leaves_unclear_and_unknown_unanswered_out(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set(
            [
                _entry(NetworkState.WIFI),
                _entry(NetworkState.WIRED, device_id=SPEAKER_2, ip="192.0.2.6", name="Speaker 2"),
                _entry(NetworkState.UNCLEAR, device_id="F0F000000003"),
                _entry(NetworkState.UNANSWERED, device_id="F0F000000004"),
            ],
            read_at=NOW,
        )

    assert _set_rows(path) == [
        (SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW),
        (SPEAKER_2, "Speaker 2", "192.0.2.6", None, 0, NOW),
    ]


def test_record_wifi_set_moves_a_speaker_between_wifi_and_wired(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
        db.record_wifi_set([_entry(NetworkState.WIRED, ip="192.0.2.9")], read_at=NOW + 60)
        wired = _set_rows(path)
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW + 120)

    assert wired == [(SPEAKER_1, "Speaker 1", "192.0.2.9", None, 0, NOW + 60)]
    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW + 120)]


def test_an_unanswered_speaker_keeps_its_status_and_read_at_and_takes_the_new_address(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)

        db.record_wifi_set([_entry(NetworkState.UNANSWERED, ip="192.0.2.7", name="Speaker 1b")], read_at=NOW + 60)

    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1b", "192.0.2.7", "wlan0", 1, NOW)]


def test_an_unclear_speaker_keeps_its_row_as_it_was(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)

        db.record_wifi_set([_entry(NetworkState.UNCLEAR, ip="192.0.2.7")], read_at=NOW + 60)

    assert _set_rows(path) == [(SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW)]


def test_a_wifi_entry_without_an_interface_is_refused_and_nothing_of_the_set_is_written(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    broken = WifiSetEntry(
        device_id=SPEAKER_2, name="Speaker 2", ip="192.0.2.6", state=NetworkState.WIFI, interface=None
    )
    with _open(path) as db, pytest.raises(ValueError, match="no interface"):
        db.record_wifi_set([_entry(NetworkState.WIFI), broken], read_at=NOW)

    assert _set_rows(path) == []


def test_wifi_speakers_returns_the_wifi_rows_parsed_and_skips_a_tampered_one(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    with _open(path) as db:
        db.record_wifi_set(
            [
                _entry(NetworkState.WIFI),
                _entry(NetworkState.WIRED, device_id=SPEAKER_2, ip="192.0.2.6"),
                _entry(NetworkState.WIFI, device_id="F0F000000003", ip="192.0.2.8", name="Speaker 3"),
                _entry(NetworkState.WIFI, device_id="F0F000000004", ip="192.0.2.10", name="Speaker 4"),
                _entry(NetworkState.WIFI, device_id="F0F000000005", ip="192.0.2.11", name="Speaker 5"),
            ],
            read_at=NOW,
        )
        tamper = sqlite3.connect(path, autocommit=True)
        tamper.execute("UPDATE wifi_speaker SET interface = 'wlan0;reboot' WHERE device_id = 'F0F000000003'")
        tamper.execute("UPDATE wifi_speaker SET ip = '-oProxyCommand=x' WHERE device_id = 'F0F000000004'")
        tamper.execute("UPDATE wifi_speaker SET interface = NULL WHERE device_id = 'F0F000000005'")
        tamper.close()

        found = db.wifi_speakers()

    assert found.speakers == (
        WifiSpeaker(
            device_id=SPEAKER_1, name="Speaker 1", address=SpeakerAddress("192.0.2.5"), interface=Interface("wlan0")
        ),
    )
    assert found.skipped == 3


def test_the_store_conforms_to_the_sampler_ports(tmp_path: Path) -> None:
    with _open(_db_path(tmp_path)) as db:
        sink: SampleSink = db
        wifi_set: WifiSetStore = db

        assert sink.device_ids() == ()
        assert wifi_set.wifi_speakers().speakers == ()
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_store_sqlite.py -q -p no:cacheprovider`

Expected: `2 errors` during collection, `No module named 'soundtouch_watchdog.adapters.store'`. The assertion-level RED is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/store/__init__.py`:

```python
"""The store adapter: the watchdog's own SQLite database of Wi-Fi samples and the Wi-Fi set."""

from __future__ import annotations

from .sqlite import (
    DB_FILE_NAME,
    MIGRATIONS,
    SCHEMA_V1,
    SQLITE_FLOOR,
    RoundWritten,
    StoredWifiSet,
    WatchdogDb,
    fault_of,
    require_sqlite,
)

__all__ = [
    "DB_FILE_NAME",
    "MIGRATIONS",
    "SCHEMA_V1",
    "SQLITE_FLOOR",
    "RoundWritten",
    "StoredWifiSet",
    "WatchdogDb",
    "fault_of",
    "require_sqlite",
]
```

Create `src/soundtouch_watchdog/adapters/store/sqlite.py`:

```python
"""The watchdog's SQLite database: the Wi-Fi samples and the set of Wi-Fi speakers.

``serve`` keeps one file, ``watchdog.sqlite``, in its state directory. :meth:`WatchdogDb.open`
creates it (mode 0600, made before SQLite opens it, so its ``-wal`` and ``-shm`` files, which SQLite
gives the main file's mode, are 0600 too), sets the pragmas and runs every migration the file has
not had yet. A file a newer release wrote is refused and left untouched
(:class:`~soundtouch_watchdog.domain.errors.DatabaseNewerError`); a library older than
:data:`SQLITE_FLOOR` is refused before any file is touched.

Connections: each thread opens its own (``sqlite3`` refuses a connection used from another thread).
Every connection runs with ``autocommit=True``, so no transaction stays open between two queries: a
reader left inside one would keep its snapshot, never see a new sample, and stop the WAL checkpoint.
Every write that spans statements runs in ``BEGIN IMMEDIATE``, which takes the write lock first and
waits ``busy_timeout`` for it; a deferred transaction that has read takes a snapshot, and its first
write then fails busy at once when another writer holds the lock.

Errors: every refusal SQLite reports, in :meth:`WatchdogDb.open` and in every method, is raised as
:class:`~soundtouch_watchdog.domain.errors.WifiStoreError` naming its
:class:`~soundtouch_watchdog.domain.errors.StoreFault` (:func:`fault_of`), with SQLite's error as its
``__cause__``; a caller never needs ``sqlite3``. A misuse of the connection (used after
:meth:`WatchdogDb.close`, or from another thread) is a bug, not a fault of the store, and stays
``sqlite3.ProgrammingError``.

Memory: :meth:`WatchdogDb.write_round` holds the one round it is given, :meth:`WatchdogDb.record_wifi_set`
the one set; :meth:`WatchdogDb.wifi_speakers` and :meth:`WatchdogDb.device_ids` hold one entry per
speaker, bounded by the speakers sampled within the retention window. Retention and vacuum run
inside SQLite and load nothing. SQLite's page cache is capped at 2 MB per connection
(``cache_size=-2000``). Nothing grows with the number of stored samples. On disk, the ``-wal`` may
grow while a reader holds back the checkpoint; a writer cuts it back to :data:`WAL_SIZE_LIMIT` when
it restarts it.
"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from ...domain.errors import (
    DatabaseMissingError,
    DatabaseNewerError,
    DatabaseOlderError,
    SqliteTooOldError,
    StoreFault,
    WifiStoreError,
)
from ...domain.shell import SpeakerAddress
from ...domain.text import exception_text
from ...domain.wifi import Interface, NetworkState, Sample, WifiSpeaker

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from pathlib import Path
    from types import TracebackType

    from ...domain.wifi import WifiSetEntry

__all__ = [
    "DB_FILE_NAME",
    "MIGRATIONS",
    "SCHEMA_V1",
    "SQLITE_FLOOR",
    "WAL_SIZE_LIMIT",
    "RoundWritten",
    "StoredWifiSet",
    "WatchdogDb",
    "fault_of",
    "require_sqlite",
]

#: The database's file name in ``serve``'s state directory.
DB_FILE_NAME = "watchdog.sqlite"

#: The oldest SQLite the store runs on: the report's queries use window functions and ``FILTER``.
SQLITE_FLOOR: tuple[int, int, int] = (3, 30, 0)

#: Schema version 1 (design section 7.2).
SCHEMA_V1 = """
CREATE TABLE schema_version (
    version    INTEGER NOT NULL,
    applied_at INTEGER NOT NULL           -- epoch seconds
);
CREATE TABLE sample (
    device_id TEXT NOT NULL, ts INTEGER NOT NULL,
    name TEXT NOT NULL, ip TEXT NOT NULL,
    reachable INTEGER NOT NULL,
    ssh_outcome TEXT NOT NULL CHECK (ssh_outcome IN ('ok', 'lost', 'hostkey', 'unusable')),
    connected INTEGER, bssid TEXT, ssid TEXT, freq_mhz INTEGER,
    signal_dbm INTEGER, signal_avg_dbm INTEGER,
    tx_bitrate_mbit REAL, rx_bitrate_mbit REAL,
    tx_retries INTEGER, tx_failed INTEGER, tx_packets INTEGER, rx_packets INTEGER,
    inactive_ms INTEGER, error TEXT, took_ms INTEGER,
    PRIMARY KEY (device_id, ts)
) WITHOUT ROWID;
CREATE TABLE wifi_speaker (
    device_id TEXT PRIMARY KEY, name TEXT NOT NULL, ip TEXT NOT NULL,
    interface TEXT, wifi INTEGER NOT NULL, read_at INTEGER NOT NULL
);
CREATE TABLE import_done (
    source TEXT PRIMARY KEY, imported_at INTEGER NOT NULL,
    rows INTEGER NOT NULL, skipped INTEGER NOT NULL
);
"""

#: Every schema version and the SQL that makes it, oldest first; each runs in its own transaction.
MIGRATIONS: tuple[tuple[int, str], ...] = ((1, SCHEMA_V1),)

_NEWEST = MIGRATIONS[-1][0]
_PRIVATE_FILE = 0o600
_INCREMENTAL = 2
#: The size a writer cuts the ``-wal`` back to when it restarts it after a checkpoint: one default
#: autocheckpoint, 1000 pages of 4 KiB.
WAL_SIZE_LIMIT = 4 * 1024 * 1024
_WRITER_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA cache_size=-2000",
    # serve keeps the sampler's connection open for weeks, and without a limit the -wal stays at
    # its high-water mark (a long reader holding back the checkpoint, the first prune after a gap)
    # for as long as that connection lives. Set per connection, never stored in the file.
    f"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}",
)

# The columns in schema order, which is the order of Sample's fields (a test pins the two together).
_SAMPLE_FIELDS = tuple(field.name for field in dataclasses.fields(Sample))
_INSERT_SAMPLE = "INSERT OR IGNORE INTO sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
_UPSERT_SPEAKER = (
    "INSERT INTO wifi_speaker (device_id, name, ip, interface, wifi, read_at) VALUES (?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (device_id) DO UPDATE SET name = excluded.name, ip = excluded.ip, "
    "interface = excluded.interface, wifi = excluded.wifi, read_at = excluded.read_at"
)
_REFRESH_ADDRESS = "UPDATE wifi_speaker SET name = ?, ip = ? WHERE device_id = ?"
_SELECT_WIFI = "SELECT device_id, name, ip, interface FROM wifi_speaker WHERE wifi = 1 ORDER BY device_id"


_FAULTS = {
    sqlite3.SQLITE_BUSY: StoreFault.BUSY,
    sqlite3.SQLITE_LOCKED: StoreFault.BUSY,
    sqlite3.SQLITE_FULL: StoreFault.FULL,
    sqlite3.SQLITE_CORRUPT: StoreFault.DAMAGED,
    sqlite3.SQLITE_NOTADB: StoreFault.DAMAGED,
}


def fault_of(error: sqlite3.Error) -> StoreFault:
    """Name the kind of fault an ``sqlite3`` error reports.

    Args:
        error: The error ``sqlite3`` raised.

    Returns:
        The fault of its primary result code (the low byte of an extended code); ``OTHER`` for an
        error that carries no code.

    Examples:
        >>> fault_of(sqlite3.OperationalError("no code"))
        <StoreFault.OTHER: 'other'>
    """
    code = getattr(error, "sqlite_errorcode", None)
    if not isinstance(code, int):
        return StoreFault.OTHER
    return _FAULTS.get(code & 0xFF, StoreFault.OTHER)


@contextmanager
def _translated() -> Generator[None]:
    """Raise every ``sqlite3`` refusal in the block as :class:`WifiStoreError` naming its fault.

    Raises:
        WifiStoreError: SQLite refused; its ``__cause__`` is SQLite's error.
        sqlite3.ProgrammingError: The connection was misused (closed, another thread): a bug that
            no warning counter should absorb, so it is not translated.
    """
    try:
        yield
    except sqlite3.ProgrammingError:
        raise
    except sqlite3.Error as error:
        raise WifiStoreError(exception_text(error), fault=fault_of(error)) from error


def require_sqlite(version_info: tuple[int, int, int]) -> None:
    """Refuse an SQLite library older than :data:`SQLITE_FLOOR`.

    Args:
        version_info: The linked library's version, as ``sqlite3.sqlite_version_info`` gives it.

    Raises:
        SqliteTooOldError: The library is older than the floor.

    Examples:
        >>> require_sqlite((3, 30, 0))
        >>> require_sqlite((3, 29, 9))
        Traceback (most recent call last):
        ...
        soundtouch_watchdog.domain.errors.SqliteTooOldError: SQLite 3.29.9 is linked, but ...
    """
    if version_info < SQLITE_FLOOR:
        raise SqliteTooOldError(version_info, floor=SQLITE_FLOOR)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundWritten:
    """What one round's write stored.

    Attributes:
        inserted: The samples stored.
        ignored: The samples whose speaker and minute were stored already (a clock stepped back):
            the row measured first is kept.
    """

    inserted: int
    ignored: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredWifiSet:
    """The Wi-Fi speakers the set holds, as the sampler probes them.

    Attributes:
        speakers: The rows marked Wi-Fi whose address and interface parse, by device id.
        skipped: The rows marked Wi-Fi that do not parse (a file changed by hand); the caller
            warns about them, at the rate it chooses.
    """

    speakers: tuple[WifiSpeaker, ...]
    skipped: int


def _epoch_now() -> int:
    return int(time.time())


@contextmanager
def _immediate(connection: sqlite3.Connection) -> Generator[None]:
    """Run the block in one ``BEGIN IMMEDIATE`` transaction: commit after it, roll back if it raises."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        # A failed COMMIT (a full disk) can leave the transaction open; a busy one always does.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _stored_version(connection: sqlite3.Connection) -> int:
    """Read the file's schema version: 0 for a file no migration has run on."""
    present = connection.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()[0]
    if not present:
        return 0
    version = connection.execute("SELECT max(version) FROM schema_version").fetchone()[0]
    return int(version) if version is not None else 0


def _auto_vacuum(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA auto_vacuum").fetchone()[0])


def _make_incremental(connection: sqlite3.Connection) -> None:
    """Turn on incremental auto-vacuum on a file that has no table yet.

    The pragma applies only while the file has no page 1. A file left between its first
    ``journal_mode`` write and its first table already has one: there only ``VACUUM`` applies the
    setting, and on a file with no table it costs nothing. The pragma is set only when it differs,
    since setting it on such a file writes, and so waits for a lock another writer may hold.
    """
    if _auto_vacuum(connection) == _INCREMENTAL:
        return
    connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
    if _auto_vacuum(connection) != _INCREMENTAL:
        connection.execute("VACUUM")


def _migrate(connection: sqlite3.Connection, *, stored: int, now: Callable[[], int]) -> None:
    """Run every migration above ``stored``, each in its own transaction with its version row.

    The version is read again inside the transaction: two processes opening a new file at once
    both read 0 before either migrates, and the second must then find the work done.
    """
    for version, script in MIGRATIONS:
        if version <= stored:
            continue
        with _immediate(connection):
            if _stored_version(connection) >= version:
                continue
            # With autocommit=True, executescript issues no COMMIT of its own: the script stays
            # inside this transaction.
            connection.executescript(script)
            connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, ?)", (version, now()))


def _create_private(path: Path) -> None:
    """Create ``path`` empty and 0600 unless it exists, before SQLite opens it.

    SQLite would create it 0644 less the umask; made here first, the file is 0600, and SQLite gives
    the ``-wal`` and ``-shm`` files it makes later the main file's mode.
    """
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, _PRIVATE_FILE)
    except FileExistsError:
        return
    os.close(descriptor)


def _prepare_writer(connection: sqlite3.Connection, path: Path, *, now: Callable[[], int]) -> None:
    """Refuse a newer file before writing anything, then set the pragmas and migrate."""
    stored = _stored_version(connection)
    if stored > _NEWEST:
        raise DatabaseNewerError(path, stored=stored, known=_NEWEST)
    if stored == 0:
        _make_incremental(connection)
    for pragma in _WRITER_PRAGMAS:
        connection.execute(pragma)
    _migrate(connection, stored=stored, now=now)


def _prepare_reader(connection: sqlite3.Connection, path: Path) -> None:
    """Cap the page cache and refuse any schema version but the newest known."""
    connection.execute("PRAGMA cache_size=-2000")
    stored = _stored_version(connection)
    if stored == _NEWEST:
        return
    if stored < _NEWEST:
        raise DatabaseOlderError(path, stored=stored, known=_NEWEST)
    raise DatabaseNewerError(path, stored=stored, known=_NEWEST)


def _prepare(connection: sqlite3.Connection, path: Path, *, read_only: bool, now: Callable[[], int]) -> None:
    """Prepare a reader or a writer, as ``read_only`` says."""
    if read_only:
        _prepare_reader(connection, path)
    else:
        _prepare_writer(connection, path, now=now)


def _connect(path: Path, *, read_only: bool, timeout_s: float) -> sqlite3.Connection:
    """Open one connection; ``timeout_s`` is the busy timeout every lock wait is bounded by."""
    if not read_only:
        _create_private(path)
        return sqlite3.connect(path, timeout=timeout_s, autocommit=True)
    if not path.exists():
        raise DatabaseMissingError(path)
    # as_uri() percent-encodes the path, so a '?' or '#' in a directory name stays part of it.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", timeout=timeout_s, uri=True, autocommit=True)


def _row(sample: Sample) -> tuple[object, ...]:
    return tuple(getattr(sample, name) for name in _SAMPLE_FIELDS)


def _parsed_speaker(row: tuple[object, ...]) -> WifiSpeaker | None:
    """Build a probed speaker from a set row, or None when its address or interface does not parse."""
    device_id, name, ip, interface = row
    if not (isinstance(device_id, str) and isinstance(name, str) and isinstance(ip, str)):
        return None
    if not isinstance(interface, str):
        return None
    try:
        return WifiSpeaker(device_id=device_id, name=name, address=SpeakerAddress(ip), interface=Interface(interface))
    except ValueError:
        return None


def _interface_name(entry: WifiSetEntry) -> str:
    if entry.interface is None:
        msg = f"the Wi-Fi set entry of {entry.device_id} is Wi-Fi but carries no interface"
        raise ValueError(msg)
    return entry.interface.name


def _record_entry(connection: sqlite3.Connection, entry: WifiSetEntry, *, read_at: int) -> None:
    """Write one speaker's line of the set, as its state says."""
    match entry.state:
        case NetworkState.WIFI:
            connection.execute(
                _UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, _interface_name(entry), 1, read_at)
            )
        case NetworkState.WIRED:
            connection.execute(_UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, None, 0, read_at))
        case NetworkState.UNANSWERED:
            # Keeps the Wi-Fi status and its read time from the last good read; refreshes a row only.
            connection.execute(_REFRESH_ADDRESS, (entry.name, entry.ip, entry.device_id))
        case NetworkState.UNCLEAR:
            pass


class WatchdogDb:
    """One connection to the watchdog's database; a thread opens its own.

    Use it as a context manager, or call :meth:`close`.
    """

    __slots__ = ("_connection",)

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Wrap an open connection; :meth:`open` is the way to get one."""
        self._connection = connection

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        read_only: bool = False,
        busy_timeout_ms: int = 5000,
        now: Callable[[], int] = _epoch_now,
    ) -> Self:
        """Open the database, creating and migrating it unless ``read_only``.

        Args:
            path: The database file.
            read_only: Open for reading only: nothing is created or migrated.
            busy_timeout_ms: How long a statement waits for a lock another connection holds.
            now: The clock a migration stamps its ``applied_at`` with, epoch seconds.

        Returns:
            The open database.

        Raises:
            SqliteTooOldError: The linked SQLite is older than :data:`SQLITE_FLOOR`.
            DatabaseNewerError: The file's schema is newer than this release knows; it is left untouched.
            DatabaseMissingError: ``read_only`` and the file does not exist.
            DatabaseOlderError: ``read_only`` and the file is not migrated to the newest version yet.
            WifiStoreError: SQLite refused (a lock held past the timeout: ``BUSY``; a damaged file or
                one that is no database: ``DAMAGED``), so the caller never needs ``sqlite3``.
        """
        require_sqlite(sqlite3.sqlite_version_info)
        with _translated():
            connection = _connect(path, read_only=read_only, timeout_s=busy_timeout_ms / 1000)
            try:
                _prepare(connection, path, read_only=read_only, now=now)
            except BaseException:
                connection.close()
                raise
        return cls(connection)

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()

    def __enter__(self) -> Self:
        """Return the open database."""
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Close the connection."""
        self.close()

    def write_round(self, samples: Sequence[Sample]) -> RoundWritten:
        """Store one round in one transaction; a minute already stored keeps its first row.

        Args:
            samples: The round's samples.

        Returns:
            How many were stored and how many collided with a stored speaker and minute.

        Raises:
            WifiStoreError: The write was refused (busy past the timeout, a full disk, damage);
                nothing of the round is stored.
        """
        inserted = 0
        with _translated(), _immediate(self._connection):
            for sample in samples:
                inserted += self._connection.execute(_INSERT_SAMPLE, _row(sample)).rowcount
        return RoundWritten(inserted=inserted, ignored=len(samples) - inserted)

    def prune(self, device_id: str, *, before: int) -> int:
        """Delete one speaker's samples older than ``before`` (served by the primary key).

        Args:
            device_id: The speaker.
            before: The first minute kept, epoch seconds.

        Returns:
            The rows deleted.

        Raises:
            WifiStoreError: The delete was refused; nothing is deleted.
        """
        deleting = "DELETE FROM sample WHERE device_id = ? AND ts < ?"
        with _translated():
            return self._connection.execute(deleting, (device_id, before)).rowcount

    def vacuum(self) -> None:
        """Return the free pages of earlier deletes to the file system.

        Raises:
            WifiStoreError: The vacuum was refused (it takes the write lock, so busy as a write is).
        """
        # Each step of the pragma frees one page: fetchall() runs it to the end.
        with _translated():
            self._connection.execute("PRAGMA incremental_vacuum").fetchall()

    def device_ids(self) -> tuple[str, ...]:
        """List the speakers that have samples, for retention.

        Returns:
            The distinct device ids, sorted.

        Raises:
            WifiStoreError: The read was refused.
        """
        with _translated():
            rows = self._connection.execute("SELECT DISTINCT device_id FROM sample ORDER BY device_id")
            return tuple(str(row[0]) for row in rows)

    def wifi_speakers(self) -> StoredWifiSet:
        """Read the speakers the set marks Wi-Fi, parsed through the domain's address and interface.

        Returns:
            The speakers, and how many rows were skipped because they do not parse.

        Raises:
            WifiStoreError: The read was refused.
        """
        with _translated():
            parsed = [_parsed_speaker(tuple(row)) for row in self._connection.execute(_SELECT_WIFI)]
        speakers = tuple(speaker for speaker in parsed if speaker is not None)
        return StoredWifiSet(speakers=speakers, skipped=len(parsed) - len(speakers))

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Write a site pass's view of the set in one transaction.

        ``WIFI`` stores the speaker as Wi-Fi with its interface, ``WIRED`` as not Wi-Fi; both stamp
        ``read_at``. ``UNANSWERED`` refreshes the name and address of a speaker the set holds and
        keeps the rest; ``UNCLEAR`` changes nothing.

        Args:
            entries: One entry per speaker the pass read.
            read_at: The pass's time, epoch seconds.

        Raises:
            ValueError: A ``WIFI`` entry carries no interface; nothing of the set is written.
            WifiStoreError: The write was refused; nothing of the set is written.
        """
        with _translated(), _immediate(self._connection):
            for entry in entries:
                _record_entry(self._connection, entry, read_at=read_at)
```

Patch `src/soundtouch_watchdog/application/ports.py`, `src/soundtouch_watchdog/domain/errors.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index e0e5228..79d4dbb 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -24,6 +24,7 @@ if TYPE_CHECKING:
     from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
     from ..adapters.email.sender import EmailConfig
     from ..adapters.speaker.ssh import SpeakerShell
+    from ..adapters.store.sqlite import RoundWritten, StoredWifiSet
     from ..domain.clock_repair import ClockReading, ClockSetAttempt
     from ..domain.digest import Message
     from ..domain.enums import DeployTarget, OutputFormat
@@ -31,6 +32,7 @@ if TYPE_CHECKING:
     from ..domain.readings import BmxService, DeviceListing, DeviceRef, SpeakerReading, StoredRow, StreamProbe
     from ..domain.repair_types import AdoptAttempt, RepairWrite
     from ..domain.wedge_repair import PressAttempt
+    from ..domain.wifi import Sample, WifiSetEntry
     from .accept import AcceptOutcome, AcceptRequest
     from .install_ports import InstallPorts
     from .release_speaker import ReleaseOutcome, ReleaseRequest
@@ -552,6 +554,35 @@ class LoadWatchdogSettings(Protocol):
     def __call__(self, config_dict: Mapping[str, Any]) -> WatchdogSettings: ...
 
 
+class SampleSink(Protocol):
+    """Where the sampler writes its rounds, and prunes them by retention.
+
+    Each method is its own transaction; a refused one raises
+    :class:`~soundtouch_watchdog.domain.errors.WifiStoreError` naming its fault (busy, full,
+    damaged, other) and leaves nothing half-written.
+    """
+
+    def write_round(self, samples: Sequence[Sample]) -> RoundWritten: ...
+
+    def prune(self, device_id: str, *, before: int) -> int: ...
+
+    def vacuum(self) -> None: ...
+
+    def device_ids(self) -> tuple[str, ...]: ...
+
+
+class WifiSetStore(Protocol):
+    """The set of Wi-Fi speakers: written by a site pass, read by the sampler every round.
+
+    A refused read or write raises :class:`~soundtouch_watchdog.domain.errors.WifiStoreError`
+    naming its fault (busy, full, damaged, other); a refused write leaves the set as it was.
+    """
+
+    def wifi_speakers(self) -> StoredWifiSet: ...
+
+    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None: ...
+
+
 __all__ = [
     "BuildServeLoop",
     "Clock",
@@ -583,6 +614,7 @@ __all__ = [
     "RunReleaseSpeaker",
     "RunRepair",
     "RunRepairReset",
+    "SampleSink",
     "SendEmail",
     "SendNotification",
     "ServiceReader",
@@ -591,4 +623,5 @@ __all__ = [
     "StreamProber",
     "Which",
     "WhoRuns",
+    "WifiSetStore",
 ]
diff --git a/src/soundtouch_watchdog/domain/errors.py b/src/soundtouch_watchdog/domain/errors.py
index b1c51b3..7d4dc3e 100644
--- a/src/soundtouch_watchdog/domain/errors.py
+++ b/src/soundtouch_watchdog/domain/errors.py
@@ -487,13 +487,151 @@ class StateLockNotHeldError(RuntimeError):
     """
 
 
+def _dotted(version: tuple[int, ...]) -> str:
+    return ".".join(str(part) for part in version)
+
+
+class SqliteTooOldError(Exception):
+    """The SQLite library this Python links is older than the oldest the Wi-Fi store runs on.
+
+    The report's queries use window functions and ``FILTER``, which SQLite 3.30 brought.
+
+    Attributes:
+        found: The linked library's version.
+        floor: The oldest version the store runs on.
+
+    Example:
+        >>> str(SqliteTooOldError((3, 29, 9), floor=(3, 30, 0)))
+        'SQLite 3.29.9 is linked, but the Wi-Fi store needs SQLite 3.30.0 or newer (window functions, FILTER)'
+    """
+
+    def __init__(self, found: tuple[int, int, int], *, floor: tuple[int, int, int]) -> None:
+        """Name both versions in the message."""
+        super().__init__(
+            f"SQLite {_dotted(found)} is linked, but the Wi-Fi store needs SQLite {_dotted(floor)} or newer "
+            "(window functions, FILTER)"
+        )
+        self.found = found
+        self.floor = floor
+
+
+class DatabaseMissingError(Exception):
+    """The watchdog's database does not exist, and this command may not create it.
+
+    Only ``serve`` creates it, once sampling runs; a reader (the ``wifi report`` command) refuses.
+
+    Attributes:
+        path: The database file that was looked for.
+
+    Example:
+        >>> from pathlib import Path
+        >>> DatabaseMissingError(Path("/var/lib/w/watchdog.sqlite")).path.name
+        'watchdog.sqlite'
+    """
+
+    def __init__(self, path: Path) -> None:
+        """Name the missing file in the message."""
+        super().__init__(f"no database at {path}: only `serve` creates it, once Wi-Fi sampling runs")
+        self.path = path
+
+
+class DatabaseNewerError(Exception):
+    """The database's schema is newer than this release knows (a downgrade), so it is left untouched.
+
+    Attributes:
+        path: The database file.
+        stored: The schema version the file holds.
+        known: The newest schema version this release knows.
+
+    Example:
+        >>> from pathlib import Path
+        >>> str(DatabaseNewerError(Path("/s/watchdog.sqlite"), stored=2, known=1))
+        'the database /s/watchdog.sqlite is at schema version 2, newer than 1, the newest this release knows: ...'
+    """
+
+    def __init__(self, path: Path, *, stored: int, known: int) -> None:
+        """Name the file and both versions in the message."""
+        super().__init__(
+            f"the database {path} is at schema version {stored}, newer than {known}, the newest this release knows: "
+            "it is left untouched and Wi-Fi sampling stays off (a newer release wrote it)"
+        )
+        self.path = path
+        self.stored = stored
+        self.known = known
+
+
+class DatabaseOlderError(Exception):
+    """A reader found the database at an older schema than this release knows; only ``serve`` migrates it.
+
+    Attributes:
+        path: The database file.
+        stored: The schema version the file holds (0 for a file no migration has run on).
+        known: The schema version this release reads.
+
+    Example:
+        >>> from pathlib import Path
+        >>> DatabaseOlderError(Path("/s/watchdog.sqlite"), stored=0, known=1).stored
+        0
+    """
+
+    def __init__(self, path: Path, *, stored: int, known: int) -> None:
+        """Name the file and both versions in the message."""
+        super().__init__(
+            f"the database {path} is at schema version {stored}, older than {known}: "
+            "`serve` migrates it on its next start, a reader never does"
+        )
+        self.path = path
+        self.stored = stored
+        self.known = known
+
+
+class StoreFault(StrEnum):
+    """What kind of fault the watchdog's database reported, as the sampler counts its warnings."""
+
+    #: The lock was not free within the busy timeout (``SQLITE_BUSY``, ``SQLITE_LOCKED``).
+    BUSY = "busy"
+    #: The disk (or a quota) is full (``SQLITE_FULL``).
+    FULL = "full"
+    #: The file is damaged or is no database (``SQLITE_CORRUPT``, ``SQLITE_NOTADB``).
+    DAMAGED = "damaged"
+    #: Anything else.
+    OTHER = "other"
+
+
+class WifiStoreError(Exception):
+    """The watchdog's database refused an open, a read or a write; :attr:`fault` names what kind.
+
+    The store raises it for every refusal SQLite reports, with SQLite's own error as its
+    ``__cause__``, so a caller tells a busy database from a full disk from a damaged file without
+    importing ``sqlite3``. The message carries SQLite's words, never a sample's data.
+
+    Attributes:
+        fault: What kind of fault it is.
+        detail: The database's own message.
+
+    Example:
+        >>> str(WifiStoreError("database is locked", fault=StoreFault.BUSY))
+        'the Wi-Fi store refused (busy): database is locked'
+    """
+
+    def __init__(self, detail: str, *, fault: StoreFault) -> None:
+        """Name the fault and the database's own message in the message."""
+        super().__init__(f"the Wi-Fi store refused ({fault}): {detail}")
+        self.fault = fault
+        self.detail = detail
+
+
 __all__ = [
     "ConfigurationError",
+    "DatabaseMissingError",
+    "DatabaseNewerError",
+    "DatabaseOlderError",
     "DeliveryError",
     "InvalidRecipientError",
     "ServeAlreadyRunsError",
     "ServiceAuthRequiredError",
     "ServiceUnavailableError",
+    "SqliteTooOldError",
     "StartMessageUndeliveredError",
     "StateFileCorruptError",
     "StateFileForeignOwnerError",
@@ -504,4 +642,6 @@ __all__ = [
     "StateLockTimeoutError",
     "StateLockWaitStoppedError",
     "StateUnreadableReason",
+    "StoreFault",
+    "WifiStoreError",
 ]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_store_sqlite.py -q -p no:cacheprovider`

Expected: `49 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t8.json`:

```json
{
 "tests": [
  "tests/test_store_sqlite.py"
 ],
 "arms": [
  {
   "label": "reader-autocommit-false",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "uri=True, autocommit=True)",
   "new": "uri=True, autocommit=False)"
  },
  {
   "label": "no-0600",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "        _create_private(path)\n        return sqlite3.connect",
   "new": "        return sqlite3.connect"
  },
  {
   "label": "begin-deferred",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "connection.execute(\"BEGIN IMMEDIATE\")",
   "new": "connection.execute(\"BEGIN\")"
  },
  {
   "label": "replace-not-ignore",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "INSERT OR IGNORE INTO sample",
   "new": "INSERT OR REPLACE INTO sample"
  },
  {
   "label": "newer-version-migrates",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    if stored > _NEWEST:\n        raise DatabaseNewerError(path, stored=stored, known=_NEWEST)\n    if stored == 0:",
   "new": "    if stored == 0:"
  },
  {
   "label": "unanswered-inserts",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "connection.execute(_REFRESH_ADDRESS, (entry.name, entry.ip, entry.device_id))",
   "new": "connection.execute(_UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, None, 0, read_at))"
  },
  {
   "label": "unanswered-moves-read-at",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "SET name = ?, ip = ? WHERE",
   "new": "SET name = ?, ip = ?, read_at = read_at + 1 WHERE"
  },
  {
   "label": "prune-all-devices",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "WHERE device_id = ? AND ts < ?",
   "new": "WHERE ? IS NOT NULL AND ts < ?"
  },
  {
   "label": "floor-off-by-one",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "version_info < SQLITE_FLOOR",
   "new": "version_info <= SQLITE_FLOOR"
  },
  {
   "label": "new-file-not-incremental",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    connection.execute(\"PRAGMA auto_vacuum=INCREMENTAL\")\n",
   "new": ""
  },
  {
   "label": "no-vacuum-for-wal-v0",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "connection.execute(\"VACUUM\")",
   "new": "pass"
  },
  {
   "label": "fault-code-unmasked",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "code & 0xFF",
   "new": "code"
  },
  {
   "label": "busy-timeout-unset",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "timeout_s=busy_timeout_ms / 1000",
   "new": "timeout_s=0"
  },
  {
   "label": "incremental-vacuum-one-step",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "\"PRAGMA incremental_vacuum\").fetchall()",
   "new": "\"PRAGMA incremental_vacuum\")"
  },
  {
   "label": "wifi-without-interface-stored",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "_interface_name(entry), 1, read_at",
   "new": "None, 1, read_at"
  },
  {
   "label": "tampered-not-counted",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "skipped=len(parsed) - len(speakers)",
   "new": "skipped=0"
  },
  {
   "label": "migration-version-not-reread",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "            if _stored_version(connection) >= version:\n                continue\n",
   "new": ""
  },
  {
   "label": "reader-missing-not-refused",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    if not path.exists():\n        raise DatabaseMissingError(path)\n",
   "new": ""
  },
  {
   "label": "write-round-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated(), _immediate(self._connection):\n            for sample in samples:",
   "new": "with _immediate(self._connection):\n            for sample in samples:"
  },
  {
   "label": "prune-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated():\n            return self._connection.execute(deleting",
   "new": "if True:\n            return self._connection.execute(deleting"
  },
  {
   "label": "vacuum-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated():\n            self._connection.execute(\"PRAGMA incremental_vacuum\")",
   "new": "if True:\n            self._connection.execute(\"PRAGMA incremental_vacuum\")"
  },
  {
   "label": "device-ids-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated():\n            rows = ",
   "new": "if True:\n            rows = "
  },
  {
   "label": "wifi-speakers-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated():\n            parsed = ",
   "new": "if True:\n            parsed = "
  },
  {
   "label": "record-set-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "with _translated(), _immediate(self._connection):\n            for entry in entries:",
   "new": "with _immediate(self._connection):\n            for entry in entries:"
  },
  {
   "label": "open-untranslated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "        with _translated():\n            connection = _connect(",
   "new": "        if True:\n            connection = _connect("
  },
  {
   "label": "notadb-other",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "sqlite3.SQLITE_NOTADB: StoreFault.DAMAGED,",
   "new": "sqlite3.SQLITE_NOTADB: StoreFault.OTHER,"
  },
  {
   "label": "programming-error-translated",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    except sqlite3.ProgrammingError:\n        raise\n",
   "new": ""
  },
  {
   "label": "fault-hardcoded",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "raise WifiStoreError(exception_text(error), fault=fault_of(error)) from error",
   "new": "raise WifiStoreError(exception_text(error), fault=StoreFault.OTHER) from error"
  },
  {
   "label": "cause-dropped",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "raise WifiStoreError(exception_text(error), fault=fault_of(error)) from error",
   "new": "raise WifiStoreError(exception_text(error), fault=fault_of(error)) from None"
  },
  {
   "label": "message-without-detail",
   "file": "src/soundtouch_watchdog/domain/errors.py",
   "old": "f\"the Wi-Fi store refused ({fault}): {detail}\"",
   "new": "f\"the Wi-Fi store refused ({fault})\""
  },
  {
   "label": "journal-limit-unset",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    f\"PRAGMA journal_size_limit={WAL_SIZE_LIMIT}\",\n",
   "new": ""
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t8.json" --timeout 300 --log-dir "$SCR/arms-t8"`

Expected: `baseline: GREEN`, 31 `KILLED` lines (`reader-autocommit-false`, `no-0600`, `begin-deferred`, `replace-not-ignore`, `newer-version-migrates`, `unanswered-inserts`, `unanswered-moves-read-at`, `prune-all-devices`, `floor-off-by-one`, `new-file-not-incremental`, `no-vacuum-for-wal-v0`, `fault-code-unmasked`, `busy-timeout-unset`, `incremental-vacuum-one-step`, `wifi-without-interface-stored`, `tampered-not-counted`, `migration-version-not-reread`, `reader-missing-not-refused`, `write-round-untranslated`, `prune-untranslated`, `vacuum-untranslated`, `device-ids-untranslated`, `wifi-speakers-untranslated`, `record-set-untranslated`, `open-untranslated`, `notadb-other`, `programming-error-translated`, `fault-hardcoded`, `cause-dropped`, `message-without-detail`, `journal-limit-unset`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t8.txt` holding this message:

```text
feat(wifi): the watchdog's SQLite store: open, migrations, the round write, retention, the Wi-Fi set (31 Task 8)

adapters/store/sqlite.py keeps watchdog.sqlite, schema v1 as design 7.2. WatchdogDb.open refuses
an SQLite older than 3.30 (SqliteTooOldError) and a file at a newer schema, which it leaves
untouched (DatabaseNewerError); it creates the file 0600 before SQLite opens it, so its -wal and
-shm are 0600 too, sets the design's pragmas (auto_vacuum=INCREMENTAL on a file with no table yet,
by VACUUM where page 1 already exists) and runs each migration in its own BEGIN IMMEDIATE,
reading the version again inside it so two first opens migrate once. A read-only open refuses a
missing file (DatabaseMissingError) and any version but the newest (DatabaseOlderError /
DatabaseNewerError). Every connection runs with autocommit=True, so a reader never keeps a stale
snapshot.

write_round stores one round in one BEGIN IMMEDIATE transaction with INSERT OR IGNORE and says
how many rows a stepped-back clock left out; prune and vacuum are apart (incremental_vacuum is
read to its end: one step frees one page). wifi_speakers parses address and interface through
the domain types and counts, rather than logs, a row that does not parse; record_wifi_set
upserts Wi-Fi and wired speakers, refreshes only the name and address of an unanswered one that
the set holds, and refuses a Wi-Fi entry without an interface. Every method serve calls, and the
open, raise WifiStoreError (domain/errors.py) with a StoreFault (BUSY, FULL, DAMAGED, OTHER)
that fault_of reads from SQLite's primary result code, SQLite's error kept as __cause__: the
sampler and the site pass are application code and may import neither sqlite3 nor the adapter.
A misuse of a connection (after close, from another thread) stays sqlite3.ProgrammingError.
Ports SampleSink and WifiSetStore in application/ports.py; the errors sit in domain/errors.py
beside the state file's.

Every writer connection sets PRAGMA journal_size_limit to WAL_SIZE_LIMIT (4 MiB, one
default autocheckpoint of 1000 4-KiB pages): serve keeps the sampler's connection open for
weeks, and without a limit the -wal stays at its high-water mark after a checkpoint. A test
grows the -wal past 10 MiB through another connection and requires the next write through
the store to cut it back, on a fresh file and on a reopened one (the limit is per
connection, never stored).
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t8.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 9: M2 one Wi-Fi probe of one speaker: TCP to its port, then one ssh iw call, as one sample

**Files:**
- Create: `src/soundtouch_watchdog/adapters/speaker/wifi_probe.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Test (new): `tests/test_wifi_probe.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 5's `SpeakerShell.run` and `ShellResult.waited_for_first_contact`; Task 7's `probe_command`, `classify`, `got_in`, `build_sample`, `ProbeResult`, `Interface`; Task 6's `tcp_timeout_s` and `ssh_timeout_s`.
- Produces (read off the built commit):
  - `adapters/speaker/wifi_probe.py`: `WifiProbe(speaker_shell: SpeakerShell, *, tcp_timeout_s: float, ssh_timeout_s: float, port: int=SPEAKER_PORT, monotonic: Callable[[], float]=time.monotonic) with .probe(speaker: WifiSpeaker, *, ts: int) -> Sample`
  - `application/ports.py`: `WifiProber with .probe(speaker: WifiSpeaker, *, ts: int) -> Sample`

**Out of scope** - do NOT touch, though they look related:
- The sampler's warnings and caps (Task 12).
- Retrying a probe: a failed minute is a measurement, not an error.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- the stored `error` would have to be built from stdout or the shell's `detail`.

- [ ] **Step 1: Write the failing tests**

A real listening socket and a closed port on 127.0.0.1, a TEST-NET address for the connect bound, stand-in `ssh` and `ssh-keygen` programs; the probe's monotonic clock is injected.

Create `tests/test_wifi_probe.py`:

```python
"""One Wi-Fi probe of one speaker: a TCP connect to its port, then one ssh ``iw`` call, as one sample.

Everything the probe meets is real: a listening socket and a closed port on 127.0.0.1, and
``#!/bin/sh`` stand-ins named ``ssh`` and ``ssh-keygen`` in one ``tmp_path``, run by the speaker
shell's own runner. The stand-in ``ssh-keygen`` exits 0, so every address reads as known and no
first-contact lock is taken, except in the two tests of two first contacts on one shell. One test
steps the probe's clock from inside the shell's runner, the seam the shell offers for it, so the
probe's wall time is exact rather than measured.
"""

from __future__ import annotations

import shlex
import socket
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.serve import SteppedMonotonic
from soundtouch_watchdog.adapters.process import NO_ENV_OVERRIDES, TimedCommandRunner, run_bounded
from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
from soundtouch_watchdog.adapters.speaker.wifi_probe import WifiProbe
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import STATION_MARKER, Interface, SshOutcome, WifiSpeaker

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from soundtouch_watchdog.application.install_ports import CommandResult
    from soundtouch_watchdog.application.ports import WifiProber
    from soundtouch_watchdog.domain.wifi import Sample

pytestmark = pytest.mark.os_linux

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8").rstrip("\n") + "\n"
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
#: The host-key-changed stderr, as OpenSSH prints it.
KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key verification failed.\n"
)
LOOPBACK = SpeakerAddress("127.0.0.1")
#: A TEST-NET-1 address: no host answers there, so a connect waits out its bound (or fails at once).
NOWHERE = SpeakerAddress("192.0.2.1")
TS = 1_765_000_020


def _speaker(address: SpeakerAddress = LOOPBACK) -> WifiSpeaker:
    return WifiSpeaker(device_id="F0F0000000A1", name="Speaker 1", address=address, interface=Interface("wlan0"))


@pytest.fixture
def listening() -> Iterator[int]:
    """A port on 127.0.0.1 that takes a TCP connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        yield int(server.getsockname()[1])


@pytest.fixture
def closed() -> int:
    """A port on 127.0.0.1 that was just free: a connect to it is refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _program(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _ssh(tmp_path: Path, body: str) -> SshSettings:
    # The keygen beside the ssh says every address is in known_hosts: no first-contact lock.
    _program(tmp_path / "ssh", body)
    _program(tmp_path / "ssh-keygen", "exit 0")
    return SshSettings(binary=str(tmp_path / "ssh"))


def _prints(tmp_path: Path, stdout: str, *, code: int = 0, stderr: str = "") -> SshSettings:
    # The output is cat from files: the stand-in prints it byte for byte, whatever it holds.
    (tmp_path / "stdout.txt").write_text(stdout, encoding="utf-8")
    (tmp_path / "stderr.txt").write_text(stderr, encoding="utf-8")
    out, err = shlex.quote(str(tmp_path / "stdout.txt")), shlex.quote(str(tmp_path / "stderr.txt"))
    return _ssh(tmp_path, f"cat {out}\ncat {err} >&2\nexit {code}")


def _probe(
    tmp_path: Path,
    ssh: SshSettings,
    *,
    port: int,
    speaker: WifiSpeaker | None = None,
    tcp_timeout_s: float = 3.0,
    ssh_timeout_s: float = 10.0,
) -> Sample:
    probe = WifiProbe(
        SpeakerShell(ssh, state_dir=tmp_path), tcp_timeout_s=tcp_timeout_s, ssh_timeout_s=ssh_timeout_s, port=port
    )
    return probe.probe(speaker or _speaker(), ts=TS)


def test_a_probe_that_got_in_reads_every_link_and_station_field(tmp_path: Path, listening: int) -> None:
    sample = _probe(tmp_path, _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}"), port=listening)
    assert (sample.device_id, sample.ts, sample.name, sample.ip) == ("F0F0000000A1", TS, "Speaker 1", "127.0.0.1")
    assert (sample.reachable, sample.ssh_outcome, sample.error) == (True, SshOutcome.OK, None)
    assert (sample.connected, sample.bssid, sample.ssid, sample.freq_mhz) == (
        True,
        "f0:f0:00:00:00:01",
        "Example-SSID",
        5520,
    )
    # Signal and bitrate are the station dump's, which wins over the link view's -19 and 150.0.
    assert (sample.signal_dbm, sample.signal_avg_dbm, sample.tx_bitrate_mbit, sample.rx_bitrate_mbit) == (
        -21,
        -24,
        135.0,
        65.0,
    )
    assert (sample.tx_retries, sample.tx_failed, sample.tx_packets, sample.rx_packets, sample.inactive_ms) == (
        3,
        2,
        6507,
        20620,
        10,
    )
    assert sample.took_ms >= 0


def test_ssh_still_runs_when_the_port_is_closed_and_the_minute_is_slow(tmp_path: Path, closed: int) -> None:
    # Slow is ssh in while port 8090 did not answer: the TCP result must not decide whether ssh runs.
    sample = _probe(tmp_path, _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}"), port=closed)
    assert (sample.reachable, sample.ssh_outcome, sample.ssid, sample.tx_failed) == (
        False,
        SshOutcome.OK,
        "Example-SSID",
        2,
    )


@pytest.mark.parametrize(
    ("stdout", "outcome"),
    [
        # In, then the remote iw failed with the number ssh uses for itself: the link is unknown (D-5).
        (f"{STATION_MARKER}\n", SshOutcome.UNUSABLE),
        # Never in: the link is in doubt.
        ("", SshOutcome.LOST),
    ],
)
def test_exit_255_is_lost_only_when_ssh_never_got_in(
    tmp_path: Path, listening: int, stdout: str, outcome: SshOutcome
) -> None:
    refused = "ssh: connect to host 127.0.0.1 port 22: Connection refused"
    sample = _probe(tmp_path, _prints(tmp_path, stdout, code=255, stderr=f"{refused}\n"), port=listening)
    assert (sample.ssh_outcome, sample.error, sample.reachable) == (outcome, refused, True)
    assert (sample.connected, sample.bssid, sample.tx_failed) == (None, None, None)


def test_the_stored_error_never_holds_what_the_speaker_printed_on_stdout(tmp_path: Path, listening: int) -> None:
    stdout = "Connected to f0:f0:00:00:00:01 (on wlan0)\n\tSSID: Example-SSID\n"
    sample = _probe(tmp_path, _prints(tmp_path, stdout, code=1), port=listening)
    assert sample.ssh_outcome is SshOutcome.UNUSABLE
    assert "Example-SSID" not in (sample.error or "")
    assert "f0:f0" not in (sample.error or "")
    assert sample.error == ""


@pytest.mark.parametrize("port_open", [True, False])
def test_a_changed_host_key_is_hostkey_and_the_port_is_still_measured(
    tmp_path: Path, listening: int, closed: int, *, port_open: bool
) -> None:
    ssh = _prints(tmp_path, "", code=255, stderr=KEY_CHANGED)
    sample = _probe(tmp_path, ssh, port=listening if port_open else closed)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.HOSTKEY, port_open)
    assert (sample.error or "").endswith("@ Host key verification failed.")


def test_a_stalled_ssh_is_lost_at_its_bound(tmp_path: Path, listening: int) -> None:
    started = time.monotonic()
    sample = _probe(tmp_path, _ssh(tmp_path, "exec sleep 60"), port=listening, tcp_timeout_s=1.0, ssh_timeout_s=1.0)
    elapsed = time.monotonic() - started
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.LOST, True)
    # The whole probe: a connect that answered at once plus the ssh bound, with room for the stand-ins.
    assert elapsed < 1.0 + 1.0 + 1.0
    # The probe's wall time takes in the ssh call, which ran its whole second.
    assert sample.took_ms >= 900


#: A second loopback address, so two speakers are two addresses for the first-contact lock.
LOOPBACK_2 = SpeakerAddress("127.0.0.2")


def _started(log: Path, line: str) -> None:
    for _ in range(100):
        if log.exists() and line in log.read_text(encoding="utf-8").splitlines():
            return
        time.sleep(0.05)


def _second_while_first_holds(
    tmp_path: Path, listening: int, *, second_timeout_s: float
) -> tuple[Sample, Sample, float, list[str]]:
    # Both speakers are unknown to known_hosts, so each first contact takes the process-wide lock on
    # the ONE shell both probes share. A's login stalls 2 s, then prints a link; B's never answers.
    log = tmp_path / "ssh.log"
    (tmp_path / "stdout.txt").write_text(f"{LINK}{STATION_MARKER}\n{STATION}", encoding="utf-8")
    _program(
        tmp_path / "ssh",
        'for word in "$@"; do target=$last; last=$word; done\n'
        f'echo "start ${{target#*@}}" >> {log}\n'
        f'case "$target" in *@{LOOPBACK.text}) sleep 2;; *) exec sleep 5;; esac\n'
        f"cat {shlex.quote(str(tmp_path / 'stdout.txt'))}\n"
        f'echo "end ${{target#*@}}" >> {log}',
    )
    _program(tmp_path / "ssh-keygen", "exit 1")
    shell = SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)
    first = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=10.0, port=listening)
    second = WifiProbe(shell, tcp_timeout_s=1.0, ssh_timeout_s=second_timeout_s, port=listening)
    samples: dict[str, Sample] = {}
    holder = threading.Thread(target=lambda: samples.update(a=first.probe(_speaker(), ts=TS)))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind((LOOPBACK_2.text, listening))
        server.listen(8)
        holder.start()
        _started(log, "start 127.0.0.1")
        started = time.monotonic()
        samples["b"] = second.probe(_speaker(LOOPBACK_2), ts=TS)
        elapsed = time.monotonic() - started
    holder.join(timeout=30)
    return samples["a"], samples["b"], elapsed, log.read_text(encoding="utf-8").splitlines()


def test_a_probe_that_waited_out_another_speaker_s_first_contact_is_unusable_never_lost(
    tmp_path: Path, listening: int
) -> None:
    # A's login stalls past B's whole ssh bound: B never starts ssh, which says nothing about B's
    # link, so B's minute is unusable (lost must mean the link), and A's minute is A's own.
    a, b, elapsed, lines = _second_while_first_holds(tmp_path, listening, second_timeout_s=1.0)
    assert (b.ip, b.reachable, b.ssh_outcome, b.connected) == ("127.0.0.2", True, SshOutcome.UNUSABLE, None)
    assert b.error == "ssh not started: waited the whole timeout for another speaker's first ssh contact"
    assert elapsed < 1.0 + 1.0 + 0.5
    assert (a.ip, a.ssh_outcome, a.connected, a.ssid) == ("127.0.0.1", SshOutcome.OK, True, "Example-SSID")
    assert a.took_ms >= 2000
    assert lines == ["start 127.0.0.1", "end 127.0.0.1"]


def test_a_probe_left_too_little_time_by_another_speaker_s_first_contact_is_unusable_never_lost(
    tmp_path: Path, listening: int
) -> None:
    # B waits about 2 s of its 3 s for A's login, then its own ssh starts with about a second left
    # and is cut off: a timeout, but this host took B's time, not B's link, so B's minute is unusable.
    a, b, elapsed, lines = _second_while_first_holds(tmp_path, listening, second_timeout_s=3.0)
    assert (b.ip, b.reachable, b.ssh_outcome, b.connected) == ("127.0.0.2", True, SshOutcome.UNUSABLE, None)
    assert b.error is not None
    assert b.error.startswith("after waiting for another speaker's first ssh contact: ")
    assert f"{tmp_path / 'ssh'}: no answer within " in b.error
    assert 3.0 <= elapsed < 1.0 + 3.0 + 0.5
    assert (a.ip, a.ssh_outcome, a.connected, a.ssid) == ("127.0.0.1", SshOutcome.OK, True, "Example-SSID")
    assert lines == ["start 127.0.0.1", "end 127.0.0.1", "start 127.0.0.2"]


def test_the_connect_is_bounded_by_tcp_timeout_s(tmp_path: Path) -> None:
    # Nothing answers on TEST-NET-1: the connect waits out its bound, or the host refuses the route
    # at once ("network unreachable"); both end within the bound and read as not reachable.
    ssh = _prints(tmp_path, f"{LINK}{STATION_MARKER}\n{STATION}")
    started = time.monotonic()
    sample = _probe(tmp_path, ssh, port=8090, speaker=_speaker(NOWHERE), tcp_timeout_s=0.5)
    elapsed = time.monotonic() - started
    assert (sample.reachable, sample.ssh_outcome, sample.ip) == (False, SshOutcome.OK, "192.0.2.1")
    assert elapsed < 0.5 + 1.5


def test_an_output_flood_is_unusable_and_stops_at_the_cap(tmp_path: Path, listening: int) -> None:
    started = time.monotonic()
    # 16 MiB, far past the cap: finite, so a shell that ignored the cap would exit 0, not buffer forever.
    sample = _probe(tmp_path, _ssh(tmp_path, "head -c 16777216 /dev/zero"), port=listening, ssh_timeout_s=30.0)
    assert sample.ssh_outcome is SshOutcome.UNUSABLE
    assert (sample.error or "").endswith("output over the cap (stdout, 65536 bytes)")
    assert time.monotonic() - started < 5


def test_a_missing_ssh_program_is_unusable(tmp_path: Path, listening: int) -> None:
    ssh = SshSettings(binary=str(tmp_path / "no-such-dir" / "ssh"))
    sample = _probe(tmp_path, ssh, port=listening)
    assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.UNUSABLE, True)
    assert (sample.error or "").endswith("command not found")


class _ClockedRunner:
    """Runs each command for real and moves the probe's clock by ``ssh_s`` when the command is ssh."""

    def __init__(self, clock: SteppedMonotonic, *, ssh_s: float) -> None:
        self._clock = clock
        self._ssh_s = ssh_s

    def __call__(
        self,
        argv: Sequence[str],
        *,
        env_overrides: Mapping[str, str] = NO_ENV_OVERRIDES,
        drop_env_prefixes: Sequence[str] = (),
        timeout_s: float,
    ) -> CommandResult:
        if Path(argv[0]).name == "ssh":
            self._clock.advance(self._ssh_s)
        return run_bounded(argv, env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes, timeout_s=timeout_s)


def test_took_ms_is_the_whole_probe_on_the_injected_clock_ssh_included(tmp_path: Path, listening: int) -> None:
    clock = SteppedMonotonic(start=100.0)
    runner: TimedCommandRunner = _ClockedRunner(clock, ssh_s=2.5)
    shell = SpeakerShell(_prints(tmp_path, f"{STATION_MARKER}\n"), state_dir=tmp_path, run=runner)
    monotonic: Callable[[], float] = clock
    prober: WifiProber = WifiProbe(shell, tcp_timeout_s=3.0, ssh_timeout_s=10.0, port=listening, monotonic=monotonic)
    sample = prober.probe(_speaker(), ts=TS)
    assert (sample.ssh_outcome, sample.took_ms) == (SshOutcome.OK, 2500)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_wifi_probe.py -q -p no:cacheprovider`

Expected: `2 errors` during collection, `No module named 'soundtouch_watchdog.adapters.speaker.wifi_probe'`. The assertion-level RED is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/speaker/wifi_probe.py`:

```python
"""One Wi-Fi probe of one speaker: a TCP connect to its port, then one ssh ``iw`` call, as one sample.

The TCP test is the one the old sampler and the preset guard make: a connect to port 8090 within
``tcp_timeout_s``, closed at once. The ssh call runs whatever the TCP test said: a speaker whose
port did not answer while ssh got in is a slow minute, and a speaker whose host key changed keeps
its ``reachable`` recorded. The ssh call is one :meth:`SpeakerShell.run
<soundtouch_watchdog.adapters.speaker.ssh.SpeakerShell.run>` of
:func:`~soundtouch_watchdog.domain.wifi.probe_command`; the shell serialises a first contact and
bounds the call in time and output, so the probe adds nothing of its own to either. A call whose
time went waiting for another speaker's first contact never starts ssh: its sample is ``unusable``,
never ``lost``, as nothing reached the speaker. One whose wait left ssh too little time and ended
in a timeout is ``unusable`` too: this host cut its time short, not the speaker's link.

A sample's ``error`` is taken from ssh's stderr tail only, never from stdout or the shell's
``detail`` (which falls back to stdout): stdout carries the SSID and the BSSID. When the call
waited for another speaker's first contact and ssh then ran, the error names that wait first.

Memory: one probe holds at most the shell's output caps (64 KiB of stdout, 16 KiB of stderr) and
the one sample built from them; nothing grows with the number of probes.
"""

from __future__ import annotations

import socket
import time
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.shell import RunEnd
from soundtouch_watchdog.domain.wifi import ProbeResult, build_sample, classify, got_in, probe_command

from .reader import SPEAKER_PORT

if TYPE_CHECKING:
    from collections.abc import Callable

    from soundtouch_watchdog.domain.shell import SpeakerAddress
    from soundtouch_watchdog.domain.wifi import Sample, WifiSpeaker

    from .ssh import ShellResult, SpeakerShell

__all__ = ["WifiProbe"]

_WAITED_NOTE = "after waiting for another speaker's first ssh contact: "


class WifiProbe:
    """Probes one speaker's Wi-Fi link: its port, then ``iw`` over ssh."""

    def __init__(
        self,
        speaker_shell: SpeakerShell,
        *,
        tcp_timeout_s: float,
        ssh_timeout_s: float,
        port: int = SPEAKER_PORT,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Keep the shell ssh runs through, the two bounds, the port and the clock ``took_ms`` runs on.

        A probe takes at most ``tcp_timeout_s + ssh_timeout_s``: the two run one after the other.
        """
        self._speaker_shell = speaker_shell
        self._tcp_timeout_s = tcp_timeout_s
        self._ssh_timeout_s = ssh_timeout_s
        self._port = port
        self._monotonic = monotonic

    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
        """Probe ``speaker`` once and build its sample for the grid minute ``ts``.

        Args:
            speaker: The speaker, its address and its Wi-Fi interface.
            ts: The grid minute the round belongs to, epoch seconds.

        Returns:
            The sample: ``reachable`` from the TCP test, the outcome and the link fields from the
            ssh call, ``took_ms`` the whole probe's wall time, both steps included. Never raises
            for a speaker's failure: a refused or timed-out connect is ``reachable=False``, and the
            shell reports every failure of the ssh call in its result.
        """
        started = self._monotonic()
        reachable = self._port_open(speaker.address)
        result = self._speaker_shell.run(
            speaker.address, probe_command(speaker.interface), timeout_s=self._ssh_timeout_s
        )
        took_ms = round((self._monotonic() - started) * 1000)
        outcome = classify(
            result.end,
            result.returncode,
            host_key_changed=result.host_key_changed,
            got_in=got_in(result.stdout),
            waited_for_first_contact=result.waited_for_first_contact,
        )
        found = ProbeResult(
            reachable=reachable,
            outcome=outcome,
            stdout=result.stdout,
            stderr_tail=_error_line(result),
            took_ms=took_ms,
        )
        return build_sample(speaker, ts=ts, probe=found)

    def _port_open(self, address: SpeakerAddress) -> bool:
        try:
            with socket.create_connection((address.text, self._port), timeout=self._tcp_timeout_s):
                return True
        except OSError:
            # Refused, unreachable and timed out alike: the port did not answer within the bound.
            return False


def _error_line(result: ShellResult) -> str:
    # A NOT_STARTED line already says why ssh never ran; any other end of a call that waited names
    # the wait first, as what follows (a timeout above all) came after this host cut its time short.
    if result.waited_for_first_contact and result.end is not RunEnd.NOT_STARTED:
        return f"{_WAITED_NOTE}{result.stderr_tail}"
    return result.stderr_tail
```

Patch `src/soundtouch_watchdog/application/ports.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index 79d4dbb..db8a964 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -32,7 +32,7 @@ if TYPE_CHECKING:
     from ..domain.readings import BmxService, DeviceListing, DeviceRef, SpeakerReading, StoredRow, StreamProbe
     from ..domain.repair_types import AdoptAttempt, RepairWrite
     from ..domain.wedge_repair import PressAttempt
-    from ..domain.wifi import Sample, WifiSetEntry
+    from ..domain.wifi import Sample, WifiSetEntry, WifiSpeaker
     from .accept import AcceptOutcome, AcceptRequest
     from .install_ports import InstallPorts
     from .release_speaker import ReleaseOutcome, ReleaseRequest
@@ -583,6 +583,14 @@ class WifiSetStore(Protocol):
     def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None: ...
 
 
+class WifiProber(Protocol):
+    """Probes one speaker's Wi-Fi link once: the sampler's view of ``adapters/speaker/wifi_probe.py``."""
+
+    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
+        """Probe ``speaker`` and build its sample for the grid minute ``ts``; never raises for its failure."""
+        ...
+
+
 __all__ = [
     "BuildServeLoop",
     "Clock",
@@ -623,5 +631,6 @@ __all__ = [
     "StreamProber",
     "Which",
     "WhoRuns",
+    "WifiProber",
     "WifiSetStore",
 ]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_wifi_probe.py -q -p no:cacheprovider`

Expected: `14 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t9.json`:

```json
{
 "tests": [
  "tests/test_wifi_probe.py"
 ],
 "arms": [
  {
   "label": "error-from-detail",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "stderr_tail=_error_line(result),",
   "new": "stderr_tail=result.detail,"
  },
  {
   "label": "got-in-always",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "got_in=got_in(result.stdout)",
   "new": "got_in=True"
  },
  {
   "label": "tcp-result-ignored",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "        reachable = self._port_open(speaker.address)\n",
   "new": "        reachable = True\n"
  },
  {
   "label": "skip-ssh-when-unreachable",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "        reachable = self._port_open(speaker.address)\n",
   "new": "        reachable = self._port_open(speaker.address)\n        if not reachable:\n            from soundtouch_watchdog.domain.wifi import SshOutcome\n\n            lost = ProbeResult(reachable=False, outcome=SshOutcome.LOST, stdout=\"\", stderr_tail=\"\", took_ms=0)\n            return build_sample(speaker, ts=ts, probe=lost)\n"
  },
  {
   "label": "took-ms-tcp-only",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "        result = self._speaker_shell.run(\n            speaker.address, probe_command(speaker.interface), timeout_s=self._ssh_timeout_s\n        )\n        took_ms = round((self._monotonic() - started) * 1000)\n",
   "new": "        took_ms = round((self._monotonic() - started) * 1000)\n        result = self._speaker_shell.run(\n            speaker.address, probe_command(speaker.interface), timeout_s=self._ssh_timeout_s\n        )\n"
  },
  {
   "label": "waited-is-timed-out",
   "file": "src/soundtouch_watchdog/adapters/speaker/ssh.py",
   "old": "return ShellResult(end=RunEnd.NOT_STARTED, returncode=TIMED_OUT,",
   "new": "return ShellResult(end=RunEnd.TIMED_OUT, returncode=TIMED_OUT,"
  },
  {
   "label": "probe-drops-waited",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "            waited_for_first_contact=result.waited_for_first_contact,\n",
   "new": "            waited_for_first_contact=False,\n"
  },
  {
   "label": "wait-not-named",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "        return f\"{_WAITED_NOTE}{result.stderr_tail}\"\n",
   "new": "        return result.stderr_tail\n"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t9.json" --timeout 300 --log-dir "$SCR/arms-t9"`

Expected: `baseline: GREEN`, 8 `KILLED` lines (`error-from-detail`, `got-in-always`, `tcp-result-ignored`, `skip-ssh-when-unreachable`, `took-ms-tcp-only`, `waited-is-timed-out`, `probe-drops-waited`, `wait-not-named`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t9.txt` holding this message:

```text
feat(wifi): one Wi-Fi probe of one speaker: TCP to its port, then one ssh iw call, as one sample (31 Task 9)

WifiProbe (adapters/speaker/wifi_probe.py) connects to port 8090 within
tcp_timeout_s, then runs probe_command through the injected SpeakerShell within
ssh_timeout_s, whatever the TCP test said: a closed port with ssh in is a slow
minute, and a changed host key keeps reachable recorded. The outcome comes from
classify with got_in read from the marker; took_ms is the whole probe on the
injected monotonic clock. A sample's error is ssh's stderr tail only, never
stdout or the shell's detail, which falls back to stdout and so to the SSID.

application/ports.py gains WifiProber, the port the sampler will take.

Memory: one probe holds at most the shell's output caps (64 KiB stdout, 16 KiB
stderr) and the one sample built from them.

Tests run a real listening socket and a closed port on 127.0.0.1, a TEST-NET
address for the connect bound, and stand-in ssh and ssh-keygen programs; one
test steps the probe's clock from the shell's runner seam. A battery of five
mutation arms (error from detail, got_in always true, TCP result ignored, ssh
skipped when the port is closed, took_ms stopped before ssh) is killed by
assertions.

A test runs two probes over one SpeakerShell with both speakers unknown to known_hosts:
A's stand-in ssh stalls past B's whole ssh bound, so B never starts ssh and its sample is
unusable (never lost), its error naming the wait, while A's minute is A's own (ok, its
took_ms the stand-in's stall). The arm that returns TIMED_OUT for such a call again is
killed by it.
The probe passes the shell's waited_for_first_contact to classify, so a B whose wait
left its ssh too little time and ended in a timeout is unusable too, its error starting
"after waiting for another speaker's first ssh contact: " (a second test, B's bound 3 s).
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t9.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 10: M2 a damaged sample database is moved aside at serve's start and reported on its own notice

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `INSTALL.md`
- Modify: `src/soundtouch_watchdog/adapters/cli/commands/install_service.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/render_install_service.py`
- Modify: `src/soundtouch_watchdog/adapters/cli/render_self_check.py`
- Modify: `src/soundtouch_watchdog/adapters/state/document.py`
- Modify: `src/soundtouch_watchdog/adapters/store/sqlite.py`
- Modify: `src/soundtouch_watchdog/application/install_service.py`
- Modify: `src/soundtouch_watchdog/application/install_verdict.py`
- Modify: `src/soundtouch_watchdog/application/self_check.py`
- Modify: `src/soundtouch_watchdog/application/serve.py`
- Modify: `src/soundtouch_watchdog/application/state.py`
- Modify: `src/soundtouch_watchdog/domain/routing.py`
- Modify: `src/soundtouch_watchdog/domain/self_report.py`
- Test: `tests/test_cli_install_service.py`
- Test: `tests/test_cli_self_check.py`
- Test (new): `tests/test_db_corrupt_notice.py`
- Test (new): `tests/test_serve_db_damage.py`
- Test: `tests/test_state_store.py`
- Test (new): `tests/test_store_sqlite_damage.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 8's `WatchdogDb`, `DB_FILE_NAME`, `fault_of`; the state file's corrupt notice (`CorruptNotice`, `StoredState.corrupt_notice`, `MessagePart.CORRUPT_STATE`).
- Produces (read off the built commit):
  - `adapters/state/document.py`: `StateDocument(schema_version: Literal[1], last_pass_at: StrictInt | None, service_version: StrictStr | None, version_change: VersionChangeDoc | None, keys: tuple[KeyDoc, ...], baselines: dict[str, BaselineDoc], last_seen: dict[str, tuple[PresetDoc, ...]], failing_passes: FailingPassesDoc = ..., corrupt_notice: CorruptNoticeDoc | None = ..., first_pass_summary: FirstPassSummaryDoc = ..., notifier_health: dict[str, NotifierStreakDoc] = ..., clock_repairs: dict[str, ClockRepairDoc] = ..., message_floors: dict[str, MessageFloorDoc] = ..., account_repairs: AccountRepairsDoc = ..., db_corrupt_notice: CorruptNoticeDoc | None = ...) with .saved_form() -> dict[str, Any]`
  - `adapters/store/sqlite.py`: `set_aside_if_damaged(path: Path, *, now: int, busy_timeout_ms: int=5000) -> Path | None`
  - `application/install_service.py`: `InstallOutcome(plan: InstallPlan, written: tuple[WrittenFile, ...] = ..., started: bool = ..., verification: Verification = ..., exit_code: int = ..., problems: tuple[str, ...] = ..., before_start: tuple[str, ...] = ..., stood_before: tuple[str, ...] = ..., never_blocking: tuple[str, ...] = ..., summary: str = ...)`
  - `application/install_verdict.py`: `NEVER_BLOCKING_KINDS = frozenset({ProblemKind.DB_CORRUPT_NOT_REPORTED.value})`; `Judged(verification: Verification, exit_code: int, problems: tuple[str, ...], summary: str, noted: tuple[str, ...] = ..., never_blocking: tuple[str, ...] = ...)`
  - `application/self_check.py`: `ProblemKind (NO_NOTIFIER, STATE_MISSING, STATE_REFUSED, STATE_CORRUPT, LOCK_UNAVAILABLE, DIRECTORY_NOT_WRITABLE, PROBE_FILE_LEFT, NONE_COMPLETED, LAST_COMPLETED_STALE, PASSES_FAILING, CORRUPT_NOT_REPORTED, DB_CORRUPT_NOT_REPORTED, NOTIFIER_FAILING, SENDS_NOTHING, SSH_MISSING)`; `StateSummary(last_pass_at: int | None, last_pass_age_s: int | None, stale: bool, failing_passes: FailingPasses, corrupt_notice: CorruptNotice | None, alerting: int, notifier_streaks: Mapping[str, NotifierStreak], known_speakers: tuple[DeviceRef, ...] = ..., account_repair: AccountRepairState = ..., short_presence: ShortPresence | None = ..., db_corrupt_notice: CorruptNotice | None = ...)`
  - `application/serve.py`: `ServePorts(open_site: Callable[[], AbstractContextManager[SiteAccess]], store: StateStore, notifiers: tuple[Notifier, ...], clock: Clock, heartbeat: Heartbeat | None = ..., instance: Callable[[], AbstractContextManager[None]] | None = ..., instance_check: Callable[[], None] | None = ..., clock_setter: ClockSetter | None = ..., repair_writer: RepairWriter | None = ..., key_presser: KeyPresser | None = ..., preset_storer: PresetStorer | None = ..., check_wifi_db: Callable[[int], Path | None] | None = ...)`; `Carried(notice: CorruptNotice | None = ..., recovery: bool = ..., db_notice: CorruptNotice | None = ...) with .corrupt -> bool`; `recorded_state(loaded: StoredState, outcome: PassOutcome, delivery: Delivery | None, *, settled: Settled | None, configured: Collection[str], at: int, failing: FailingPasses, notice: CorruptNotice | None=None, floors: Mapping[str, MessageFloor] | None=None, db_notice: CorruptNotice | None=None) -> StoredState`; `started_state(loaded: StoredState, delivery: Delivery | None, *, settled: Settled, configured: Collection[str], notice: CorruptNotice | None=None, floors: Mapping[str, MessageFloor] | None=None, db_notice: CorruptNotice | None=None) -> StoredState`
  - `application/state.py`: `StoredState(watch: WatchState, service_version: str | None, version_change: VersionChange | None, failing_passes: FailingPasses, corrupt_notice: CorruptNotice | None, first_pass_summary: FirstPassSummary, notifier_health: NotifierHealth, clock_repairs: Mapping[str, ClockRepairRecord], message_floors: Mapping[str, MessageFloor], account_repairs: AccountRepairs, db_corrupt_notice: CorruptNotice | None) with .fresh(*, corrupt_notice: CorruptNotice | None=None) -> StoredState, .corrupt_notice_delivered(notice: CorruptNotice) -> StoredState, .db_corrupt_notice_delivered(notice: CorruptNotice) -> StoredState, .first_pass_summary_delivered(*, due_since: int) -> StoredState`
  - `domain/self_report.py`: `Start(started_at: int, last_pass_at: int | None, state_read: bool, corrupt: CorruptReport | None, repair_latch: str = ..., repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ..., db_corrupt: CorruptReport | None = ...)`; `SelfNotes(corrupt: CorruptReport | None = ..., recovered: bool = ..., failed_in_a_row: int = ..., db_corrupt: CorruptReport | None = ...) with .empty -> bool, .troubled -> bool`

**Out of scope** - do NOT touch, though they look related:
- Damage found while `serve` runs: the sampler drops rounds with a capped warning (Task 12).
- Who builds `check_wifi_db`: Task 13, only while sampling is on.
- The state file's schema version: stays v1; the new key is left out while empty.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- `install_verdict` fails an install over `db-corrupt-not-reported` in any test.

- [ ] **Step 1: Write the failing tests**

Real damaged files (garbage bytes, a valid database cut in half) and a real lock holder; the start and pass messages through the serve loop's doubles with a spy and a failing notifier; `install-service` through its CLI command.

Create `tests/test_db_corrupt_notice.py`:

```python
"""The state's slot for a damaged Wi-Fi sample database: kept until delivered, and absent from the file while empty.

A build before this one reads ``state.json`` with every unknown key refused, so the key must not be
written while the slot is empty: a rollback would otherwise set the whole state aside as corrupt.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from soundtouch_watchdog.adapters.memory.site import FixedClock
from soundtouch_watchdog.adapters.state import FileStateStore
from soundtouch_watchdog.application.state import CorruptNotice, StoredState

pytestmark = pytest.mark.os_agnostic

EPOCH = 1_800_000_000
NOTICE = CorruptNotice(moved_to=Path("/state/watchdog.sqlite.corrupt-1800000000"), found_at=EPOCH)


def _store(tmp_path: Path) -> FileStateStore:
    return FileStateStore(tmp_path / "state" / "state.json", clock=FixedClock(EPOCH), create=True)


def _saved(tmp_path: Path, state: StoredState) -> dict[str, object]:
    store = _store(tmp_path)
    with store.lock():
        store.load()
        store.save(state)
    return json.loads(store.path.read_text(encoding="utf-8"))


def test_an_empty_slot_writes_no_key(tmp_path: Path) -> None:
    owed_elsewhere = dataclasses.replace(StoredState.fresh(), corrupt_notice=NOTICE)
    saved = _saved(tmp_path, owed_elsewhere)
    assert "db_corrupt_notice" not in saved
    assert "corrupt_notice" in saved


def test_a_waiting_notice_is_written_under_its_own_key_and_loads_back(tmp_path: Path) -> None:
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=NOTICE)
    saved = _saved(tmp_path, waiting)
    assert saved["db_corrupt_notice"] == {"moved_to": str(NOTICE.moved_to), "found_at": EPOCH}
    store = _store(tmp_path)
    with store.lock():
        assert store.load() == waiting


def test_a_delivered_notice_is_cleared_and_its_key_leaves_the_file(tmp_path: Path) -> None:
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=NOTICE)
    delivered = waiting.db_corrupt_notice_delivered(NOTICE)
    assert delivered.db_corrupt_notice is None
    assert "db_corrupt_notice" not in _saved(tmp_path, delivered)


def test_only_the_notice_that_was_delivered_is_cleared() -> None:
    newer = dataclasses.replace(NOTICE, found_at=EPOCH + 1)
    waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=newer)
    assert waiting.db_corrupt_notice_delivered(NOTICE) == waiting


def test_the_state_files_own_notice_is_not_cleared_by_the_databases() -> None:
    both = dataclasses.replace(StoredState.fresh(), corrupt_notice=NOTICE, db_corrupt_notice=NOTICE)
    assert both.db_corrupt_notice_delivered(NOTICE).corrupt_notice == NOTICE
    assert both.corrupt_notice_delivered(NOTICE).db_corrupt_notice == NOTICE
```

Create `tests/test_serve_db_damage.py`:

```python
"""``serve``'s start checks the Wi-Fi sample database and tells the owner when it moved a damaged one aside.

The loop runs on the real state store in ``tmp_path`` and the serve doubles of
:mod:`soundtouch_watchdog.adapters.memory.serve`. The check itself is a port (the store's
``set_aside_if_damaged`` in production, tested on real files beside it): here a double that answers
as the test scripts and records when and how it was called.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from filelock import FileLock, Timeout

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    MessagesSettings,
    StateSettings,
    WatchdogSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.state import StoredState
    from soundtouch_watchdog.domain.digest import Message

NOW = 1_790_519_120
LOOP_LOGGER = "soundtouch_watchdog.application.serve"
MOVED_DB = "watchdog.sqlite.corrupt-1790519120"
DB_LINE = "The Wi-Fi sample database was corrupt and was moved aside to"
STATE_LINE = "The state file was corrupt and was moved aside to"


@dataclass
class ScriptedCheck:
    """The database check's port: answers as scripted, records each stamp and whether the state lock was held."""

    lock_path: Path
    moves_to: Path | None = None
    raises: Exception | None = None
    stamps: list[int] = field(default_factory=lambda: [])
    lock_held: list[bool] = field(default_factory=lambda: [])

    def __call__(self, now: int) -> Path | None:
        self.stamps.append(now)
        self.lock_held.append(_held(self.lock_path))
        if self.raises is not None:
            raise self.raises
        return self.moves_to


def _held(lock_path: Path) -> bool:
    # A second lock object on the same file conflicts with the store's own, even in this process.
    other = FileLock(lock_path, fallback_to_soft=False)
    try:
        other.acquire(timeout=0)
    except Timeout:
        return True
    other.release()
    return False


@dataclass
class Rig:
    """One serve loop's world on the real state store; ``check`` is the database check port."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore

    def loop(self, *notifiers: SpyNotifier, check: ScriptedCheck | None) -> ServeLoop:
        config = serve_config(self.settings, notifiers=[n.name for n in notifiers])
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=notifiers,
            clock=self.clock,
            check_wifi_db=check,
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        return ServeLoop(ports, config, seams=ServeSeams(deadline=deadline))

    def state(self) -> StoredState:
        with self.store.lock():
            return self.store.load()

    def check(self, *, moves_to: Path | None = None, raises: Exception | None = None) -> ScriptedCheck:
        return ScriptedCheck(lock_path=self.store.lock_path, moves_to=moves_to, raises=raises)


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _rig(site: FakeSite, tmp_path: Path, messages: dict[str, dict[str, bool]]) -> Rig:
    settings = WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        messages=MessagesSettings.model_validate(messages),
        state=StateSettings(directory=str(tmp_path / "state")),
    )
    clock = FakeClock(NOW)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    return Rig(site=site, settings=settings, clock=clock, store=store)


def _corrupt_state_file(rig: Rig) -> Path:
    rig.store.path.parent.mkdir(parents=True)
    rig.store.path.write_bytes(b"not json")
    return rig.store.path.with_name(f"state.json.corrupt-{NOW}")


def _moved_db(rig: Rig) -> Path:
    return rig.store.path.with_name(MOVED_DB)


def _lines_with(message: Message, start: str) -> list[str]:
    return [line for line in message.body.splitlines() if line.startswith(start)]


#: ntfy carries the start message and no corrupt notice, email both: the notices ride email alone.
SPLIT = {"email": {"start": True, "corrupt_state": True}, "ntfy": {"start": True, "corrupt_state": False}}
BOTH = {"email": {"start": True}, "ntfy": {"start": True}}


def test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    moved_state = _corrupt_state_file(rig)
    check = rig.check(moves_to=_moved_db(rig))
    email, ntfy = SpyNotifier("email"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, check=check).run(ClockedStop(rig.clock, waits=0))
    start = email.sent[0]
    assert start.subject == (
        "[home] soundtouch-watchdog: started; the state file was corrupt; the Wi-Fi sample database was corrupt"
    )
    assert _lines_with(start, STATE_LINE) == [
        f"{STATE_LINE} {moved_state} at 2026-09-27 14:25 UTC; a fresh state was started, so every speaker's "
        "last-known-good is taken anew."
    ]
    assert _lines_with(start, DB_LINE) == [
        f"{DB_LINE} {_moved_db(rig)} at 2026-09-27 14:25 UTC, with its -wal and -shm files; a new database was "
        "started, so the Wi-Fi samples taken before then are not in it."
    ]
    assert start.urgent
    state = rig.state()
    assert (state.corrupt_notice, state.db_corrupt_notice) == (None, None)
    assert all(DB_LINE not in message.body for message in [*email.sent[1:], *ntfy.sent[1:]])


def test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock(home_site: FakeSite, tmp_path: Path) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    check = rig.check()
    rig.loop(SpyNotifier("email"), SpyNotifier("ntfy"), check=check).run(ClockedStop(rig.clock, waits=1))
    assert check.stamps == [NOW]
    assert check.lock_held == [True]


def test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path, SPLIT)
    moved_state = _corrupt_state_file(rig)
    email, ntfy = SpyNotifier("email", fails_with="refused"), SpyNotifier("ntfy")
    rig.loop(email, ntfy, check=rig.check(moves_to=_moved_db(rig))).run(ClockedStop(rig.clock, waits=0))
    # ntfy took the start message but carries no notice; email refused both its messages.
    assert all(DB_LINE not in message.body for message in ntfy.sent)
    owed = rig.state()
    assert owed.corrupt_notice is not None
    assert owed.db_corrupt_notice is not None
    assert (owed.db_corrupt_notice.moved_to, owed.db_corrupt_notice.found_at) == (_moved_db(rig), NOW)
    passed = email.sent[1]
    db_lines, state_lines = _lines_with(passed, DB_LINE), _lines_with(passed, STATE_LINE)
    assert [line.startswith(f"{DB_LINE} {_moved_db(rig)} at ") for line in db_lines] == [True]
    assert [line.startswith(f"{STATE_LINE} {moved_state} at ") for line in state_lines] == [True]
    assert "the Wi-Fi sample database was corrupt" in passed.subject
    # The next start finds nothing new; its message, once email takes it, settles both.
    mended = SpyNotifier("email")
    rig.loop(mended, SpyNotifier("ntfy"), check=rig.check()).run(ClockedStop(rig.clock, waits=0))
    assert _lines_with(mended.sent[0], DB_LINE)
    settled = rig.state()
    assert (settled.corrupt_notice, settled.db_corrupt_notice) == (None, None)


def test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    quiet = {"email": {"start": True, "corrupt_state": False}, "ntfy": {"start": True, "corrupt_state": False}}
    rig = _rig(home_site, tmp_path, quiet)
    email = SpyNotifier("email")
    with caplog.at_level(logging.WARNING, logger=LOOP_LOGGER):
        rig.loop(email, SpyNotifier("ntfy"), check=rig.check(moves_to=_moved_db(rig))).run(
            ClockedStop(rig.clock, waits=0)
        )
    assert all(DB_LINE not in message.body for message in email.sent)
    texts = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    uncarried = [text for text in texts if text.startswith("serve start: the Wi-Fi sample database was corrupt")]
    assert len(uncarried) == 1
    assert str(_moved_db(rig)) in uncarried[0]
    assert "no notifier carries corrupt_state" in uncarried[0]
    assert rig.state().db_corrupt_notice is None


def test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path, BOTH)
    email = SpyNotifier("email")
    check = rig.check(raises=PermissionError("the state directory refused the rename"))
    with caplog.at_level(logging.WARNING, logger=LOOP_LOGGER):
        rig.loop(email, SpyNotifier("ntfy"), check=check).run(ClockedStop(rig.clock, waits=0))
    assert email.sent[0].subject == "[home] soundtouch-watchdog: started"
    texts = [r.getMessage() for r in caplog.records if r.name == LOOP_LOGGER and r.levelno == logging.WARNING]
    assert [text for text in texts if "could not be checked" in text] == [
        "serve start: the Wi-Fi sample database could not be checked; sampling's own open reports it: "
        "PermissionError: the state directory refused the rename"
    ]
    assert rig.state().db_corrupt_notice is None
```

Create `tests/test_store_sqlite_damage.py`:

```python
"""The check at ``serve``'s start: a damaged Wi-Fi sample database is moved aside with its -wal and -shm.

Every test runs a real ``sqlite3`` file in ``tmp_path``; a damaged file is made by writing bytes
over a real one, and a held lock by a second real connection.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb, set_aside_if_damaged

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.os_linux

NOW = 1_800_000_000
COMPANIONS = ("-wal", "-shm")


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / DB_FILE_NAME


def _sound(path: Path) -> None:
    with WatchdogDb.open(path):
        pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


def _with_companions(path: Path, body: bytes) -> dict[str, bytes]:
    """``path`` and its -wal and -shm, each holding its own garbage; what the file and its -wal hold, by name.

    The -shm is left out of what is held: it is SQLite's index of the -wal, which any open rebuilds.
    """
    path.write_bytes(body)
    for suffix in COMPANIONS:
        path.with_name(path.name + suffix).write_bytes(f"garbage of {suffix}".encode())
    wal = path.with_name(path.name + "-wal")
    return {path.name: body, wal.name: wal.read_bytes()}


def _schema_version(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        return int(connection.execute("SELECT max(version) FROM schema_version").fetchone()[0])


def test_a_missing_file_is_no_damage_and_nothing_is_created(tmp_path: Path) -> None:
    assert set_aside_if_damaged(_db_path(tmp_path), now=NOW) is None
    assert _names(tmp_path) == []


def test_a_sound_database_is_left_untouched(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _sound(path)
    before = _sha256(path)
    assert set_aside_if_damaged(path, now=NOW) is None
    assert _sha256(path) == before
    # The check's read may leave an empty -wal and its -shm, as any reader of a WAL file does.
    assert set(_names(tmp_path)) <= {DB_FILE_NAME, *(DB_FILE_NAME + suffix for suffix in COMPANIONS)}


def test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    held = _with_companions(path, b"no database at all " * 400)
    moved = set_aside_if_damaged(path, now=NOW)
    stamp = f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert moved == tmp_path / stamp
    # The three stay together under one name: SQLite pairs a file with its -wal by name alone.
    assert _names(tmp_path) == [stamp, f"{stamp}-shm", f"{stamp}-wal"]
    assert {name: (tmp_path / name.replace(DB_FILE_NAME, stamp)).read_bytes() for name in held} == held
    _sound(path)
    assert _schema_version(path) == 1


def test_a_database_cut_in_half_is_moved_aside(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _sound(path)
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])
    assert set_aside_if_damaged(path, now=NOW) == tmp_path / f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert not path.exists()


def _with_bad_cell_pointer(path: Path) -> None:
    """A database SQLite opens and reads, whose ``quick_check`` answers with a finding row, not an error."""
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE t (a INTEGER PRIMARY KEY, b TEXT)")
        connection.executemany("INSERT INTO t VALUES (?, ?)", [(i, "x" * 100) for i in range(200)])
    connection.close()
    data = bytearray(path.read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    # The first cell pointer of the table's second leaf page (page 3), aimed into its own header.
    third = 2 * page_size
    data[third + 8 : third + 10] = (5).to_bytes(2, "big")
    path.write_bytes(bytes(data))


def test_a_database_whose_quick_check_reports_a_finding_is_moved_aside(tmp_path: Path) -> None:
    path = _db_path(tmp_path)
    _with_bad_cell_pointer(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] != "ok"
    connection.close()
    assert set_aside_if_damaged(path, now=NOW) == tmp_path / f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert not path.exists()


def test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it(
    tmp_path: Path,
) -> None:
    path = _db_path(tmp_path)
    first = _with_companions(path, b"the first damaged file " * 400)
    set_aside_if_damaged(path, now=NOW)
    _with_companions(path, b"the second damaged file " * 400)
    moved = set_aside_if_damaged(path, now=NOW)
    stamp = f"{DB_FILE_NAME}.corrupt-{NOW}"
    assert moved == tmp_path / f"{stamp}-1"
    assert {name: (tmp_path / name.replace(DB_FILE_NAME, stamp)).read_bytes() for name in first} == first
    assert (tmp_path / f"{stamp}-1-wal").exists()


def test_a_write_lock_another_connection_holds_does_not_stop_the_check(tmp_path: Path) -> None:
    # A WAL reader never waits for a writer, so BEGIN IMMEDIATE elsewhere leaves the check its answer.
    path = _db_path(tmp_path)
    _sound(path)
    holder = sqlite3.connect(path, autocommit=True)
    try:
        holder.execute("BEGIN IMMEDIATE")
        assert set_aside_if_damaged(path, now=NOW) is None
    finally:
        holder.close()
    assert path.exists()


def test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays(tmp_path: Path) -> None:
    # Only an exclusive lock keeps a WAL reader out: the check waits its busy timeout, then leaves
    # the file for the open to report.
    path = _db_path(tmp_path)
    _sound(path)
    holder = sqlite3.connect(path, autocommit=True)
    try:
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("CREATE TABLE held (a)")
        holder.execute("COMMIT")
        started = time.monotonic()
        assert set_aside_if_damaged(path, now=NOW, busy_timeout_ms=200) is None
        elapsed = time.monotonic() - started
    finally:
        holder.close()
    assert 0.2 <= elapsed < 5.0
    assert [name for name in _names(tmp_path) if ".corrupt-" in name] == []
    assert path.exists()
```

Patch `tests/test_cli_install_service.py`, `tests/test_cli_self_check.py`, `tests/test_state_store.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_cli_install_service.py b/tests/test_cli_install_service.py
index f654f10..6d5796b 100644
--- a/tests/test_cli_install_service.py
+++ b/tests/test_cli_install_service.py
@@ -64,6 +64,7 @@ from soundtouch_watchdog.application.install_service import InstallRequest, chec
 from soundtouch_watchdog.application.install_verdict import (
     EXIT_CODES,
     HISTORY_KINDS,
+    NEVER_BLOCKING_KINDS,
     NOT_YET_RUN_SUMMARY,
     PENDING_AFTER_AN_EARLIER_SERVE,
     PENDING_SINCE_START,
@@ -340,6 +341,7 @@ def test_print_json_is_one_envelope_with_the_paths_and_texts(cli_runner: CliRunn
         "problems": [],
         "before_start": [],
         "stood_before": [],
+        "never_blocking": [],
         "summary": "",
     }
     assert (data["written"], data["started"]) == ([], False)
@@ -739,6 +741,7 @@ def test_an_install_whose_self_check_reports_nothing_is_verified(cli_runner: Cli
         "problems": [],
         "before_start": [],
         "stood_before": [],
+        "never_blocking": [],
         "summary": VERIFIED_SUMMARY,
     }
     assert _envelope(result)["data"]["started"] is True
@@ -2494,3 +2497,122 @@ def test_the_help_names_the_systemd_it_needs(cli_runner: CliRunner) -> None:
     help_text = " ".join(_run(cli_runner, _host(), "--help").stdout.split())
     assert "systemd 242 or newer" in help_text
     assert "systemd older than 242" in help_text
+
+
+# --- a damaged Wi-Fi sample database: reported, never failing an install ------------------------
+
+_DB_LINE = (
+    "the Wi-Fi sample database was corrupt and was moved aside to "
+    "/var/lib/soundtouch-watchdog/watchdog.sqlite.corrupt-1 with its -wal and -shm files; "
+    "no message has reported it yet"
+)
+_DB = (ProblemKind.DB_CORRUPT_NOT_REPORTED, _DB_LINE)
+
+
+def test_a_database_notice_is_never_blocking_and_no_history_kind() -> None:
+    assert {ProblemKind.DB_CORRUPT_NOT_REPORTED.value} == NEVER_BLOCKING_KINDS
+    assert not NEVER_BLOCKING_KINDS & HISTORY_KINDS
+
+
+#: The database found damaged at the first start after an upgrade, its notice undelivered (the
+#: notifier that carries corrupt_state fails): the check after a pass since the start reports it,
+#: alone or beside what stood before; a re-install while it still waits reports it before the start too.
+#: The line is shown once, under never_blocking, from the last check: never as what earlier passes
+#: left or what stood before the install, which it is not.
+_DB_NEVER_FAILS: dict[str, tuple[CommandResult, CommandResult, list[str], list[str]]] = {
+    "first-start-after-an-upgrade": (
+        _report(last_pass_at=EARLIER_PASS),
+        _report(_DB, last_pass_at=STARTED_AT),
+        [],
+        [],
+    ),
+    "a-re-install-while-it-waits": (
+        _report(_DB, last_pass_at=EARLIER_PASS),
+        _report(_DB, last_pass_at=STARTED_AT),
+        [],
+        [],
+    ),
+    "beside-a-notifier-that-stood-before": (
+        _report(_notifier("ntfy", _NOTIFIER_LINE), _DB, last_pass_at=EARLIER_PASS),
+        _report(_notifier("ntfy", _NTFY_AFTER), _DB, last_pass_at=STARTED_AT),
+        [_NOTIFIER_LINE],
+        [_NTFY_AFTER],
+    ),
+}
+
+
+def _never_blocks(lines: list[str]) -> list[str]:
+    return [line for line in lines if line.startswith("never blocks:")]
+
+
+@pytest.mark.parametrize(
+    ("before", "after", "earlier", "stood"), list(_DB_NEVER_FAILS.values()), ids=list(_DB_NEVER_FAILS)
+)
+def test_a_database_notice_waiting_after_the_start_verifies_the_install(
+    cli_runner: CliRunner, before: CommandResult, after: CommandResult, earlier: list[str], stood: list[str]
+) -> None:
+    host = _host(before, after)
+    result = _run(cli_runner, host, "--json")
+    assert result.exit_code == 0, result.output
+    assert host.systemctl.calls[:3] == [VERSION, ("daemon-reload",), ENABLE]
+    verification = _envelope(result)["data"]["verification"]
+    assert (verification["outcome"], verification["problems"]) == ("verified", [])
+    assert verification["before_start"] == earlier
+    assert verification["stood_before"] == stood
+    assert verification["never_blocking"] == [_DB_LINE]
+    lines = _run(cli_runner, _host(before, after)).stdout.splitlines()
+    assert _never_blocks(lines) == [f"never blocks:   {_DB_LINE}"]
+    assert [line for line in lines if _DB_LINE in line] == [f"never blocks:   {_DB_LINE}"]
+    # After what stood before, ahead of the outcome's last line.
+    assert lines.index(f"never blocks:   {_DB_LINE}") == len(lines) - 2
+
+
+def test_a_database_notice_waiting_before_a_pass_since_the_start_is_not_yet_run(cli_runner: CliRunner) -> None:
+    waiting = _report(_DB, last_pass_at=EARLIER_PASS)
+    result = _run(cli_runner, _host(waiting, waiting), "--json")
+    assert result.exit_code == 0, result.output
+    verification = _envelope(result)["data"]["verification"]
+    assert (verification["outcome"], verification["summary"]) == ("not-yet-run", NOT_YET_RUN_SUMMARY)
+    assert verification["problems"] == [PENDING_AFTER_AN_EARLIER_SERVE]
+    assert (verification["before_start"], verification["stood_before"]) == ([], [])
+    assert verification["never_blocking"] == [_DB_LINE]
+    lines = _run(cli_runner, _host(waiting, waiting)).stdout.splitlines()
+    pending = f"pending:        {PENDING_AFTER_AN_EARLIER_SERVE}"
+    assert lines.index(f"never blocks:   {_DB_LINE}") + 1 == lines.index(pending)
+
+
+def test_a_database_notice_stays_shown_when_wait_runs_out_or_systemd_cannot_say(cli_runner: CliRunner) -> None:
+    waiting = _report(_DB, last_pass_at=EARLIER_PASS)
+    ran_out = _run(cli_runner, _host(waiting, waiting), "--wait", "12", "--json")
+    assert ran_out.exit_code == 1, ran_out.output
+    verification = _envelope(ran_out)["data"]["verification"]
+    assert (verification["outcome"], verification["never_blocking"]) == ("failed", [_DB_LINE])
+    unanswered = _host(_report(last_pass_at=EARLIER_PASS), _report(_DB, last_pass_at=STARTED_AT))
+    unanswered.systemctl.failing[SHOW] = CommandResult(returncode=1, stderr="Failed to connect to bus\n")
+    result = _run(cli_runner, unanswered, "--json")
+    assert result.exit_code == 2, result.output
+    verification = _envelope(result)["data"]["verification"]
+    assert (verification["outcome"], verification["never_blocking"]) == ("failed", [_DB_LINE])
+
+
+def test_beside_a_blocking_problem_the_blocking_one_still_fails_and_the_database_line_is_only_noted(
+    cli_runner: CliRunner,
+) -> None:
+    after = _report(_DB, _notifier("email", _EMAIL_AFTER), last_pass_at=STARTED_AT)
+    result = _run(cli_runner, _host(_report(last_pass_at=EARLIER_PASS), after), "--json")
+    assert result.exit_code == 1, result.output
+    verification = _envelope(result)["data"]["verification"]
+    assert verification["outcome"] == "failed"
+    assert verification["problems"] == [_EMAIL_AFTER]
+    assert (verification["stood_before"], verification["never_blocking"]) == ([], [_DB_LINE])
+    lines = _run(cli_runner, _host(_report(last_pass_at=EARLIER_PASS), after)).stdout.splitlines()
+    assert lines.index(f"never blocks:   {_DB_LINE}") + 1 == lines.index(f"problem:        {_EMAIL_AFTER}")
+    history = _HISTORY_REPORTS[ProblemKind.PASSES_FAILING]
+    blocking = _report(_DB, (ProblemKind.PASSES_FAILING, history), (ProblemKind.NO_NOTIFIER, "no notifier"))
+    blocked = _run(cli_runner, _host(blocking, after), "--json")
+    assert blocked.exit_code == 1, blocked.output
+    before = _envelope(blocked)["data"]["verification"]
+    assert (before["outcome"], before["problems"]) == ("failed", ["no notifier"])
+    assert (before["before_start"], before["stood_before"], before["never_blocking"]) == ([history], [], [_DB_LINE])
+    text = _run(cli_runner, _host(blocking, after)).stdout.splitlines()
+    assert (f"earlier passes: {history}" in text, _never_blocks(text)) == (True, [f"never blocks:   {_DB_LINE}"])
diff --git a/tests/test_cli_self_check.py b/tests/test_cli_self_check.py
index b32ca4f..f378a36 100644
--- a/tests/test_cli_self_check.py
+++ b/tests/test_cli_self_check.py
@@ -1843,3 +1843,33 @@ def test_a_registry_fault_serve_s_passes_hold_at_its_threshold_is_no_self_check_
     as_json = _run(cli_runner, data, as_json=True)
     assert as_json.exit_code == 0, as_json.output
     assert _kinds(as_json) == []
+
+
+# --- a damaged Wi-Fi sample database moved aside ----------------------------------------------
+
+
+def test_an_undelivered_database_notice_is_its_own_problem_naming_the_moved_database(
+    cli_runner: CliRunner, tmp_path: Path
+) -> None:
+    data = _data(tmp_path)
+    moved = _path(data).with_name("watchdog.sqlite.corrupt-1")
+    _saved(data, lambda state: replace(_healthy(state), db_corrupt_notice=CorruptNotice(moved, found_at=NOW - 60)))
+    result = _run(cli_runner, data)
+    assert result.exit_code == 1, result.output
+    assert [line.split(":", 1)[1].strip() for line in _problems(result)] == [
+        f"the Wi-Fi sample database was corrupt and was moved aside to {moved} with its -wal and -shm "
+        "files; no message has reported it yet"
+    ]
+    assert f"Wi-Fi database:   moved aside to {moved}, not yet reported" in result.stdout.splitlines()
+    as_json = _run(cli_runner, data, as_json=True)
+    assert _kinds(as_json) == ["db-corrupt-not-reported"]
+    state = _envelope(as_json)["data"]["state"]
+    assert state["db_corrupt_notice"] == {"moved_to": str(moved), "found_at": NOW - 60}
+    assert state["corrupt_notice"] is None
+
+
+def test_no_database_notice_prints_no_database_key_or_line(cli_runner: CliRunner, tmp_path: Path) -> None:
+    data = _data(tmp_path)
+    _saved(data)
+    assert "Wi-Fi database" not in _run(cli_runner, data).stdout
+    assert "db_corrupt_notice" not in _envelope(_run(cli_runner, data, as_json=True))["data"]["state"]
diff --git a/tests/test_state_store.py b/tests/test_state_store.py
index 46c6419..dd32e68 100644
--- a/tests/test_state_store.py
+++ b/tests/test_state_store.py
@@ -189,6 +189,7 @@ def _rich_state() -> StoredState:
         version_change=VersionChange("0.136.0", "0.137.1", 900),
         failing_passes=FailingPasses(consecutive=2, since=1500, reported=1500),
         corrupt_notice=CorruptNotice(moved_to=Path("/state/state.json.corrupt-1700"), found_at=1700),
+        db_corrupt_notice=CorruptNotice(moved_to=Path("/state/watchdog.sqlite.corrupt-1750"), found_at=1750),
         first_pass_summary=FirstPassSummary(due_since=1200),
         notifier_health=NotifierHealth(
             streaks={"ntfy": NotifierStreak(failures=2, last_reason="the ntfy server answered HTTP 503")}
@@ -521,7 +522,8 @@ _PREVIOUS_BUILD_KEYS = frozenset(
 
 @pytest.mark.parametrize(
     "state",
-    [StoredState.fresh(), replace(_rich_state(), account_repairs=AccountRepairs.empty())],
+    # No damaged database waits either: its key is written only while one does.
+    [StoredState.fresh(), replace(_rich_state(), account_repairs=AccountRepairs.empty(), db_corrupt_notice=None)],
     ids=["fresh", "every-other-shape"],
 )
 def test_a_state_without_account_repairs_saves_only_the_keys_the_previous_build_reads(
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_cli_install_service.py tests/test_cli_self_check.py tests/test_db_corrupt_notice.py tests/test_serve_db_damage.py tests/test_state_store.py tests/test_store_sqlite_damage.py -q -p no:cacheprovider`

Expected: `6 errors` during collection (`NEVER_BLOCKING_KINDS`, `set_aside_if_damaged`, `StoredState(db_corrupt_notice=)`). Measured while building: with the names stubbed `10 failed, 4 passed`; the install output's label tests alone `8 failed, 212 passed`.

- [ ] **Step 3: Write the implementation**

Patch `src/soundtouch_watchdog/adapters/cli/commands/install_service.py`, `src/soundtouch_watchdog/adapters/cli/render_install_service.py`, `src/soundtouch_watchdog/adapters/cli/render_self_check.py`, `src/soundtouch_watchdog/adapters/state/document.py`, `src/soundtouch_watchdog/adapters/store/sqlite.py`, `src/soundtouch_watchdog/application/install_service.py`, `src/soundtouch_watchdog/application/install_verdict.py`, `src/soundtouch_watchdog/application/self_check.py`, `src/soundtouch_watchdog/application/serve.py`, `src/soundtouch_watchdog/application/state.py`, `src/soundtouch_watchdog/domain/routing.py`, `src/soundtouch_watchdog/domain/self_report.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/cli/commands/install_service.py b/src/soundtouch_watchdog/adapters/cli/commands/install_service.py
index 5d53fa7..686ed91 100644
--- a/src/soundtouch_watchdog/adapters/cli/commands/install_service.py
+++ b/src/soundtouch_watchdog/adapters/cli/commands/install_service.py
@@ -156,8 +156,11 @@ def cli_install_service(
     message reaches no notifier), so the install still fails there; where every notifier has start
     off, serve sends no start message and runs, so a lone notifier, or every notifier, failing
     before and after stands before too, and the install is verified though no notifier delivers.
-    Every other problem fails the install, also a notifier failing since the
-    start, another corrupt file, a self-check too old to name the notifier, and a first install.
+    A Wi-Fi sample database serve's start moved aside, whose notice no message has delivered yet
+    (db-corrupt-not-reported), is shown and never fails the install, before or after the start:
+    a rollback cannot repair the database. Every other problem fails the install, also a notifier
+    failing since the start, another corrupt file, a self-check too old to name the notifier, and a
+    first install.
     --wait SECONDS keeps checking, self-check and systemd, until self-check reports nothing after a
     pass since the start but what stood before the install.
 
diff --git a/src/soundtouch_watchdog/adapters/cli/render_install_service.py b/src/soundtouch_watchdog/adapters/cli/render_install_service.py
index 307701b..0d7472b 100644
--- a/src/soundtouch_watchdog/adapters/cli/render_install_service.py
+++ b/src/soundtouch_watchdog/adapters/cli/render_install_service.py
@@ -53,6 +53,9 @@ def render_install_text(outcome: InstallOutcome) -> str:
     # Reported again after a pass since the start, about the same notifier or corrupt file: it
     # stood before the install, so it does not fail it.
     lines.extend(_line("stood before", problem) for problem in outcome.stood_before)
+    # Never fails an install, before or after the start: a rollback cannot repair what it names (a
+    # damaged sample database moved aside). Not history either: it may have been found at this start.
+    lines.extend(_line("never blocks", problem) for problem in outcome.never_blocking)
     label = "pending" if outcome.verification is Verification.NOT_YET_RUN else "problem"
     lines.extend(_line(label, problem) for problem in outcome.problems)
     lines.append(safe_console.strip_control_characters(outcome.summary))
@@ -97,6 +100,7 @@ def render_install_json(outcome: InstallOutcome, *, printed_only: bool) -> str:
             "problems": list(outcome.problems),
             "before_start": list(outcome.before_start),
             "stood_before": list(outcome.stood_before),
+            "never_blocking": list(outcome.never_blocking),
             "summary": outcome.summary,
         },
     }
diff --git a/src/soundtouch_watchdog/adapters/cli/render_self_check.py b/src/soundtouch_watchdog/adapters/cli/render_self_check.py
index e770c2e..3fc4b76 100644
--- a/src/soundtouch_watchdog/adapters/cli/render_self_check.py
+++ b/src/soundtouch_watchdog/adapters/cli/render_self_check.py
@@ -25,6 +25,7 @@ from .json_records import held_speaker_json, latch_json, open_press_json, open_r
 if TYPE_CHECKING:
     from collections.abc import Mapping
     from datetime import tzinfo
+    from pathlib import Path
 
     from soundtouch_watchdog.application.pass_guard import StopSizing
     from soundtouch_watchdog.application.self_check import (
@@ -136,15 +137,23 @@ def _state_lines(state: StateSummary, *, site_pass_s: int, tz: tzinfo | None) ->
     streaks = state.notifier_streaks
     health = "; ".join(f"{name}: {streak.failures} failed in a row" for name, streak in streaks.items())
     notice = state.corrupt_notice
+    db_notice = state.db_corrupt_notice
+    # The database line only while its notice waits: every other state prints the lines it printed before.
+    db_line = [] if db_notice is None else [_line("Wi-Fi database", _not_yet_reported(db_notice.moved_to))]
     return [
         _line("last pass", _last_pass(state, site_pass_s=site_pass_s, tz=tz)),
         _line("failing passes", _failing(state.failing_passes)),
-        _line("corrupt notice", "none" if notice is None else f"moved aside to {notice.moved_to}, not yet reported"),
+        _line("corrupt notice", "none" if notice is None else _not_yet_reported(notice.moved_to)),
+        *db_line,
         _line("alerting keys", str(state.alerting)),
         _line("notifier health", health or "no notifier failing"),
     ]
 
 
+def _not_yet_reported(moved_to: Path) -> str:
+    return f"moved aside to {moved_to}, not yet reported"
+
+
 def _last_pass(state: StateSummary, *, site_pass_s: int, tz: tzinfo | None) -> str:
     if state.last_pass_at is None:
         return "none completed yet"
@@ -308,6 +317,10 @@ def _state_json(state: StateSummary) -> dict[str, Any]:
     # Only while short is listed: any other configuration prints the object 0.3.0 printed, byte for byte.
     if state.short_presence is not None:
         document["short_presence"] = _presence_json(state.short_presence)
+    # Only while a damaged database waits to be reported, for the same reason.
+    db_notice = state.db_corrupt_notice
+    if db_notice is not None:
+        document["db_corrupt_notice"] = {"moved_to": str(db_notice.moved_to), "found_at": db_notice.found_at}
     return document
 
 
diff --git a/src/soundtouch_watchdog/adapters/state/document.py b/src/soundtouch_watchdog/adapters/state/document.py
index ba09d88..40a5a95 100644
--- a/src/soundtouch_watchdog/adapters/state/document.py
+++ b/src/soundtouch_watchdog/adapters/state/document.py
@@ -359,39 +359,35 @@ class StateDocument(_Stored, frozen=True, extra="forbid"):
     message_floors: dict[str, MessageFloorDoc] = Field(default_factory=lambda: {})
     # A file saved before account repair existed has none: nothing repaired, nothing seen, not latched.
     account_repairs: AccountRepairsDoc = _NO_ACCOUNT_REPAIRS
+    # A file saved before the Wi-Fi sample database was checked has none: none was moved aside.
+    db_corrupt_notice: CorruptNoticeDoc | None = None
 
     def saved_form(self) -> dict[str, Any]:
         """The JSON object the state file holds for this document.
 
-        ``account_repairs`` is left out while it holds nothing, its ``wedges`` while no speaker
-        was pressed, its ``presence`` while the short repair keeps none, a record's ``kind``
-        while it is ``account-short`` and its ``not_held`` while it names no speaker. The builds
-        before account repair, the wedge repair and the short repair read the file with
+        ``db_corrupt_notice`` is left out while no damaged database waits to be reported,
+        ``account_repairs`` while it holds nothing, its ``wedges`` while no speaker was pressed,
+        its ``presence`` while the short repair keeps none, a record's ``kind`` while it is
+        ``account-short`` and its ``not_held`` while it names no speaker. The builds before the
+        database check, account repair, the wedge repair and the short repair read the file with
         ``extra="forbid"``, so a file carrying such a key, even empty, would be set aside as
         corrupt after a rollback to them; loading supplies the default again. The keys are excluded
         by name: ``exclude_defaults`` would also drop the defaulted fields those builds always
         write.
 
         Returns:
-            The document dumped in JSON mode, without ``account_repairs`` while it is empty and
-            without each of its keys above while it is.
+            The document dumped in JSON mode, without each key above while it is empty.
 
         Examples:
-            >>> "account_repairs" in document_of(StoredState.fresh()).saved_form()
-            False
-            >>> sorted(document_of(StoredState.fresh()).saved_form())[:3]
+            >>> saved = document_of(StoredState.fresh()).saved_form()
+            >>> "account_repairs" in saved, "db_corrupt_notice" in saved
+            (False, False)
+            >>> sorted(saved)[:3]
             ['baselines', 'clock_repairs', 'corrupt_notice']
         """
-        repairs = self.account_repairs
-        if repairs == _NO_ACCOUNT_REPAIRS:
-            return self.model_dump(mode="json", exclude={"account_repairs"})
-        left_out: dict[str, Any] = {
-            key: True for key, held in (("wedges", repairs.wedges), ("presence", repairs.presence)) if not held
-        }
-        records = {account: _left_out_of(record) for account, record in repairs.records.items()}
-        if any(records.values()):
-            left_out["records"] = {account: keys for account, keys in records.items() if keys}
-        return self.model_dump(mode="json", exclude={"account_repairs": left_out})
+        left_out: dict[str, Any] = {"db_corrupt_notice": True} if self.db_corrupt_notice is None else {}
+        left_out["account_repairs"] = _repairs_left_out(self.account_repairs)
+        return self.model_dump(mode="json", exclude=left_out)
 
     @model_validator(mode="after")
     def _one_record_per_key(self) -> StateDocument:
@@ -408,6 +404,19 @@ class StateDocument(_Stored, frozen=True, extra="forbid"):
         return self
 
 
+def _repairs_left_out(repairs: AccountRepairsDoc) -> dict[str, Any] | bool:
+    """What of ``account_repairs`` the saved form leaves out: all of it while it is empty."""
+    if repairs == _NO_ACCOUNT_REPAIRS:
+        return True
+    left_out: dict[str, Any] = {
+        key: True for key, held in (("wedges", repairs.wedges), ("presence", repairs.presence)) if not held
+    }
+    records = {account: _left_out_of(record) for account, record in repairs.records.items()}
+    if any(records.values()):
+        left_out["records"] = {account: keys for account, keys in records.items() if keys}
+    return left_out
+
+
 def document_of(state: StoredState) -> StateDocument:
     """The document that stores ``state``.
 
@@ -444,6 +453,7 @@ def document_of(state: StoredState) -> StateDocument:
         },
         message_floors={name: _floor_doc(state.message_floors[name]) for name in sorted(state.message_floors)},
         account_repairs=_account_repairs_doc(state.account_repairs),
+        db_corrupt_notice=_notice_doc(state.db_corrupt_notice),
     )
 
 
@@ -479,6 +489,7 @@ def state_of(document: StateDocument) -> StoredState:
         clock_repairs={device_id: _clock_repair(doc) for device_id, doc in document.clock_repairs.items()},
         message_floors={name: _floor(doc) for name, doc in document.message_floors.items()},
         account_repairs=_account_repairs(document.account_repairs),
+        db_corrupt_notice=_notice(document.db_corrupt_notice),
     )
 
 
diff --git a/src/soundtouch_watchdog/adapters/store/sqlite.py b/src/soundtouch_watchdog/adapters/store/sqlite.py
index 17106d6..d082ec7 100644
--- a/src/soundtouch_watchdog/adapters/store/sqlite.py
+++ b/src/soundtouch_watchdog/adapters/store/sqlite.py
@@ -21,6 +21,10 @@ Errors: every refusal SQLite reports, in :meth:`WatchdogDb.open` and in every me
 :meth:`WatchdogDb.close`, or from another thread) is a bug, not a fault of the store, and stays
 ``sqlite3.ProgrammingError``.
 
+Damage: :func:`set_aside_if_damaged` runs SQLite's ``quick_check`` over the file at ``serve``'s
+start and moves a damaged file aside, with its ``-wal`` and ``-shm``, so :meth:`WatchdogDb.open`
+creates a new one. A file that is only busy is no damage: it is left for the open to report.
+
 Memory: :meth:`WatchdogDb.write_round` holds the one round it is given, :meth:`WatchdogDb.record_wifi_set`
 the one set; :meth:`WatchdogDb.wifi_speakers` and :meth:`WatchdogDb.device_ids` hold one entry per
 speaker, bounded by the speakers sampled within the retention window. Retention and vacuum run
@@ -32,6 +36,7 @@ it restarts it.
 
 from __future__ import annotations
 
+import contextlib
 import dataclasses
 import os
 import sqlite3
@@ -70,6 +75,7 @@ __all__ = [
     "WatchdogDb",
     "fault_of",
     "require_sqlite",
+    "set_aside_if_damaged",
 ]
 
 #: The database's file name in ``serve``'s state directory.
@@ -184,6 +190,87 @@ def _translated() -> Generator[None]:
         raise WifiStoreError(exception_text(error), fault=fault_of(error)) from error
 
 
+def set_aside_if_damaged(path: Path, *, now: int, busy_timeout_ms: int = 5000) -> Path | None:
+    """Move the database aside, with its ``-wal`` and ``-shm``, when SQLite's ``quick_check`` finds it damaged.
+
+    The check opens the file that is there and never creates one. Damage is a first ``quick_check``
+    row other than ``ok``, or an open or check that SQLite refuses as no database or a corrupt one
+    (:attr:`~soundtouch_watchdog.domain.errors.StoreFault.DAMAGED`). A lock held past
+    ``busy_timeout_ms``, a missing file and every other refusal are no damage: the file stays, and
+    the open after the check reports what is wrong. The connection is closed before anything moves,
+    and its close writes nothing into the file: a ``-wal`` stays as it was, beside a sound file too
+    (the next open reads it).
+
+    The damaged file goes to ``<name>.corrupt-<now>`` as the state file's copy is named (``-1``,
+    ``-2`` ... after it when that name is taken), and its ``-wal`` and ``-shm`` to the same name with
+    their own suffix after it, since SQLite pairs a database with its ``-wal`` by name alone.
+
+    Memory: one ``quick_check`` row, whatever the file's size.
+
+    Args:
+        path: The database file.
+        now: Epoch seconds the moved file's name carries.
+        busy_timeout_ms: How long the check waits for a lock another connection holds.
+
+    Returns:
+        Where the damaged file now lies; ``None`` when nothing was moved.
+
+    Raises:
+        OSError: A rename was refused; whatever moved before it stays moved.
+    """
+    if not _damaged(path, timeout_s=busy_timeout_ms / 1000):
+        return None
+    return _moved_aside(path, found_at=now)
+
+
+def _damaged(path: Path, *, timeout_s: float) -> bool:
+    """SQLite's ``quick_check`` finds ``path`` damaged; ``False`` for a file it could not judge."""
+    # as_uri() percent-encodes the path; mode=rw opens only the file that is there.
+    uri = f"{path.resolve().as_uri()}?mode=rw"
+    try:
+        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=timeout_s, autocommit=True)) as connection:
+            # The last connection's close would checkpoint the -wal into the file and delete it, a
+            # damaged one's too: the -wal must reach the moved-aside name as it was.
+            # setconfig() switches the option on unless told otherwise.
+            connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE)
+            row = connection.execute("PRAGMA quick_check").fetchone()
+    except sqlite3.Error as error:
+        return fault_of(error) is StoreFault.DAMAGED
+    return row is None or row[0] != "ok"
+
+
+_COMPANIONS = ("-wal", "-shm")
+
+
+def _moved_aside(path: Path, *, found_at: int) -> Path:
+    """Move ``path`` and whichever of its ``-wal`` and ``-shm`` exist to one free ``.corrupt-`` name."""
+    target = _free_name(path, found_at=found_at)
+    # The -wal first: SQLite would replay a -wal left beside the new file into it, and an
+    # interrupted move must leave the damaged file without its -wal, never a new file with it.
+    for suffix in _COMPANIONS:
+        with contextlib.suppress(FileNotFoundError):
+            path.with_name(path.name + suffix).rename(target.with_name(target.name + suffix))
+    path.rename(target)
+    return target
+
+
+def _free_name(path: Path, *, found_at: int) -> Path:
+    """The first ``.corrupt-`` name under which neither the file nor its ``-wal`` or ``-shm`` exist."""
+    # A rename overwrites what it lands on: a second damage within the second must not replace the first.
+    stamp = f"{path.name}.corrupt-{found_at}"
+    target = path.with_name(stamp)
+    attempt = 0
+    while _taken(target):
+        attempt += 1
+        target = path.with_name(f"{stamp}-{attempt}")
+    return target
+
+
+def _taken(target: Path) -> bool:
+    names = (target.name, *(target.name + suffix for suffix in _COMPANIONS))
+    return any(os.path.lexists(target.with_name(name)) for name in names)
+
+
 def require_sqlite(version_info: tuple[int, int, int]) -> None:
     """Refuse an SQLite library older than :data:`SQLITE_FLOOR`.
 
diff --git a/src/soundtouch_watchdog/application/install_service.py b/src/soundtouch_watchdog/application/install_service.py
index 86d7edc..5014ba6 100644
--- a/src/soundtouch_watchdog/application/install_service.py
+++ b/src/soundtouch_watchdog/application/install_service.py
@@ -195,6 +195,10 @@ class InstallOutcome:
         stood_before: What a check after a pass since the start still reported of those, about
             the same notifier or corrupt file (:data:`~.install_verdict.STANDING_KINDS`), which
             does not fail the install, also beside a problem that did.
+        never_blocking: What the last check made reported of
+            :data:`~.install_verdict.NEVER_BLOCKING_KINDS` (the check after the start when there
+            was one, else the check before it), so a line both reported is shown once; it never
+            fails the install.
         summary: The outcome's last line: ``verified``, ``installed, not yet run (first pass
             pending)``, or the failure.
     """
@@ -207,6 +211,7 @@ class InstallOutcome:
     problems: tuple[str, ...] = ()
     before_start: tuple[str, ...] = ()
     stood_before: tuple[str, ...] = ()
+    never_blocking: tuple[str, ...] = ()
     summary: str = ""
 
 
@@ -354,7 +359,9 @@ def install_checked(
     unit = _write(plan.unit, files=ports.files, same=lambda data: unit_settings_match(data, plan.unit.text))
     # Judged before the reload: what the check said of earlier passes is reported on every path after it.
     before = judge_before_start(run, plan=plan)
-    done = InstallOutcome(plan=plan, written=(unit, dropin), before_start=before.noted)
+    done = InstallOutcome(
+        plan=plan, written=(unit, dropin), before_start=before.noted, never_blocking=before.never_blocking
+    )
     failed = systemctl_failure(ports.systemctl("daemon-reload", timeout_s=request.command_timeout_s), "daemon-reload")
     if failed is not None:
         return _with(done, failed)
@@ -380,7 +387,10 @@ def install_checked(
     # kill) can no longer land inside the floored second that counts as "since the start".
     started_at = ports.clock()
     after = _verified_after_start(plan, before=run, request=request, ports=ports, started_at=started_at)
-    return _with(dataclasses.replace(done, started=True, stood_before=after.noted), after)
+    # The check after the start replaces the one before it as what never blocks: it is the newer
+    # word on the same notice, so a line both reported is shown once.
+    started = dataclasses.replace(done, started=True, stood_before=after.noted, never_blocking=after.never_blocking)
+    return _with(started, after)
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
diff --git a/src/soundtouch_watchdog/application/install_verdict.py b/src/soundtouch_watchdog/application/install_verdict.py
index ca58208..f36ee8b 100644
--- a/src/soundtouch_watchdog/application/install_verdict.py
+++ b/src/soundtouch_watchdog/application/install_verdict.py
@@ -35,6 +35,15 @@ when they were left:
   the start began since the start. A stale last pass reaches a pass since the start only through
   such a new streak (a completed pass freshens it), and that streak fails the install on its own.
 
+Problems of :data:`NEVER_BLOCKING_KINDS` are reported and never fail an install, before the start
+or after it: a damaged Wi-Fi sample database that ``serve``'s start moved aside, whose notice no
+message has delivered yet. The sites' updater rolls a release back when its install fails, and a
+rollback cannot repair a database. Each verdict is judged as if the check had not reported them
+(a run whose only problems they are reads as one with nothing to say, exit 0), and their lines
+are kept apart in :attr:`Judged.never_blocking`, beside a blocking problem too: they are neither
+what earlier passes left nor what stood before the install (the database may have been found at
+this very start).
+
 After the start nothing is verified before a pass has run since it either: a report with nothing to
 say about a state whose last pass is an earlier process's says nothing about what was just
 installed (a notifier ``self-check`` cannot test), so it is "not yet run" with
@@ -77,6 +86,7 @@ if TYPE_CHECKING:
 __all__ = [
     "EXIT_CODES",
     "HISTORY_KINDS",
+    "NEVER_BLOCKING_KINDS",
     "NOT_YET_RUN_SUMMARY",
     "PENDING_AFTER_AN_EARLIER_SERVE",
     "PENDING_SINCE_START",
@@ -118,6 +128,12 @@ HISTORY_KINDS = frozenset(
 )
 
 
+#: Problems reported and never failing an install, before or after the start. A damaged Wi-Fi
+#: sample database moved aside (``db-corrupt-not-reported``) is one: the updater rolls a release
+#: back when its install fails, and a rollback cannot repair the database (backlog [56]'s class).
+NEVER_BLOCKING_KINDS = frozenset({ProblemKind.DB_CORRUPT_NOT_REPORTED.value})
+
+
 def _notifier_named(problem: CheckedProblem, _run: SelfCheckRun) -> str | None:
     return problem.notifier
 
@@ -177,9 +193,12 @@ class Judged:
         exit_code: The verdict's exit code: one of :data:`EXIT_CODES`.
         problems: The failure's lines, or what is still pending.
         summary: The outcome's last line.
-        noted: What was reported and did not block: before the start, what the check reported
-            about earlier passes; after a pass since the start, the history problems that stood
-            before the install (the check before the start reported the same ones).
+        noted: What was reported about earlier passes and did not block: before the start, what
+            the check reported about earlier passes; after a pass since the start, the history
+            problems that stood before the install (the check before the start reported the same
+            ones).
+        never_blocking: The lines of every problem of :data:`NEVER_BLOCKING_KINDS` the check
+            reported, before or after the start, whatever else it found.
     """
 
     verification: Verification
@@ -187,6 +206,7 @@ class Judged:
     problems: tuple[str, ...]
     summary: str
     noted: tuple[str, ...] = ()
+    never_blocking: tuple[str, ...] = ()
 
 
 def judge_before_start(run: SelfCheckRun, *, plan: InstallPlan) -> Judged:
@@ -197,8 +217,14 @@ def judge_before_start(run: SelfCheckRun, *, plan: InstallPlan) -> Judged:
         plan: The install it checked.
 
     Returns:
-        The verdict; :attr:`Judged.noted` holds the history lines, whatever else blocked.
+        The verdict; :attr:`Judged.noted` holds the history lines and
+        :attr:`Judged.never_blocking` the never-blocking ones, whatever else blocked.
     """
+    never, rest = _split_never_blocking(run)
+    return _noting(never, _judged_before_start(rest, plan=plan))
+
+
+def _judged_before_start(run: SelfCheckRun, *, plan: InstallPlan) -> Judged:
     unusable = _unusable(run, plan=plan)
     if unusable is not None:
         return unusable
@@ -230,8 +256,16 @@ def judge_after_start(
 
     Returns:
         The verdict; strict once a pass has completed since the start but for what stood before
-        the install (:attr:`Judged.noted`), and never verified before.
+        the install (:attr:`Judged.noted`) and what never blocks (:attr:`Judged.never_blocking`),
+        and never verified before.
     """
+    never, rest = _split_never_blocking(run)
+    return _noting(never, _judged_after_start(rest, before=before, plan=plan, started_at=started_at, now=now))
+
+
+def _judged_after_start(
+    run: SelfCheckRun, *, before: SelfCheckRun, plan: InstallPlan, started_at: float, now: float
+) -> Judged:
     unusable = _unusable(run, plan=plan)
     if unusable is not None:
         return unusable
@@ -322,8 +356,8 @@ def with_unit_status(
     status = read_unit_status(shown, unit_name=unit_name)
     if isinstance(status, Judged):
         if judged.verification is not Verification.FAILED:
-            # What stood before the install stays reported beside the could-not-tell.
-            return dataclasses.replace(status, noted=judged.noted)
+            # What stood before the install and what never blocks stay reported beside the could-not-tell.
+            return dataclasses.replace(status, noted=judged.noted, never_blocking=judged.never_blocking)
         return dataclasses.replace(judged, problems=(*judged.problems, *status.problems))
     failure = unit_failure(unit_name, status, baseline=baseline)
     if failure is None:
@@ -360,12 +394,16 @@ def not_started(before: Judged) -> Judged:
 
 
 def wait_ran_out(judged: Judged, *, wait_s: float) -> Judged:
-    """``--wait`` is spent and the install is still pending: a failure (1) naming what is pending."""
+    """``--wait`` is spent and the install is still pending: a failure (1) naming what is pending.
+
+    What never blocks stays reported: a pending check reports it as any other does.
+    """
     return Judged(
         verification=Verification.FAILED,
         exit_code=_PROBLEMS,
         problems=judged.problems,
         summary=f"failed: not verified within --wait {wait_s:g} s; still pending: " + "; ".join(judged.problems),
+        never_blocking=judged.never_blocking,
     )
 
 
@@ -433,6 +471,27 @@ def _stands(problem: CheckedProblem, *, run: SelfCheckRun, stood: frozenset[_Sub
     return subject is not None and subject in stood
 
 
+def _split_never_blocking(run: SelfCheckRun) -> tuple[tuple[CheckedProblem, ...], SelfCheckRun]:
+    """The problems of :data:`NEVER_BLOCKING_KINDS`, and ``run`` as it would read without them.
+
+    ``self-check`` exits 1 for any problem, so a run whose only problems they are reads as one
+    that found nothing (exit 0); any other exit code stays, its finding being another's.
+    """
+    never = tuple(problem for problem in run.problems if problem.kind in NEVER_BLOCKING_KINDS)
+    if not never:
+        return (), run
+    rest = tuple(problem for problem in run.problems if problem.kind not in NEVER_BLOCKING_KINDS)
+    code = _VERIFIED if run.exit_code == _PROBLEMS and not rest else run.exit_code
+    return never, dataclasses.replace(run, problems=rest, exit_code=code)
+
+
+def _noting(never: tuple[CheckedProblem, ...], judged: Judged) -> Judged:
+    """``judged`` with the never-blocking lines in their own field."""
+    if not never:
+        return judged
+    return dataclasses.replace(judged, never_blocking=_lines(never))
+
+
 def _split_history(run: SelfCheckRun) -> tuple[tuple[CheckedProblem, ...], SelfCheckRun]:
     history = tuple(problem for problem in run.problems if problem.kind in HISTORY_KINDS)
     rest = tuple(problem for problem in run.problems if problem.kind not in HISTORY_KINDS)
diff --git a/src/soundtouch_watchdog/application/self_check.py b/src/soundtouch_watchdog/application/self_check.py
index c0a9aba..27137ff 100644
--- a/src/soundtouch_watchdog/application/self_check.py
+++ b/src/soundtouch_watchdog/application/self_check.py
@@ -28,7 +28,8 @@ see whether the watchdog is alive. So it judges the user it runs as, and changes
   program and the ``ssh-keygen`` that goes with it (:class:`~.ports.Which`), naming what needs
   them; otherwise neither is looked for, as ``serve`` never runs them then.
 * What the state says: the last completed pass and its age against the site interval, a failing
-  streak and whether it was reported, a corrupt notice no message carried yet, the alert keys that
+  streak and whether it was reported, a corrupt notice no message carried yet (the state file's,
+  and the Wi-Fi sample database's, each its own problem kind), the alert keys that
   are alerting, the notifiers that keep failing, and the account repair: whether it is latched off
   for the site, a repair the state holds as in progress, and the speakers a repair still waits to
   judge. A repair in progress is shown as the file holds it: only a holder of the state lock turns
@@ -134,6 +135,8 @@ class ProblemKind(StrEnum):
     LAST_COMPLETED_STALE = "last-pass-stale"
     PASSES_FAILING = "passes-failing"
     CORRUPT_NOT_REPORTED = "corrupt-not-reported"
+    #: A damaged Wi-Fi sample database serve's start moved aside that no message has reported yet.
+    DB_CORRUPT_NOT_REPORTED = "db-corrupt-not-reported"
     NOTIFIER_FAILING = "notifier-failing"
     #: Every message is switched off for every configured notifier: serve would send nothing.
     SENDS_NOTHING = "sends-nothing"
@@ -353,6 +356,8 @@ class StateSummary:
             what its stop is sized for after a restart.
         account_repair: The latch and the repairs not ended, as the file holds them.
         short_presence: The short repair's presence history; ``None`` while ``short`` is not listed.
+        db_corrupt_notice: A damaged Wi-Fi sample database moved aside that no delivered message
+            has reported yet.
     """
 
     last_pass_at: int | None
@@ -365,6 +370,7 @@ class StateSummary:
     known_speakers: tuple[DeviceRef, ...] = ()
     account_repair: AccountRepairState = field(default_factory=AccountRepairState)
     short_presence: ShortPresence | None = None
+    db_corrupt_notice: CorruptNotice | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -564,6 +570,7 @@ def _summary(stored: StoredState, *, config: SelfCheckConfig, now: int) -> State
             stored.account_repairs, width=pass_ending_width(stored, shortest=config.account_ending_chars)
         ),
         short_presence=_short_presence(stored) if config.short_listed else None,
+        db_corrupt_notice=stored.db_corrupt_notice,
     )
 
 
@@ -628,11 +635,25 @@ def _state_problems(summary: StateSummary, *, config: SelfCheckConfig) -> list[P
         told = "reported to you" if failing.streak_reported else "not reported yet"
         message = f"{failing.consecutive} pass(es) failed in a row ({told})"
         problems.append(Problem(ProblemKind.PASSES_FAILING, message))
+    problems.extend(_notice_problems(summary))
+    for name, streak in summary.notifier_streaks.items():
+        message = f"the {name} notifier failed {streak.failures} delivery(ies) in a row; last: {streak.last_reason}"
+        problems.append(Problem(ProblemKind.NOTIFIER_FAILING, message, notifier=name))
+    return problems
+
+
+def _notice_problems(summary: StateSummary) -> list[Problem]:
+    """A corrupt state file and a damaged database no message has reported yet, each its own kind."""
+    problems: list[Problem] = []
     notice = summary.corrupt_notice
     if notice is not None:
         message = f"the state file was corrupt and was moved aside to {notice.moved_to}; no message has reported it yet"
         problems.append(Problem(ProblemKind.CORRUPT_NOT_REPORTED, message))
-    for name, streak in summary.notifier_streaks.items():
-        message = f"the {name} notifier failed {streak.failures} delivery(ies) in a row; last: {streak.last_reason}"
-        problems.append(Problem(ProblemKind.NOTIFIER_FAILING, message, notifier=name))
+    db_notice = summary.db_corrupt_notice
+    if db_notice is not None:
+        message = (
+            f"the Wi-Fi sample database was corrupt and was moved aside to {db_notice.moved_to} with its -wal and "
+            "-shm files; no message has reported it yet"
+        )
+        problems.append(Problem(ProblemKind.DB_CORRUPT_NOT_REPORTED, message))
     return problems
diff --git a/src/soundtouch_watchdog/application/serve.py b/src/soundtouch_watchdog/application/serve.py
index e6bce19..47eee50 100644
--- a/src/soundtouch_watchdog/application/serve.py
+++ b/src/soundtouch_watchdog/application/serve.py
@@ -66,6 +66,15 @@ The watchdog tells its owner it lives (C1 decision 2, plan decisions 7 to 9):
   that raises counts as failed, :func:`~.delivery.deliver_each`), the loop raises
   :class:`~..domain.errors.StartMessageUndeliveredError` having recorded nothing: a watchdog that
   cannot alert must not run quietly.
+* While Wi-Fi sampling is on (:attr:`ServePorts.check_wifi_db`), the start checks the sample
+  database under the state lock, right after it loads the state and before the sampler opens the
+  file. A damaged database is moved aside by the check, and its notice is saved in the state
+  (:attr:`~.state.StoredState.db_corrupt_notice`) with the rest of the start's save. It is
+  reported beside a corrupt state file, in its own words, through the same ``corrupt_state``
+  switch, and settled exactly as that notice is: the start message names it, every pass's message
+  carries it until a notifier that carries ``corrupt_state`` took it, and one no notifier carries
+  is logged as a warning and settled. A check that raises is a warning, never a failed start: the
+  sampler's own open then meets what is wrong.
 * At ``ServeConfig.failing_passes_reported_at`` passes in a row that raise, ONE message names the latest
   error (every URL in it cut to its host). A streak is named by the moment its first failing pass
   started, and the report's mark names the streak it was delivered for, so a mark never stands
@@ -157,13 +166,14 @@ from .delivery import deliver_each
 from .floor_gate import FloorPolicy, floors_after, gate
 from .pass_guard import LOCK_WAIT_SLICE_S, PassGuard, ProcessDeadline, SiteWaves
 from .site import speaker_waves
-from .state import FailingPasses
+from .state import CorruptNotice, FailingPasses
 from .watch_pass import PassKind, fallback_devices, log_pass, run_pass
 from .wedge_repair import WedgePorts
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Collection, Mapping
     from contextlib import AbstractContextManager
+    from pathlib import Path
 
     from ..domain.account_repair import RepairLatch
     from ..domain.digest import Message
@@ -176,7 +186,7 @@ if TYPE_CHECKING:
     from .pass_guard import DeadlineBudget, StateLock
     from .ports import Clock, ClockSetter, Heartbeat, KeyPresser, Notifier, PresetStorer, RepairWriter, StateStore
     from .site import SiteAccess
-    from .state import CorruptNotice, StoredState
+    from .state import StoredState
     from .watch_pass import PassConfig, PassOutcome
 
 __all__ = [
@@ -284,6 +294,9 @@ class ServePorts:
         preset_storer: Stores a preset on a speaker's own button inside a pass (a ``short`` plan,
             :mod:`.account_repair`); ``None`` unless the short repair is live, and then each pass
             stores nothing.
+        check_wifi_db: Checks the Wi-Fi sample database at the start and moves a damaged one
+            aside, given the clock's reading to name it by; returns where it moved it, or ``None``.
+            ``None`` while sampling is off: a site that does not sample never opens or checks the file.
     """
 
     open_site: Callable[[], AbstractContextManager[SiteAccess]]
@@ -297,6 +310,7 @@ class ServePorts:
     repair_writer: RepairWriter | None = None
     key_presser: KeyPresser | None = None
     preset_storer: PresetStorer | None = None
+    check_wifi_db: Callable[[int], Path | None] | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -320,12 +334,20 @@ class Carried:
     """What a pass's message carried about the watchdog itself, beside the pass's digest.
 
     Attributes:
-        notice: The corrupt notice it reported; ``None`` when it reported none.
+        notice: The corrupt state file's notice it reported; ``None`` when it reported none.
         recovery: It said that passes complete again, after a reported failing streak.
+        db_notice: The damaged Wi-Fi sample database's notice it reported; ``None`` when it
+            reported none.
     """
 
     notice: CorruptNotice | None = None
     recovery: bool = False
+    db_notice: CorruptNotice | None = None
+
+    @property
+    def corrupt(self) -> bool:
+        """It reported a corrupt notice, the state file's or the database's."""
+        return self.notice is not None or self.db_notice is not None
 
 
 def _taken(delivery: Delivery | None) -> frozenset[str]:
@@ -336,7 +358,7 @@ def _due(outcome: PassOutcome, carried: Carried) -> DueParts:
     return DueParts(
         recoveries=frozenset(outcome.folded.recoveries),
         first_pass=outcome.first_pass_summary_since is not None,
-        corrupt=carried.notice is not None,
+        corrupt=carried.corrupt,
         recovered=carried.recovery,
         clock_repairs=frozenset(report.key for report in outcome.clock_reports),
         account_repairs=frozenset(report.key for report in outcome.account_reports),
@@ -398,6 +420,7 @@ def recorded_state(
     failing: FailingPasses,
     notice: CorruptNotice | None = None,
     floors: Mapping[str, MessageFloor] | None = None,
+    db_notice: CorruptNotice | None = None,
 ) -> StoredState:
     """The state as loaded for the record, with this pass's delivery recorded over it.
 
@@ -405,9 +428,10 @@ def recorded_state(
     (:func:`~..domain.policy.record_delivery`); the pass's own keys are never written back. The
     notifier health learns each outcome (as :func:`started_state` does). Each part is settled when
     one notifier that carried it took it, or at once when no notifier carries it: alerts and
-    recoveries by their delivery marks, a first-pass summary by the name it was due under, a
-    corrupt notice by compare and clear, a repair report by compare and mark (only the stored
-    record of the repair it carried: :func:`~..domain.clock_report.mark_reported`,
+    recoveries by their delivery marks, a first-pass summary by the name it was due under, each
+    corrupt notice (the state file's, the database's) by compare and clear, a repair report by
+    compare and mark (only the stored record of the repair it carried:
+    :func:`~..domain.clock_report.mark_reported`,
     :func:`~..domain.account_report.mark_account_reported`). The failing
     passes are the loop's own, written whole: the loop is their only writer, and it decides them;
     so are the message floors.
@@ -421,9 +445,10 @@ def recorded_state(
         configured: The name of every configured notifier.
         at: The Clock's reading once the message was delivered.
         failing: The failing passes as the loop knows them once this pass completed.
-        notice: The corrupt notice the message carried; ``None`` when it carried none.
+        notice: The corrupt state file's notice the message carried; ``None`` when it carried none.
         floors: Each notifier's floor as the loop knows it after this send; ``None`` keeps the
             loaded ones.
+        db_notice: The damaged database's notice the message carried; ``None`` when it carried none.
 
     Returns:
         The state to save.
@@ -441,8 +466,8 @@ def recorded_state(
         state = _learnt(state, delivery, configured=configured)
     if settled.first_pass and outcome.first_pass_summary_since is not None:
         state = state.first_pass_summary_delivered(due_since=outcome.first_pass_summary_since)
-    if settled.corrupt and notice is not None:
-        state = state.corrupt_notice_delivered(notice)
+    if settled.corrupt:
+        state = _corrupt_delivered(state, notice=notice, db_notice=db_notice)
     if settled.clock_repairs:
         state = dataclasses.replace(state, clock_repairs=mark_reported(state.clock_repairs, settled.clock_repairs))
     if settled.account_repairs:
@@ -462,23 +487,25 @@ def started_state(
     configured: Collection[str],
     notice: CorruptNotice | None = None,
     floors: Mapping[str, MessageFloor] | None = None,
+    db_notice: CorruptNotice | None = None,
 ) -> StoredState:
     """The state as loaded for the start's record, with the start message's delivery recorded over it.
 
     The notifier health learns each outcome by the rule a pass's record uses
     (:func:`recorded_state`): a notifier that took its message loses its failing streak, one that
-    failed adds one to it, one that was sent nothing keeps its streak. A settled corrupt notice
-    is cleared by compare and clear, and the message floors are the loop's, written whole. Nothing
-    else changes: the start ran no pass.
+    failed adds one to it, one that was sent nothing keeps its streak. Settled corrupt notices
+    (the state file's, the database's) are cleared by compare and clear, and the message floors
+    are the loop's, written whole. Nothing else changes: the start ran no pass.
 
     Args:
         loaded: The state loaded under the lock taken again for the record.
         delivery: What the notifiers did with their start messages; ``None`` when none was sent.
         settled: What the delivery settled: whether the corrupt notice is.
         configured: The name of every configured notifier.
-        notice: The corrupt notice the start was to report; ``None`` when there was none.
+        notice: The corrupt state file's notice the start was to report; ``None`` when there was none.
         floors: Each notifier's floor as the loop knows it after the start; ``None`` keeps the
             loaded ones.
+        db_notice: The damaged database's notice the start was to report; ``None`` when there was none.
 
     Returns:
         The state to save.
@@ -486,8 +513,19 @@ def started_state(
     state = loaded if delivery is None else _learnt(loaded, delivery, configured=configured)
     if floors is not None:
         state = dataclasses.replace(state, message_floors=floors)
-    if settled.corrupt and notice is not None:
+    if settled.corrupt:
+        state = _corrupt_delivered(state, notice=notice, db_notice=db_notice)
+    return state
+
+
+def _corrupt_delivered(
+    state: StoredState, *, notice: CorruptNotice | None, db_notice: CorruptNotice | None
+) -> StoredState:
+    # One switch carries both notices, so one settlement clears both, each only if it is the one sent.
+    if notice is not None:
         state = state.corrupt_notice_delivered(notice)
+    if db_notice is not None:
+        state = state.db_corrupt_notice_delivered(db_notice)
     return state
 
 
@@ -550,12 +588,18 @@ class _Schedule:
 
 @dataclass(frozen=True, slots=True, kw_only=True)
 class _Opening:
-    # What the start read: whether it could, when the last pass completed, a corrupt notice
-    # no delivered message has reported yet, and the account repair latch.
+    # What the start read: whether it could, when the last pass completed, the corrupt notices
+    # (the state file's, the database's) no delivered message has reported yet, and the account
+    # repair latch.
     read: bool
     last_pass_at: int | None = None
     notice: CorruptNotice | None = None
     latch: RepairLatch | None = None
+    db_notice: CorruptNotice | None = None
+
+    @property
+    def carried(self) -> Carried:
+        return Carried(notice=self.notice, db_notice=self.db_notice)
 
 
 def _require_routed_like_ported(ports: ServePorts, config: ServeConfig) -> None:
@@ -710,9 +754,11 @@ class ServeLoop:
         try:
             with guard.hold():
                 loaded = store.load()
-                pruned = loaded.notifier_health.after({}, configured=self._configured)
-                if pruned != loaded.notifier_health:
-                    store.save(dataclasses.replace(loaded, notifier_health=pruned))
+                opened = self._db_checked(loaded)
+                pruned = opened.notifier_health.after({}, configured=self._configured)
+                opened = dataclasses.replace(opened, notifier_health=pruned)
+                if opened != loaded:
+                    store.save(opened)
                 self._failing = loaded.failing_passes.live(last_pass_at=loaded.watch.last_pass_at)
                 self._floors = dict(loaded.message_floors)
                 self._site = self._known_site(loaded)
@@ -734,7 +780,35 @@ class ServeLoop:
             last_pass_at=loaded.watch.last_pass_at,
             notice=loaded.corrupt_notice,
             latch=loaded.account_repairs.latch,
+            db_notice=opened.db_corrupt_notice,
+        )
+
+    def _db_checked(self, loaded: StoredState) -> StoredState:
+        # Under the state lock, before the sampler opens the file: a damaged database is moved
+        # aside and its notice joins the start's save. A check that fails is no reason not to
+        # start; the sampler's open meets the file as it is and reports it.
+        check = self._ports.check_wifi_db
+        if check is None:
+            return loaded
+        now = self._ports.clock.now()
+        try:
+            moved = check(now)
+        except Exception as exc:
+            logger.warning(
+                "serve start: the Wi-Fi sample database could not be checked; sampling's own open reports it: %s",
+                _describe(exc),
+                extra={"error": _describe(exc)},
+            )
+            return loaded
+        if moved is None:
+            return loaded
+        # The log keeps the move on record should the save of the notice fail below.
+        logger.warning(
+            "serve start: the Wi-Fi sample database was damaged and was moved aside to %s; a new one is started",
+            moved,
+            extra={"db_corrupt_moved_to": str(moved)},
         )
+        return dataclasses.replace(loaded, db_corrupt_notice=CorruptNotice(moved_to=moved, found_at=now))
 
     def _known_site(self, state: StoredState) -> SiteWaves:
         # Before its first pass a restarted serve knows the site only from the state: every
@@ -753,6 +827,7 @@ class ServeLoop:
             last_pass_at=opening.last_pass_at,
             state_read=opening.read,
             corrupt=_report(opening.notice),
+            db_corrupt=_report(opening.db_notice),
             repair_latch=""
             if opening.latch is None
             else latch_line(opening.latch, tz=passes.tz, words=passes.latch_words),
@@ -764,8 +839,9 @@ class ServeLoop:
         }
         gated = self._gate(routed)
         messages = gated.messages
-        due = DueParts(corrupt=opening.notice is not None)
-        self._log_uncarried_corrupt(opening.notice, where="serve start")
+        carried = opening.carried
+        due = DueParts(corrupt=carried.corrupt)
+        self._log_uncarried_corrupt(carried, where="serve start")
         delivery = None
         if messages:
             self._for_delivery(guard)
@@ -773,20 +849,27 @@ class ServeLoop:
         settled = settle(gated.routed, taken=_taken(delivery), due=due, held=gated.held)
         self._sent(gated, delivery, where="serve start", named=True)
         if delivery is not None or settled.anything or gated.held:
-            self._record_start(delivery, settled, opening.notice, guard)
+            self._record_start(delivery, settled, carried, guard)
 
-    def _log_uncarried_corrupt(self, notice: CorruptNotice | None, *, where: str) -> None:
+    def _log_uncarried_corrupt(self, carried: Carried, *, where: str) -> None:
         # A corrupt notice no notifier carries is settled without a message, so the log is the
-        # only place left that says the state file was lost.
-        if notice is None or self._config.passes.routing.carriers(MessagePart.CORRUPT_STATE):
+        # only place left that says the state file, or the database's samples, were lost.
+        if self._config.passes.routing.carriers(MessagePart.CORRUPT_STATE):
             return
-        logger.warning(
-            "%s: the state file was corrupt and was moved aside to %s; no notifier carries corrupt_state, "
-            "so no message reports it",
-            where,
-            notice.moved_to,
-            extra={"corrupt_moved_to": str(notice.moved_to)},
-        )
+        for notice, lost, extra_key in (
+            (carried.notice, "the state file", "corrupt_moved_to"),
+            (carried.db_notice, "the Wi-Fi sample database", "db_corrupt_moved_to"),
+        ):
+            if notice is None:
+                continue
+            logger.warning(
+                "%s: %s was corrupt and was moved aside to %s; no notifier carries corrupt_state, "
+                "so no message reports it",
+                where,
+                lost,
+                notice.moved_to,
+                extra={extra_key: str(notice.moved_to)},
+            )
 
     def _log_uncarried_repairs(self, outcome: PassOutcome) -> None:
         # A report no notifier carries is settled without a message, so the log is the only place
@@ -800,16 +883,20 @@ class ServeLoop:
         wedge = [f"{r.device_id} at {r.record.at}: {r.record.result.value}" for r in outcome.wedge_reports]
         _warn_unsent("wedge repair", "wedge_reports_unsent", wedge)
 
-    def _record_start(
-        self, delivery: Delivery | None, settled: Settled, notice: CorruptNotice | None, guard: PassGuard
-    ) -> None:
+    def _record_start(self, delivery: Delivery | None, settled: Settled, carried: Carried, guard: PassGuard) -> None:
         # The start message's outcomes teach the notifier health as a pass's do: the first start
         # after a notifier was fixed ends its streak even when the first pass has nothing to send.
         configured = self._configured
         floors = dict(self._floors)
         unrecorded = self._update(
             lambda state: started_state(
-                state, delivery, settled=settled, configured=configured, notice=notice, floors=floors
+                state,
+                delivery,
+                settled=settled,
+                configured=configured,
+                notice=carried.notice,
+                floors=floors,
+                db_notice=carried.db_notice,
             ),
             guard,
         )
@@ -823,7 +910,7 @@ class ServeLoop:
                 unrecorded,
             )
             return
-        again = "" if notice is None else "; the next message reports the corrupt notice again"
+        again = "; the next message reports the corrupt notice again" if carried.corrupt else ""
         logger.warning(
             "serve start: the start message was delivered, its delivery not recorded (the notifiers' health "
             "learns it from the next message%s): %s",
@@ -897,7 +984,7 @@ class ServeLoop:
         self._join(outcome.state.failing_passes)
         carried = self._owed(outcome)
         routed = self._with_notes(outcome.routed, carried)
-        self._log_uncarried_corrupt(carried.notice, where="pass")
+        self._log_uncarried_corrupt(carried, where="pass")
         self._log_uncarried_repairs(outcome)
         gated = self._gate(routed)
         messages = gated.messages
@@ -914,7 +1001,7 @@ class ServeLoop:
             # lags until the next save).
             self._failing = FailingPasses()
         self._record_and_beat(
-            outcome, delivery=delivery, settled=settled, guard=guard, notice=carried.notice, held=bool(gated.held)
+            outcome, delivery=delivery, settled=settled, guard=guard, carried=carried, held=bool(gated.held)
         )
 
     def _gate(self, routed: Mapping[str, Routed]) -> Gated:
@@ -943,7 +1030,7 @@ class ServeLoop:
         delivery: Delivery | None,
         settled: Settled,
         guard: PassGuard,
-        notice: CorruptNotice | None,
+        carried: Carried,
         held: bool = False,
     ) -> None:
         at = self._ports.clock.now()
@@ -951,7 +1038,7 @@ class ServeLoop:
         warning: str | None = None
         # A held message changed its notifier's floor, which is a mark to write too.
         if held or self._to_record(outcome, delivery=delivery, settled=settled):
-            warning = self._record(outcome, delivery=delivery, settled=settled, guard=guard, at=at, notice=notice)
+            warning = self._record(outcome, delivery=delivery, settled=settled, guard=guard, at=at, carried=carried)
             recorded = warning is None
         # Every part that was sent reached a notifier that carried it (decision 9); nothing due
         # counts as reached.
@@ -983,11 +1070,21 @@ class ServeLoop:
     def _owed(self, outcome: PassOutcome) -> Carried:
         # Memory decides whether a recovery is owed, never the state's copy: that copy may still
         # hold a mark a delivered recovery settled while the lock was busy.
-        return Carried(notice=outcome.state.corrupt_notice, recovery=self._failing.reported is not None)
+        state = outcome.state
+        return Carried(
+            notice=state.corrupt_notice,
+            recovery=self._failing.reported is not None,
+            db_notice=state.db_corrupt_notice,
+        )
 
     def _with_notes(self, routed: Mapping[str, Routed], carried: Carried) -> Mapping[str, Routed]:
         streak = self._failing.consecutive
-        notes = SelfNotes(corrupt=_report(carried.notice), recovered=carried.recovery, failed_in_a_row=streak)
+        notes = SelfNotes(
+            corrupt=_report(carried.notice),
+            recovered=carried.recovery,
+            failed_in_a_row=streak,
+            db_corrupt=_report(carried.db_notice),
+        )
         passes = self._config.passes
         switches = passes.routing.by_notifier
         return {
@@ -1003,7 +1100,7 @@ class ServeLoop:
         settled: Settled,
         guard: PassGuard,
         at: int,
-        notice: CorruptNotice | None,
+        carried: Carried,
     ) -> str | None:
         # None once recorded; else why not, for the pass's log line. The pass completed, so the
         # failing passes are saved as memory has them once it ended its streak.
@@ -1021,8 +1118,9 @@ class ServeLoop:
                         configured=self._configured,
                         at=at,
                         failing=failing,
-                        notice=notice,
+                        notice=carried.notice,
                         floors=self._floors,
+                        db_notice=carried.db_notice,
                     )
                 )
         except StateLockBusyError:
diff --git a/src/soundtouch_watchdog/application/state.py b/src/soundtouch_watchdog/application/state.py
index 295c166..1571d4e 100644
--- a/src/soundtouch_watchdog/application/state.py
+++ b/src/soundtouch_watchdog/application/state.py
@@ -28,11 +28,14 @@ __all__ = ["CorruptNotice", "FailingPasses", "FirstPassSummary", "StoredState"]
 
 @dataclass(frozen=True, slots=True)
 class CorruptNotice:
-    """A corrupt state file was moved aside, and no delivered message has said so yet.
+    """A corrupt file was moved aside, and no delivered message has said so yet.
+
+    The state file's (:attr:`StoredState.corrupt_notice`) or the Wi-Fi sample database's
+    (:attr:`StoredState.db_corrupt_notice`): which one, the slot that holds it says.
 
     Attributes:
         moved_to: Where the corrupt file now lies, for a person to look at.
-        found_at: Epoch seconds the store found it (the same epoch names ``moved_to``).
+        found_at: Epoch seconds it was found (the same epoch names ``moved_to``).
     """
 
     moved_to: Path
@@ -203,6 +206,9 @@ class StoredState:
             read-only copy.
         account_repairs: Each account's last account repair, the account views and the site latch.
             Only a holder of the state lock turns a record left ``in-progress`` into ``interrupted``.
+        db_corrupt_notice: A damaged Wi-Fi sample database ``serve``'s start moved aside, which
+            the next delivered message must report; cleared like ``corrupt_notice``, with
+            :meth:`db_corrupt_notice_delivered`.
     """
 
     watch: WatchState
@@ -215,6 +221,7 @@ class StoredState:
     clock_repairs: Mapping[str, ClockRepairRecord]
     message_floors: Mapping[str, MessageFloor]
     account_repairs: AccountRepairs
+    db_corrupt_notice: CorruptNotice | None
 
     def __post_init__(self) -> None:
         """Freeze the mappings: a caller editing its dict afterwards must not change the state."""
@@ -240,6 +247,7 @@ class StoredState:
             clock_repairs={},
             message_floors={},
             account_repairs=AccountRepairs.empty(),
+            db_corrupt_notice=None,
         )
 
     def corrupt_notice_delivered(self, notice: CorruptNotice) -> StoredState:
@@ -269,6 +277,31 @@ class StoredState:
             return self
         return dataclasses.replace(self, corrupt_notice=None)
 
+    def db_corrupt_notice_delivered(self, notice: CorruptNotice) -> StoredState:
+        """This state without its database notice, if it is the one a delivered message reported.
+
+        Compare and clear, as :meth:`corrupt_notice_delivered`: a newer notice, a database moved
+        aside again between the delivery and its record, stays until a message reports it too.
+
+        Args:
+            notice: The database notice the delivered message reported.
+
+        Returns:
+            The state without its database notice, or this state unchanged.
+
+        Examples:
+            >>> from pathlib import Path
+            >>> notice = CorruptNotice(moved_to=Path("watchdog.sqlite.corrupt-60"), found_at=60)
+            >>> waiting = dataclasses.replace(StoredState.fresh(), db_corrupt_notice=notice)
+            >>> waiting.db_corrupt_notice_delivered(notice).db_corrupt_notice is None
+            True
+            >>> waiting.db_corrupt_notice_delivered(CorruptNotice(moved_to=Path("x"), found_at=90)) == waiting
+            True
+        """
+        if self.db_corrupt_notice != notice:
+            return self
+        return dataclasses.replace(self, db_corrupt_notice=None)
+
     def first_pass_summary_delivered(self, *, due_since: int) -> StoredState:
         """This state with the first-pass summary settled, if it is the one a message delivered.
 
diff --git a/src/soundtouch_watchdog/domain/routing.py b/src/soundtouch_watchdog/domain/routing.py
index bfd7f6f..b7250aa 100644
--- a/src/soundtouch_watchdog/domain/routing.py
+++ b/src/soundtouch_watchdog/domain/routing.py
@@ -170,7 +170,8 @@ class Routed:
         alerts: The due alerts in it.
         recoveries: The due recoveries in it.
         first_pass: It carries the first-pass summary.
-        corrupt: It carries the corrupt-state notice.
+        corrupt: It carries the corrupt notices: the state file's, the Wi-Fi sample database's, or
+            both (one switch, ``corrupt_state``, carries both).
         recovered: It carries "passes complete again".
         clock_repairs: The clock repair reports in it, by attempt.
         account_repairs: The account repair reports in it, by repair.
@@ -197,7 +198,7 @@ class DueParts:
     Attributes:
         recoveries: The due recoveries.
         first_pass: The first-pass summary was due.
-        corrupt: A corrupt notice was due.
+        corrupt: A corrupt notice was due: the state file's, the Wi-Fi sample database's, or both.
         recovered: "Passes complete again" was due.
         clock_repairs: The owed clock repair reports, by attempt.
         account_repairs: The owed account repair reports, by repair.
@@ -221,7 +222,7 @@ class Settled:
         alerts: Alerts one notifier that carried them took.
         recoveries: Recoveries one carrier took, and those no notifier carries.
         first_pass: The first-pass summary is settled.
-        corrupt: The corrupt notice is settled.
+        corrupt: The corrupt notices are settled, the state file's and the Wi-Fi sample database's.
         recovered: "Passes complete again" is settled.
         clock_repairs: Clock repair reports one carrier took, and those no notifier carries.
         account_repairs: Account repair reports one carrier took, and those no notifier carries.
@@ -298,7 +299,7 @@ def route_digest(
 
 
 def route_start(switches: NotifierSwitches, *, start: Start, site: str, tz: tzinfo | None) -> Routed:
-    """One notifier's start message: the gap where ``start`` is on, the corrupt notice where it is carried.
+    """One notifier's start message: the gap where ``start`` is on, the corrupt notices where they are carried.
 
     Args:
         switches: The notifier's switches.
@@ -307,14 +308,15 @@ def route_start(switches: NotifierSwitches, *, start: Start, site: str, tz: tzin
         tz: The zone times are shown in; ``None`` for the host's own.
 
     Returns:
-        The message (``None`` when the notifier carries neither) and whether it reports the corrupt state.
+        The message (``None`` when the notifier carries neither) and whether it reports the corrupt
+        notices (the state file's, the database's, or both).
     """
-    corrupt = start.corrupt is not None and switches.carries(MessagePart.CORRUPT_STATE)
+    owed = SelfNotes(corrupt=start.corrupt, db_corrupt=start.db_corrupt)
+    corrupt = owed.troubled and switches.carries(MessagePart.CORRUPT_STATE)
     if switches.carries(MessagePart.START):
         return Routed(message=compose_start(start, site=site, tz=tz, report_corrupt=corrupt), corrupt=corrupt)
     if corrupt:
-        notes = SelfNotes(corrupt=start.corrupt)
-        return Routed(message=with_self_notes(None, notes=notes, site=site, tz=tz), corrupt=True)
+        return Routed(message=with_self_notes(None, notes=owed, site=site, tz=tz), corrupt=True)
     return Routed(message=None)
 
 
@@ -333,11 +335,16 @@ def with_routed_notes(
     Returns:
         The notifier's message with its notes, and which notes it carries.
     """
-    corrupt = notes.corrupt if switches.carries(MessagePart.CORRUPT_STATE) else None
+    carried = switches.carries(MessagePart.CORRUPT_STATE)
     recovered = notes.recovered and switches.carries_recovered_note()
-    kept = SelfNotes(corrupt=corrupt, recovered=recovered, failed_in_a_row=notes.failed_in_a_row)
+    kept = SelfNotes(
+        corrupt=notes.corrupt if carried else None,
+        recovered=recovered,
+        failed_in_a_row=notes.failed_in_a_row,
+        db_corrupt=notes.db_corrupt if carried else None,
+    )
     message = with_self_notes(routed.message, notes=kept, site=site, tz=tz)
-    return replace(routed, message=message, corrupt=corrupt is not None, recovered=recovered)
+    return replace(routed, message=message, corrupt=kept.troubled, recovered=recovered)
 
 
 def with_routed_repairs(
diff --git a/src/soundtouch_watchdog/domain/self_report.py b/src/soundtouch_watchdog/domain/self_report.py
index 9415e5f..4c56de5 100644
--- a/src/soundtouch_watchdog/domain/self_report.py
+++ b/src/soundtouch_watchdog/domain/self_report.py
@@ -1,4 +1,4 @@
-"""The watchdog's messages about itself: its start, failing passes, their end, a lost state, a test.
+"""The watchdog's messages about itself: its start, failing passes, their end, a lost state or database, a test.
 
 A watchdog that restarts, fails or loses its memory must say so, or its silence reads as "all
 fine" (C1 decision 2, plan decisions 7 and 8). These messages are composed like the digest's: the
@@ -11,6 +11,10 @@ The start message goes out on its own before the first pass. A failing streak is
 own, since no pass completed to carry it. A recovery and a corrupt state found while running ride
 the next pass's message (:func:`with_self_notes`), ahead of its digest, so one pass still sends one
 message. ``test-alert`` sends :func:`compose_test_alert` through each notifier on its own.
+
+A damaged Wi-Fi sample database moved aside at the start is reported beside a corrupt state file,
+in its own words, by the same ``corrupt_state`` switch: the start message names it, and until a
+notifier took it every pass's message does.
 """
 
 from __future__ import annotations
@@ -42,12 +46,13 @@ __all__ = [
 ]
 
 _CORRUPT_SUBJECT = "the state file was corrupt"
+_DB_CORRUPT_SUBJECT = "the Wi-Fi sample database was corrupt"
 _RECOVERED_SUBJECT = "passes complete again"
 
 
 @dataclass(frozen=True, slots=True)
 class CorruptReport:
-    """A corrupt state file was moved aside (plan decision 7).
+    """A corrupt file was moved aside: the state file (plan decision 7) or the Wi-Fi sample database.
 
     Attributes:
         moved_to: Where the corrupt file now lies, for a person to look at.
@@ -72,6 +77,8 @@ class Start:
             is on or the state could not say.
         repair_modes: Each kind repair acts on, with its effective mode (live or dry run); empty
             while repair is off.
+        db_corrupt: A damaged Wi-Fi sample database moved aside that no delivered message has
+            reported yet.
     """
 
     started_at: int
@@ -80,6 +87,7 @@ class Start:
     corrupt: CorruptReport | None
     repair_latch: str = ""
     repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
+    db_corrupt: CorruptReport | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -90,31 +98,39 @@ class SelfNotes:
         corrupt: A corrupt state file no delivered message has reported yet.
         recovered: A reported streak of failing passes has ended with this pass.
         failed_in_a_row: How long that streak was; 0 when it is not known.
+        db_corrupt: A damaged Wi-Fi sample database moved aside that no delivered message has
+            reported yet.
     """
 
     corrupt: CorruptReport | None = None
     recovered: bool = False
     failed_in_a_row: int = 0
+    db_corrupt: CorruptReport | None = None
 
     @property
     def empty(self) -> bool:
         """Nothing is owed."""
-        return self.corrupt is None and not self.recovered
+        return not self.troubled and not self.recovered
+
+    @property
+    def troubled(self) -> bool:
+        """A corrupt state file or a damaged database is owed: what makes a note urgent."""
+        return self.corrupt is not None or self.db_corrupt is not None
 
 
 def compose_start(start: Start, *, site: str, tz: tzinfo | None, report_corrupt: bool = True) -> Message:
-    """The start message: the gap, a corrupt state if one was found, each repair kind's mode and the latch.
+    """The start message: the gap, a corrupt state or database if one was found, each repair kind's mode and the latch.
 
     Args:
         start: What this start knows about the time before it.
         site: The site's name, shown in the subject.
         tz: The zone times are shown in; ``None`` for the host's own.
-        report_corrupt: Whether the message reports a corrupt state; the gap line names it
-            either way, since it is why the gap is not known.
+        report_corrupt: Whether the message reports a corrupt state file and a damaged database;
+            the gap line names a corrupt state file either way, since it is why the gap is not known.
 
     Returns:
-        The message; urgent only when it reports a corrupt state, since a lost last-known-good
-        needs the owner.
+        The message; urgent only when it reports a corrupt state file or database, since a lost
+        last-known-good or lost samples need the owner.
 
     Examples:
         >>> from datetime import timezone
@@ -131,17 +147,14 @@ def compose_start(start: Start, *, site: str, tz: tzinfo | None, report_corrupt:
     lines = [_gap_line(start, tz)]
     parts = ["started"]
     switches = {MessagePart.START}
-    reported = start.corrupt if report_corrupt else None
-    if reported is not None:
-        lines.append(_corrupt_line(reported, tz))
-        parts.append(_CORRUPT_SUBJECT)
-        switches.add(MessagePart.CORRUPT_STATE)
+    reported = SelfNotes(corrupt=start.corrupt, db_corrupt=start.db_corrupt) if report_corrupt else SelfNotes()
+    _add_corrupt(reported, tz=tz, lines=lines, parts=parts, switches=switches)
     if start.repair_modes:
         # Each kind's own dry run decides whether it writes: the owner reads here which ones do.
         lines.append(f"Repair is on: {repair_modes_text(start.repair_modes)}.")
     if start.repair_latch:
         lines.append(clean_field(start.repair_latch))
-    note = WatchdogNote(lines=tuple(lines), trouble=reported is not None)
+    note = WatchdogNote(lines=tuple(lines), trouble=reported.troubled)
     return _watchdog_message(site, parts=parts, note=note, switches=switches, urgent=note.trouble)
 
 
@@ -206,7 +219,7 @@ def with_self_notes(message: Message | None, *, notes: SelfNotes, site: str, tz:
 
     Args:
         message: The pass's digest; ``None`` when the pass had nothing of its own to say.
-        notes: What is owed: a corrupt state, the end of a reported failing streak.
+        notes: What is owed: a corrupt state file or database, the end of a reported failing streak.
         site: The site's name, shown in the subject of a message made of notes alone.
         tz: The zone times are shown in; ``None`` for the host's own.
 
@@ -223,15 +236,12 @@ def with_self_notes(message: Message | None, *, notes: SelfNotes, site: str, tz:
     lines: list[str] = []
     parts: list[str] = []
     switches: set[MessagePart] = set()
-    if notes.corrupt is not None:
-        lines.append(_corrupt_line(notes.corrupt, tz))
-        parts.append(_CORRUPT_SUBJECT)
-        switches.add(MessagePart.CORRUPT_STATE)
+    _add_corrupt(notes, tz=tz, lines=lines, parts=parts, switches=switches)
     if notes.recovered:
         lines.append(_recovered_line(notes.failed_in_a_row))
         parts.append(_RECOVERED_SUBJECT)
         switches.add(MessagePart.PASSES_COMPLETE_AGAIN)
-    urgent = notes.corrupt is not None
+    urgent = notes.troubled
     note = WatchdogNote(lines=tuple(lines), trouble=urgent)
     noted = _watchdog_message(site, parts=parts, note=note, switches=switches, urgent=urgent)
     if message is None:
@@ -261,6 +271,28 @@ def _gap_line(start: Start, tz: tzinfo | None) -> str:
     return f"Started at {now} for the first time: no pass has completed before."
 
 
+def _add_corrupt(
+    notes: SelfNotes, *, tz: tzinfo | None, lines: list[str], parts: list[str], switches: set[MessagePart]
+) -> None:
+    # The state file first, then the database: each in its own words, both under corrupt_state.
+    if notes.corrupt is not None:
+        lines.append(_corrupt_line(notes.corrupt, tz))
+        parts.append(_CORRUPT_SUBJECT)
+    if notes.db_corrupt is not None:
+        lines.append(_db_corrupt_line(notes.db_corrupt, tz))
+        parts.append(_DB_CORRUPT_SUBJECT)
+    if notes.troubled:
+        switches.add(MessagePart.CORRUPT_STATE)
+
+
+def _db_corrupt_line(corrupt: CorruptReport, tz: tzinfo | None) -> str:
+    return (
+        f"The Wi-Fi sample database was corrupt and was moved aside to {clean_field(corrupt.moved_to)} at "
+        f"{shown_at(corrupt.found_at, tz)}, with its -wal and -shm files; a new database was started, so the "
+        "Wi-Fi samples taken before then are not in it."
+    )
+
+
 def _corrupt_line(corrupt: CorruptReport, tz: tzinfo | None) -> str:
     return (
         f"The state file was corrupt and was moved aside to {clean_field(corrupt.moved_to)} at "
```

Patch `CHANGELOG.md`, `CONFIG.md`, `INSTALL.md` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index fc7c4d4..650eb6a 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -56,6 +56,22 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   that goes with the ssh program (beside `[watchdog.ssh] binary` when that is a path); an ssh found
   without it is an `ssh-missing` problem naming `ssh-keygen`, as without it every ssh call is a
   first contact and runs alone.
+- While sampling is on, `serve`'s start checks the Wi-Fi sample database (`watchdog.sqlite` in the
+  state directory) with SQLite's `quick_check`. A damaged one is moved aside with its `-wal` and
+  `-shm` (`watchdog.sqlite.corrupt-<epoch seconds>`, the files keeping their suffix after it) and a
+  new one is started. The owner is told through the `corrupt_state` switch, beside a corrupt state
+  file and in the database's own words: the start message names the moved file, and every pass's
+  message carries the notice until a notifier carrying `corrupt_state` took it; with
+  `corrupt_state` off everywhere it is logged as a warning. A database that is only locked is left
+  as it is. While the notice waits, `self-check` reports it as `db-corrupt-not-reported` (its JSON
+  names the file under `data.state.db_corrupt_notice`), and `install-service` shows that problem
+  on its own `never blocks:` line (`data.verification.never_blocking` under `--json`, a list
+  present in every envelope) and never fails an install over it, before or after the start: a
+  rollback cannot repair the database.
+- **Rollback hazard:** while such a notice waits, `state.json` holds a `db_corrupt_notice` key. A
+  release before this one refuses every key it does not know, so rolling back to it then sets the
+  whole state file aside as corrupt (every speaker's last-known-good is taken anew). The key is
+  written only while a notice waits and is removed once a message delivered it.
 
 ### Changed
 - A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
diff --git a/CONFIG.md b/CONFIG.md
index e102799..6012055 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -632,17 +632,17 @@ sent exactly what it was before. A switch turned off leaves that part out of tha
 message only; the other notifier still gets it. A table for a notifier that is not configured has
 no effect. The shipped file is `64-watchdog-messages.toml`.
 
-| Key                     | Type    | What it switches                                                                                                   |
-|-------------------------|---------|--------------------------------------------------------------------------------------------------------------------|
-| `start`                 | boolean | The start message: how long the watchdog was not running                                                           |
-| `corrupt_state`         | boolean | The notice that a corrupt state file was moved aside (with `start` on, the start message's gap line still says so) |
-| `alerts`                | boolean | Faults that passed their threshold and confirm hold                                                                |
-| `recoveries`            | boolean | An alerted fault has cleared                                                                                       |
-| `first_pass_summary`    | boolean | What is held so far, until every speaker has a last-known-good                                                     |
-| `failing_passes`        | boolean | Several passes in a row failed (the watchdog itself is in trouble)                                                 |
-| `passes_complete_again` | boolean | Passes complete again after that report                                                                            |
-| `repairs`               | boolean | Every clock repair result, dry runs included (see "Repair: the speaker clock")                                     |
-| `muted_kinds`           | list    | Alert kinds this notifier never sends, nor their recoveries (`"unreachable"`)                                      |
+| Key                     | Type    | What it switches                                                                                                                                                                                    |
+|-------------------------|---------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
+| `start`                 | boolean | The start message: how long the watchdog was not running                                                                                                                                            |
+| `corrupt_state`         | boolean | The notice that a corrupt state file was moved aside (with `start` on, the start message's gap line still says so), and the notice that `serve`'s start moved a damaged Wi-Fi sample database aside |
+| `alerts`                | boolean | Faults that passed their threshold and confirm hold                                                                                                                                                 |
+| `recoveries`            | boolean | An alerted fault has cleared                                                                                                                                                                        |
+| `first_pass_summary`    | boolean | What is held so far, until every speaker has a last-known-good                                                                                                                                      |
+| `failing_passes`        | boolean | Several passes in a row failed (the watchdog itself is in trouble)                                                                                                                                  |
+| `passes_complete_again` | boolean | Passes complete again after that report                                                                                                                                                             |
+| `repairs`               | boolean | Every clock repair result, dry runs included (see "Repair: the speaker clock")                                                                                                                      |
+| `muted_kinds`           | list    | Alert kinds this notifier never sends, nor their recoveries (`"unreachable"`)                                                                                                                       |
 
 How serve routes by these switches:
 
@@ -654,11 +654,15 @@ How serve routes by these switches:
   sent twice but is never lost; while it is owed, that speaker's clock is not repaired again. With
   `repairs` off everywhere, a report is settled at once and logged as a warning.
 - A part no notifier carries is settled at once, so it is not held back or sent later. The pass's
-  log line counts the recoveries settled that way; a corrupt notice no notifier carries is logged as
-  a warning naming where the corrupt file was moved. An alert kind that no notifier carries is still
+  log line counts the recoveries settled that way; a corrupt notice no notifier carries (the state
+  file's or the Wi-Fi sample database's) is logged as a warning naming where the corrupt file was moved. An alert kind that no notifier carries is still
   found and logged, but never held, alerted or recovered.
 - The start message goes to each notifier whose `start` is on, and the corrupt-state notice to each
-  whose `corrupt_state` is on, alone when `start` is off. With `corrupt_state` off but `start` on,
+  whose `corrupt_state` is on, alone when `start` is off. While Wi-Fi sampling is on, `serve`'s
+  start checks the sample database (`watchdog.sqlite` in the state directory) first and moves a
+  damaged one aside with its `-wal` and `-shm` (`watchdog.sqlite.corrupt-<epoch seconds>`); its
+  notice goes where `corrupt_state` is on, beside the state file's, and every pass's message carries
+  it until such a notifier took it. With `corrupt_state` off but `start` on,
   the start message still says in its gap line that the state file was corrupt. serve exits 75 when
   no notifier it sent the start message to took it.
 - `muted_kinds` is spelt with the finding kinds, as `[watchdog.repair] kinds` spells them. It
diff --git a/INSTALL.md b/INSTALL.md
index f7b51f2..8d6aa65 100644
--- a/INSTALL.md
+++ b/INSTALL.md
@@ -414,8 +414,16 @@ both versions fail to deliver through it. Where a failing notifier carries the s
 message reaches no notifier, so it exits 75 and systemd restarts it), so `install-service` still
 fails there, on every release. Where every notifier has `start = false`, `serve` sends no start
 message and runs, so a lone notifier, or every notifier, failing before the install and still
-failing stands before too: the install is verified (exit 0) though no notifier delivers. Every
-other problem fails the install
+failing stands before too: the install is verified (exit 0) though no notifier delivers.
+
+One problem never fails an install, before or after the start: a damaged Wi-Fi sample database
+that `serve`'s start moved aside and whose notice no message has delivered yet
+(`db-corrupt-not-reported`). It is shown on its own `never blocks:` line
+(`data.verification.never_blocking` under `--json`), once, from the last check made (the one after
+the start when the unit was started), and the install is judged as if it were not there: an
+updater that rolls a failing install back cannot repair the database by doing so.
+
+Every other problem fails the install
 (exit 1): a notifier failing since the start, another corrupt file, a streak of failing passes, a
 stale last pass, a `self-check` too old to name the notifier, and anything on a first install.
 
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_cli_install_service.py tests/test_cli_self_check.py tests/test_db_corrupt_notice.py tests/test_serve_db_damage.py tests/test_state_store.py tests/test_store_sqlite_damage.py -q -p no:cacheprovider`

Expected: `497 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t10.json`:

```json
{
 "tests": [
  "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[first-start-after-an-upgrade]",
  "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[a-re-install-while-it-waits]",
  "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[beside-a-notifier-that-stood-before]",
  "tests/test_cli_install_service.py::test_a_database_notice_waiting_before_a_pass_since_the_start_is_not_yet_run",
  "tests/test_cli_install_service.py::test_beside_a_blocking_problem_the_blocking_one_still_fails_and_the_database_line_is_only_noted",
  "tests/test_cli_install_service.py::test_print_json_is_one_envelope_with_the_paths_and_texts",
  "tests/test_cli_install_service.py::test_an_install_whose_self_check_reports_nothing_is_verified",
  "tests/test_cli_install_service.py::test_a_database_notice_is_never_blocking_and_no_history_kind",
  "tests/test_cli_install_service.py::test_a_database_notice_stays_shown_when_wait_runs_out_or_systemd_cannot_say"
 ],
 "arms": [
  {
   "label": "kind-default-verdict",
   "file": "src/soundtouch_watchdog/application/install_verdict.py",
   "old": "NEVER_BLOCKING_KINDS = frozenset({ProblemKind.DB_CORRUPT_NOT_REPORTED.value})",
   "new": "NEVER_BLOCKING_KINDS: frozenset[str] = frozenset()",
   "tests": [
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[first-start-after-an-upgrade]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[a-re-install-while-it-waits]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[beside-a-notifier-that-stood-before]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_before_a_pass_since_the_start_is_not_yet_run",
    "tests/test_cli_install_service.py::test_beside_a_blocking_problem_the_blocking_one_still_fails_and_the_database_line_is_only_noted"
   ]
  },
  {
   "label": "exit-code-kept",
   "file": "src/soundtouch_watchdog/application/install_verdict.py",
   "old": "code = _VERIFIED if run.exit_code == _PROBLEMS and not rest else run.exit_code",
   "new": "code = run.exit_code",
   "tests": [
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[first-start-after-an-upgrade]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[a-re-install-while-it-waits]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_after_the_start_verifies_the_install[beside-a-notifier-that-stood-before]",
    "tests/test_cli_install_service.py::test_a_database_notice_waiting_before_a_pass_since_the_start_is_not_yet_run",
    "tests/test_cli_install_service.py::test_beside_a_blocking_problem_the_blocking_one_still_fails_and_the_database_line_is_only_noted"
   ]
  },
  {
   "label": "quick-check-ignored",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    if not _damaged(path, timeout_s=busy_timeout_ms / 1000):",
   "new": "    if True:",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "finding-row-ignored",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    return row is None or row[0] != \"ok\"",
   "new": "    return False",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "wal-left-behind",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    for suffix in _COMPANIONS:\n        with contextlib.suppress(FileNotFoundError):",
   "new": "    for suffix in ():\n        with contextlib.suppress(FileNotFoundError):",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "checkpoint-on-close",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "            connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE)",
   "new": "            connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "busy-is-damage",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "        return fault_of(error) is StoreFault.DAMAGED",
   "new": "        return fault_of(error) in (StoreFault.DAMAGED, StoreFault.BUSY)",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "same-second-overwrites",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    while _taken(target):",
   "new": "    while False:",
   "tests": [
    "tests/test_store_sqlite_damage.py::test_a_missing_file_is_no_damage_and_nothing_is_created",
    "tests/test_store_sqlite_damage.py::test_a_sound_database_is_left_untouched",
    "tests/test_store_sqlite_damage.py::test_a_file_of_garbage_is_moved_aside_with_its_wal_and_shm_and_a_fresh_one_is_made",
    "tests/test_store_sqlite_damage.py::test_a_database_cut_in_half_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_database_whose_quick_check_reports_a_finding_is_moved_aside",
    "tests/test_store_sqlite_damage.py::test_a_second_damaged_file_in_the_same_second_is_moved_beside_the_first_without_touching_it",
    "tests/test_store_sqlite_damage.py::test_a_write_lock_another_connection_holds_does_not_stop_the_check",
    "tests/test_store_sqlite_damage.py::test_a_database_locked_past_the_busy_timeout_is_no_damage_and_stays"
   ]
  },
  {
   "label": "notice-key-written-empty",
   "file": "src/soundtouch_watchdog/adapters/state/document.py",
   "old": "{\"db_corrupt_notice\": True} if self.db_corrupt_notice is None else {}",
   "new": "{}",
   "tests": [
    "tests/test_db_corrupt_notice.py::test_an_empty_slot_writes_no_key",
    "tests/test_db_corrupt_notice.py::test_a_waiting_notice_is_written_under_its_own_key_and_loads_back",
    "tests/test_db_corrupt_notice.py::test_a_delivered_notice_is_cleared_and_its_key_leaves_the_file",
    "tests/test_db_corrupt_notice.py::test_only_the_notice_that_was_delivered_is_cleared",
    "tests/test_db_corrupt_notice.py::test_the_state_files_own_notice_is_not_cleared_by_the_databases"
   ]
  },
  {
   "label": "notice-not-cleared",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "        state = state.db_corrupt_notice_delivered(db_notice)",
   "new": "        state = state",
   "tests": [
    "tests/test_serve_db_damage.py::test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words",
    "tests/test_serve_db_damage.py::test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock",
    "tests/test_serve_db_damage.py::test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken",
    "tests/test_serve_db_damage.py::test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start",
    "tests/test_serve_db_damage.py::test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice"
   ]
  },
  {
   "label": "pass-does-not-carry-db-notice",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "            db_notice=state.db_corrupt_notice,",
   "new": "            db_notice=None,",
   "tests": [
    "tests/test_serve_db_damage.py::test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words",
    "tests/test_serve_db_damage.py::test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock",
    "tests/test_serve_db_damage.py::test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken",
    "tests/test_serve_db_damage.py::test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start",
    "tests/test_serve_db_damage.py::test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice"
   ]
  },
  {
   "label": "uncarried-db-not-logged",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "(carried.db_notice, \"the Wi-Fi sample database\", \"db_corrupt_moved_to\"),",
   "new": "(None, \"the Wi-Fi sample database\", \"db_corrupt_moved_to\"),",
   "tests": [
    "tests/test_serve_db_damage.py::test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words",
    "tests/test_serve_db_damage.py::test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock",
    "tests/test_serve_db_damage.py::test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken",
    "tests/test_serve_db_damage.py::test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start",
    "tests/test_serve_db_damage.py::test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice"
   ]
  },
  {
   "label": "check-error-fails-start",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "            moved = check(now)\n        except Exception as exc:",
   "new": "            moved = check(now)\n        except ArithmeticError as exc:",
   "tests": [
    "tests/test_serve_db_damage.py::test_the_start_message_names_the_moved_state_file_and_the_moved_database_each_in_its_own_words",
    "tests/test_serve_db_damage.py::test_the_check_runs_once_under_the_state_lock_stamped_with_the_clock",
    "tests/test_serve_db_damage.py::test_undelivered_notices_stay_owed_and_ride_the_next_pass_message_until_one_is_taken",
    "tests/test_serve_db_damage.py::test_a_database_notice_no_notifier_carries_is_logged_and_settled_at_start",
    "tests/test_serve_db_damage.py::test_a_check_that_raises_is_a_warning_and_serve_starts_without_a_notice"
   ]
  },
  {
   "label": "self-check-silent",
   "file": "src/soundtouch_watchdog/application/self_check.py",
   "old": "    if db_notice is not None:",
   "new": "    if False:",
   "tests": [
    "tests/test_cli_self_check.py::test_an_undelivered_database_notice_is_its_own_problem_naming_the_moved_database",
    "tests/test_cli_self_check.py::test_no_database_notice_prints_no_database_key_or_line"
   ]
  },
  {
   "label": "never-into-noted",
   "file": "src/soundtouch_watchdog/application/install_verdict.py",
   "old": "    return dataclasses.replace(judged, never_blocking=_lines(never))",
   "new": "    return dataclasses.replace(judged, noted=(*_lines(never), *judged.noted))"
  },
  {
   "label": "outcome-takes-first-verdict",
   "file": "src/soundtouch_watchdog/application/install_service.py",
   "old": "stood_before=after.noted, never_blocking=after.never_blocking)",
   "new": "stood_before=after.noted, never_blocking=done.never_blocking)"
  },
  {
   "label": "json-key-missing",
   "file": "src/soundtouch_watchdog/adapters/cli/render_install_service.py",
   "old": "            \"never_blocking\": list(outcome.never_blocking),\n",
   "new": ""
  },
  {
   "label": "text-label-is-stood-before",
   "file": "src/soundtouch_watchdog/adapters/cli/render_install_service.py",
   "old": "_line(\"never blocks\", problem) for problem in outcome.never_blocking",
   "new": "_line(\"stood before\", problem) for problem in outcome.never_blocking"
  },
  {
   "label": "wait-ran-out-drops-it",
   "file": "src/soundtouch_watchdog/application/install_verdict.py",
   "old": "        never_blocking=judged.never_blocking,\n    )",
   "new": "    )"
  },
  {
   "label": "could-not-tell-drops-it",
   "file": "src/soundtouch_watchdog/application/install_verdict.py",
   "old": "noted=judged.noted, never_blocking=judged.never_blocking)",
   "new": "noted=judged.noted)"
  },
  {
   "label": "before-start-not-carried",
   "file": "src/soundtouch_watchdog/application/install_service.py",
   "old": "before_start=before.noted, never_blocking=before.never_blocking",
   "new": "before_start=before.noted"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t10.json" --timeout 300 --log-dir "$SCR/arms-t10"`

Expected: `baseline: GREEN`, 21 `KILLED` lines (`kind-default-verdict`, `exit-code-kept`, `quick-check-ignored`, `finding-row-ignored`, `wal-left-behind`, `checkpoint-on-close`, `busy-is-damage`, `same-second-overwrites`, `notice-key-written-empty`, `notice-not-cleared`, `pass-does-not-carry-db-notice`, `uncarried-db-not-logged`, `check-error-fails-start`, `self-check-silent`, `never-into-noted`, `outcome-takes-first-verdict`, `json-key-missing`, `text-label-is-stood-before`, `wait-ran-out-drops-it`, `could-not-tell-drops-it`, `before-start-not-carried`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t10.txt` holding this message:

```text
feat(wifi): a damaged sample database is moved aside at serve's start and reported on its own notice (31 Task 10)

set_aside_if_damaged runs SQLite's quick_check over watchdog.sqlite (mode=rw, never
creating it, no checkpoint on close so a -wal stays as it was) and moves a damaged file
with its -wal and -shm to watchdog.sqlite.corrupt-<epoch> (-1, -2 ... when taken), the
-wal first. A lock held past the busy timeout, a missing file and every other refusal
are no damage.

serve's start calls the new ServePorts.check_wifi_db under the state lock right after
the load (None while sampling is off) and saves StoredState.db_corrupt_notice with the
rest of its save; a check that raises is a warning. The notice rides the corrupt_state
switch beside the state file's, in its own words: the start message names it, every
pass message carries it until a carrier took it (compare and clear), and one no
notifier carries is logged and settled. state.json writes db_corrupt_notice only while
a notice waits.

self-check reports db-corrupt-not-reported naming the moved file (JSON
data.state.db_corrupt_notice while present). install_verdict's NEVER_BLOCKING_KINDS
holds it: reported in Judged.never_blocking and never failing an install, before or
after the start, since a rollback cannot repair the database. install-service shows it
on a "never blocks:" line (JSON data.verification.never_blocking), taken from the last
check made, never among the history lines ("earlier passes", "stood before").
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t10.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 11: M2 a regular pass reads /networkInfo and records the set of Wi-Fi speakers

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Modify: `src/soundtouch_watchdog/adapters/memory/site.py`
- Create: `src/soundtouch_watchdog/adapters/memory/wifi_set.py`
- Modify: `src/soundtouch_watchdog/adapters/site_access.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/parse.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/reader.py`
- Modify: `src/soundtouch_watchdog/adapters/store/sqlite.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/application/serve.py`
- Modify: `src/soundtouch_watchdog/application/watch_pass.py`
- Create: `src/soundtouch_watchdog/application/wifi_set.py`
- Modify: `src/soundtouch_watchdog/domain/readings.py`
- Modify: `src/soundtouch_watchdog/domain/wifi.py`
- Test: `tests/fixtures/README.md`
- Test (new): `tests/fixtures/speaker/network_info_wifi.xml`
- Test (new): `tests/fixtures/speaker/network_info_wired.xml`
- Test (new): `tests/test_network_info.py`
- Test: `tests/test_store_sqlite.py`
- Test (new): `tests/test_wifi_set.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 7's `NetworkInfo`, `NetworkInterface`, `judge_network`, `WifiSetEntry`; Task 8's `WifiSetStore` port, `WifiStoreError` and `WatchdogDb.record_wifi_set`, which gains `seen_at` and the retirement here (D-26); Task 6's `WifiSettings.enabled` and `exclude`.
- Produces (read off the built commit):
  - `adapters/memory/wifi_set.py`: `RecordedSet(entries: tuple[WifiSetEntry, ...], read_at: int)`; `RecordingWifiSet(*, refuse: StoreFault | None=None) with .record_wifi_set(entries: Sequence[WifiSetEntry], *, read_at: int) -> None, .wifi_speakers() -> StoredWifiSet`
  - `adapters/speaker/parse.py`: `parse_network_info(body: bytes) -> NetworkInfo`
  - `adapters/speaker/reader.py`: `NetworkSpeakerReader`
  - `application/serve.py`: `ServePorts(open_site: Callable[[], AbstractContextManager[SiteAccess]], store: StateStore, notifiers: tuple[Notifier, ...], clock: Clock, heartbeat: Heartbeat | None = ..., instance: Callable[[], AbstractContextManager[None]] | None = ..., instance_check: Callable[[], None] | None = ..., clock_setter: ClockSetter | None = ..., repair_writer: RepairWriter | None = ..., key_presser: KeyPresser | None = ..., preset_storer: PresetStorer | None = ..., check_wifi_db: Callable[[int], Path | None] | None = ..., wifi_set: WifiSetStore | None = ...)`
  - `application/watch_pass.py`: `PassConfig(policy: AlertPolicy, max_parallel: int, clock_tolerance_s: int, site: str, account_ending_chars: int, routing: MessageRouting, clock_repair: ClockRepairPolicy, repair_budget_s: float, clock_read_budget_s: float, account_repair: AccountRepairConfig, latch_words: LatchWords, tz: tzinfo | None = ..., wedge_repair: WedgePolicy = ..., wifi_exclude: frozenset[str] = ...)`; `run_pass(access: SiteAccess, store: StateStore, *, kind: PassKind, config: PassConfig, guard: PassGuard | None=None, clock_repair: ClockRepairPorts | None=None, account_repair: AccountRepairPorts | None=None, wedge_repair: WedgePorts | None=None, wifi_set: WifiSetStore | None=None) -> PassOutcome`
  - `application/wifi_set.py`: `wifi_set_entries(readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str]) -> tuple[WifiSetEntry, ...]`; `record_wifi_set(store: WifiSetStore, readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str], read_at: int) -> None`
  - `domain/readings.py`: `SpeakerReading(device: DeviceRef, reachable: bool, info: SpeakerInfo | None = ..., presets: tuple[Preset, ...] = ..., radio_ready: bool = ..., wedged: bool = ..., playing: NowPlaying | None = ..., clock_epoch: int | None = ..., clock_read_at: int | None = ..., stored_rows: tuple[StoredRow, ...] | None = ..., error: str = ..., network: NetworkInfo | None = ...) with .resolved() -> SpeakerReading`
  - `domain/wifi.py`: `SET_RETIRE_AFTER_S = 3600`

**Out of scope** - do NOT touch, though they look related:
- The sampler and composition (Tasks 12 and 13): here a test injects the store.
- A recheck pass: it records no set.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- a failing `/networkInfo` changes `reachable`, `error` or a streak in any existing test.

- [ ] **Step 1: Write the failing tests**

The reader through `httpx2.MockTransport` and the manual monotonic clock its existing tests use; the pass through `run_pass` with an injected store; one end-to-end test with a real `WatchdogDb`.

Create `tests/test_network_info.py`:

```python
"""``/networkInfo``: the parser on the two fixtures and on garbage, and the reader's sixth GET.

The sixth GET is advisory to the Wi-Fi sampler: while it is off nothing asks for it, and when it
fails, however it fails, the reading is exactly the one the five reads make (compared with a reader
that never makes it). The reader runs over ``httpx2.MockTransport`` and the manual monotonic clock,
as the reader's other tests do.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, WifiSettings
from soundtouch_watchdog.adapters.memory.site import FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.parse import MAX_BODY_BYTES, SpeakerBodyError, parse_network_info
from soundtouch_watchdog.adapters.speaker.reader import HttpSpeakerReader, NetworkSpeakerReader
from soundtouch_watchdog.domain.readings import DeviceRef
from soundtouch_watchdog.domain.wifi import NetworkInfo, NetworkInterface

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from soundtouch_watchdog.domain.readings import SpeakerReading

FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
DEVICE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
BUDGET_S = 5.0
WALL = 1_790_519_200

_BODIES = {
    "/info": "info_st30.xml",
    "/presets": "presets_orion.xml",
    "/sources": "sources_ready.xml",
    "/now_playing": "now_playing_standby.xml",
    "/clockTime": "clock_time_ok.xml",
    "/networkInfo": "network_info_wifi.xml",
}


def _body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# --- the parser --------------------------------------------------------------------------------


def test_a_wifi_speaker_s_answer_lists_every_interface_in_order() -> None:
    info = parse_network_info(_body("network_info_wifi.xml"))
    assert info == NetworkInfo(
        interfaces=(
            NetworkInterface(kind="ETHERNET_INTERFACE", name="eth0", state="NETWORK_ETHERNET_DISCONNECTED", ip=""),
            NetworkInterface(kind="WIFI_INTERFACE", name="wlan0", state="NETWORK_WIFI_CONNECTED", ip="192.0.2.21"),
            NetworkInterface(kind="WIFI_INTERFACE", name="wlan1", state="NETWORK_WIFI_DISCONNECTED", ip=""),
        )
    )


def test_a_wired_speaker_s_answer_names_its_connected_ethernet() -> None:
    info = parse_network_info(_body("network_info_wired.xml"))
    assert [(item.name, item.state, item.ip) for item in info.interfaces] == [
        ("eth0", "NETWORK_ETHERNET_CONNECTED", "192.0.2.22"),
        ("wlan0", "NETWORK_WIFI_DISCONNECTED", ""),
    ]


def test_a_missing_attribute_reads_as_empty() -> None:
    info = parse_network_info(b"<networkInfo><interfaces><interface/></interfaces></networkInfo>")
    assert info.interfaces == (NetworkInterface(kind="", name="", state="", ip=""),)


def test_an_interface_outside_the_interfaces_element_is_not_read() -> None:
    body = b'<networkInfo><interface name="wlan9" state="NETWORK_WIFI_CONNECTED"/><interfaces/></networkInfo>'
    assert parse_network_info(body).interfaces == ()


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (b"not xml at all", "not XML"),
        (b"<info/>", "expected <networkInfo>"),
        (b"<networkInfo>" + b" " * MAX_BODY_BYTES + b"</networkInfo>", "bytes"),
    ],
    ids=["garbage", "another-document", "oversized"],
)
def test_a_body_that_is_not_the_document_is_refused(body: bytes, named: str) -> None:
    with pytest.raises(SpeakerBodyError, match=named):
        parse_network_info(body)


# --- the reader's sixth GET ---------------------------------------------------------------------


def _reader(
    handle: Callable[[httpx2.Request], httpx2.Response], *, network: bool, clock: ManualMonotonic
) -> HttpSpeakerReader:
    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    reader = NetworkSpeakerReader if network else HttpSpeakerReader
    return reader(client, budget_s=BUDGET_S, clock=clock, now=lambda: WALL)


def _serving(asked: list[str], *, network_info: tuple[int, bytes] | None = None) -> Callable[..., httpx2.Response]:
    def handle(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        asked.append(path)
        if path == "/networkInfo" and network_info is not None:
            return httpx2.Response(network_info[0], content=network_info[1])
        return httpx2.Response(200, content=_body(_BODIES[path]))

    return handle


def _without_the_sixth_get(handle: Callable[[httpx2.Request], httpx2.Response]) -> SpeakerReading:
    return _reader(handle, network=False, clock=ManualMonotonic()).read(DEVICE)


def test_with_network_off_nothing_asks_for_network_info() -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked), network=False, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert reading.network is None
    assert asked == ["/info", "/presets", "/sources", "/now_playing", "/clockTime"]


def test_with_network_on_the_sixth_get_comes_last_and_is_read() -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked), network=True, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert asked[-1] == "/networkInfo"
    assert len(asked) == 6
    assert reading.network == parse_network_info(_body("network_info_wifi.xml"))


@pytest.mark.parametrize(
    "answer",
    [(500, b"<errors/>"), (200, b"garbage, not XML"), (200, b"<info/>"), (404, b"")],
    ids=["server-error", "garbage", "another-document", "not-found"],
)
def test_a_failed_sixth_get_leaves_the_reading_as_the_five_reads_made_it(answer: tuple[int, bytes]) -> None:
    asked: list[str] = []
    reading = _reader(_serving(asked, network_info=answer), network=True, clock=ManualMonotonic()).read(DEVICE)
    assert asked[-1] == "/networkInfo"
    assert reading.reachable
    assert reading.error == ""
    assert reading.network is None
    assert reading == _without_the_sixth_get(_serving([], network_info=answer))


def test_a_refused_connection_on_the_sixth_get_leaves_the_reading_reachable() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/networkInfo":
            raise httpx2.ConnectError("connection refused", request=request)
        return httpx2.Response(200, content=_body(_BODIES[request.url.path]))

    reading = _reader(handle, network=True, clock=ManualMonotonic()).read(DEVICE)
    assert reading.reachable
    assert reading.network is None
    assert reading == _without_the_sixth_get(handle)


def _slow_then_spent(clock: ManualMonotonic, asked: list[str]) -> Callable[[httpx2.Request], httpx2.Response]:
    """Each of the first four answers takes 1 s; the clock's time passes AFTER its body was read.

    The five reads therefore all finish inside the 5 s budget, and the budget is spent only by the
    time the sixth GET would start.
    """

    def body_then_stall(path: str) -> Iterator[bytes]:
        yield _body(_BODIES[path])
        clock.advance(2.0)

    def handle(request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        asked.append(path)
        if path == "/clockTime":
            return httpx2.Response(200, content=body_then_stall(path))
        clock.advance(1.0)
        return httpx2.Response(200, content=_body(_BODIES[path]))

    return handle


def test_a_budget_spent_by_slow_earlier_answers_skips_the_sixth_get_and_keeps_the_reading() -> None:
    clock = ManualMonotonic()
    asked: list[str] = []
    reading = _reader(_slow_then_spent(clock, asked), network=True, clock=clock).read(DEVICE)
    assert "/networkInfo" not in asked
    assert clock() >= BUDGET_S
    assert reading.reachable
    assert reading.network is None
    without = _reader(_slow_then_spent(ManualMonotonic(), []), network=False, clock=ManualMonotonic()).read(DEVICE)
    assert reading == without


def test_the_site_reads_network_info_only_while_sampling_is_on() -> None:
    def run(*, enabled: bool) -> list[str]:
        asked: list[str] = []
        opener = site_opener(transport=httpx2.MockTransport(_serving(asked)), clock=FixedClock(WALL))
        settings = WatchdogSettings(service_url="http://192.0.2.10:8000", wifi=WifiSettings(enabled=enabled))
        with opener(settings) as access:
            access.speakers.read(DEVICE)
        return asked

    assert "/networkInfo" not in run(enabled=False)
    assert "/networkInfo" in run(enabled=True)
```

Create `tests/test_wifi_set.py`:

```python
"""The set of Wi-Fi speakers: what each reading gives the set, and the regular pass that records it.

The entries are judged from each reading's ``/networkInfo`` answer; the pass records them through
the ``WifiSetStore`` port, a refused write is logged and never fails the pass. The pass tests run
``run_pass`` over the in-process site with the real file state store, and one end-to-end test
writes the real SQLite database in ``tmp_path``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    pass_config,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.memory.wifi_set import RecordingWifiSet
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import WatchdogDb
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.serve import ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, run_pass
from soundtouch_watchdog.application.wifi_set import record_wifi_set, wifi_set_entries
from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.readings import DeviceRef, SpeakerInfo, SpeakerReading
from soundtouch_watchdog.domain.wifi import (
    SET_RETIRE_AFTER_S,
    Interface,
    NetworkInfo,
    NetworkInterface,
    NetworkState,
    Sample,
    SshOutcome,
    WifiSetEntry,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from soundtouch_watchdog.adapters.memory.site import FakeSite
    from soundtouch_watchdog.application.ports import WifiSetStore

NOW = 1_790_519_120
SITE_S = 600
SET_LOGGER = "soundtouch_watchdog.application.wifi_set"
FIXTURES = Path(__file__).parent / "fixtures" / "speaker"
ONE = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
TWO = DeviceRef(ip="192.0.2.12", device_id="F0F000000002", name="Speaker 2")
#: The device ids the service's list names in the unit tests: both speakers.
LISTED = frozenset({ONE.device_id, TWO.device_id})
#: A connected Wi-Fi interface whose name would reach a root shell on the speaker as a command.
HOSTILE = "wlan0;reboot"


def _interface(name: str, state: str, *, ip: str = "") -> NetworkInterface:
    return NetworkInterface(kind="WIFI_INTERFACE", name=name, state=state, ip=ip)


WIFI = NetworkInfo(interfaces=(_interface("wlan0", "NETWORK_WIFI_CONNECTED", ip="192.0.2.11"),))
WIRED = NetworkInfo(
    interfaces=(
        NetworkInterface(kind="ETHERNET_INTERFACE", name="eth0", state="NETWORK_ETHERNET_CONNECTED", ip="192.0.2.11"),
        _interface("wlan0", "NETWORK_WIFI_DISCONNECTED"),
    )
)
REFUSED = NetworkInfo(interfaces=(_interface(HOSTILE, "NETWORK_WIFI_CONNECTED"),))
NEITHER = NetworkInfo(interfaces=(_interface("wlan0", "NETWORK_WIFI_DISCONNECTED"),))


def _read(device: DeviceRef, network: NetworkInfo | None, *, reachable: bool = True) -> SpeakerReading:
    return SpeakerReading(device=device, reachable=reachable, network=network)


def _states(entries: tuple[WifiSetEntry, ...]) -> dict[str, NetworkState]:
    return {entry.device_id: entry.state for entry in entries}


# --- one reading, one entry ---------------------------------------------------------------------


def test_a_wifi_speaker_gives_a_wifi_entry_with_its_interface() -> None:
    (entry,) = wifi_set_entries([_read(ONE, WIFI)], listed=LISTED, exclude=())
    assert entry == WifiSetEntry(
        device_id="F0F000000001",
        name="Speaker 1",
        ip="192.0.2.11",
        state=NetworkState.WIFI,
        interface=Interface("wlan0"),
    )


def test_a_wired_speaker_gives_a_wired_entry_without_an_interface() -> None:
    (entry,) = wifi_set_entries([_read(ONE, WIRED)], listed=LISTED, exclude=())
    assert entry.state is NetworkState.WIRED
    assert entry.interface is None


def test_an_unreachable_speaker_is_unanswered_whatever_its_reading_carries() -> None:
    # The reader never gives an unreachable reading a network; the rule must not depend on that.
    entries = wifi_set_entries(
        [_read(ONE, WIRED, reachable=False), _read(TWO, None, reachable=False)], listed=LISTED, exclude=()
    )
    assert _states(entries) == {"F0F000000001": NetworkState.UNANSWERED, "F0F000000002": NetworkState.UNANSWERED}
    assert all(entry.interface is None for entry in entries)


def test_a_reachable_speaker_whose_sixth_get_failed_is_unanswered() -> None:
    (entry,) = wifi_set_entries([_read(ONE, None)], listed=LISTED, exclude=())
    assert entry.state is NetworkState.UNANSWERED
    assert (entry.device_id, entry.name, entry.ip) == ("F0F000000001", "Speaker 1", "192.0.2.11")


def test_an_answer_that_is_neither_gives_an_unclear_entry_that_changes_no_row() -> None:
    # The speaker answered, so the pass saw it: the entry keeps its row from retiring, nothing else.
    (entry,) = wifi_set_entries([_read(ONE, NEITHER)], listed=LISTED, exclude=())
    assert entry.state is NetworkState.UNCLEAR
    assert entry.interface is None


@pytest.mark.parametrize("excluded", ["Speaker 1", "F0F000000001"], ids=["by-name", "by-device-id"])
def test_an_excluded_speaker_gives_no_entry(excluded: str) -> None:
    entries = wifi_set_entries([_read(ONE, WIFI), _read(TWO, WIFI)], listed=LISTED, exclude=frozenset({excluded}))
    assert _states(entries) == {"F0F000000002": NetworkState.WIFI}


def test_exclusion_is_an_exact_match() -> None:
    entries = wifi_set_entries(
        [_read(ONE, WIFI)], listed=LISTED, exclude=frozenset({"Speaker", "speaker 1", "F0F00000000"})
    )
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI}


def test_the_entry_carries_the_id_and_name_the_speaker_resolved_to() -> None:
    listed = DeviceRef(ip="192.0.2.11", device_id="192.0.2.11", name="192.0.2.11")
    info = SpeakerInfo(device_id="F0F000000001", name="Speaker 1", account="", marge_url="")
    (entry,) = wifi_set_entries(
        [SpeakerReading(listed, reachable=True, info=info, network=WIFI)], listed=LISTED, exclude=()
    )
    assert (entry.device_id, entry.name, entry.ip) == ("F0F000000001", "Speaker 1", "192.0.2.11")


def test_a_refused_interface_name_gives_no_entry_and_one_warning_with_its_length_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        entries = wifi_set_entries([_read(ONE, REFUSED)], listed=LISTED, exclude=())
    assert [(entry.state, entry.interface) for entry in entries] == [(NetworkState.UNCLEAR, None)]
    warnings = [record for record in caplog.records if record.name == SET_LOGGER]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert "F0F000000001" in text
    assert "Speaker 1" in text
    assert f"{len(HOSTILE)} characters" in text
    assert HOSTILE not in caplog.text
    assert "reboot" not in caplog.text


def test_a_speaker_with_nothing_connected_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        wifi_set_entries([_read(ONE, NEITHER)], listed=LISTED, exclude=())
    assert [record for record in caplog.records if record.name == SET_LOGGER] == []


# --- which speakers the pass saw ----------------------------------------------------------------


def test_a_listed_speaker_that_did_not_answer_is_seen_and_unanswered() -> None:
    entries = wifi_set_entries([_read(ONE, None, reachable=False)], listed=frozenset({ONE.device_id}), exclude=())
    assert _states(entries) == {"F0F000000001": NetworkState.UNANSWERED}


def test_an_unlisted_speaker_that_did_not_answer_gives_no_entry() -> None:
    # A fallback read at the last-known address of a speaker the list no longer names: not seen.
    entries = wifi_set_entries([_read(ONE, WIFI), _read(TWO, None, reachable=False)], listed=frozenset(), exclude=())
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI}


def test_an_unlisted_speaker_that_answered_is_seen() -> None:
    entries = wifi_set_entries([_read(ONE, WIFI), _read(TWO, None)], listed=frozenset(), exclude=())
    assert _states(entries) == {"F0F000000001": NetworkState.WIFI, "F0F000000002": NetworkState.UNANSWERED}


# --- recording the set --------------------------------------------------------------------------


def test_the_set_is_recorded_with_the_pass_s_time() -> None:
    store = RecordingWifiSet()
    record_wifi_set(store, [_read(ONE, WIFI), _read(TWO, WIRED)], listed=LISTED, exclude=(), read_at=NOW)
    (recorded,) = store.recorded
    assert recorded.read_at == NOW
    assert _states(recorded.entries) == {"F0F000000001": NetworkState.WIFI, "F0F000000002": NetworkState.WIRED}


def test_a_refused_write_is_logged_and_never_raised(caplog: pytest.LogCaptureFixture) -> None:
    store = RecordingWifiSet(refuse=StoreFault.BUSY)
    raised: WifiStoreError | None = None
    with caplog.at_level(logging.WARNING, logger=SET_LOGGER):
        try:
            record_wifi_set(store, [_read(ONE, WIFI)], listed=LISTED, exclude=(), read_at=NOW)
        except WifiStoreError as exc:
            raised = exc
    assert raised is None
    warnings = [record.getMessage() for record in caplog.records if record.name == SET_LOGGER]
    assert len(warnings) == 1
    assert "busy" in warnings[0]


# --- retiring rows: the real store and the test double alike ------------------------------------

A_WIFI = WifiSetEntry(
    device_id="F0F000000001", name="Speaker 1", ip="192.0.2.11", state=NetworkState.WIFI, interface=Interface("wlan0")
)


def _at(entry: WifiSetEntry, *, state: NetworkState, device_id: str = "F0F000000002") -> WifiSetEntry:
    interface = Interface("wlan1") if state is NetworkState.WIFI else None
    return WifiSetEntry(device_id=device_id, name="Speaker 2", ip=entry.ip, state=state, interface=interface)


def _wifi_ids(store: WifiSetStore) -> list[str]:
    return [speaker.device_id for speaker in store.wifi_speakers().speakers]


@pytest.fixture(params=["sqlite", "memory"])
def set_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[WifiSetStore]:
    """The real store in ``tmp_path`` and the in-memory double, so the double answers as the store does."""
    if request.param == "memory":
        yield RecordingWifiSet()
        return
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        yield db


@pytest.mark.parametrize(
    ("unseen_s", "kept"),
    [(SET_RETIRE_AFTER_S - 1, True), (SET_RETIRE_AFTER_S, True), (SET_RETIRE_AFTER_S + 1, False)],
    ids=["3599s-kept", "3600s-kept", "3601s-retired"],
)
def test_a_row_no_pass_saw_for_over_an_hour_is_retired_at_the_next_record(
    set_store: WifiSetStore, unseen_s: int, kept: bool
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([], read_at=NOW + unseen_s)
    assert _wifi_ids(set_store) == (["F0F000000001"] if kept else [])


@pytest.mark.parametrize("state", [NetworkState.WIFI, NetworkState.UNANSWERED, NetworkState.UNCLEAR])
def test_an_entry_of_any_state_marks_its_row_seen(set_store: WifiSetStore, state: NetworkState) -> None:
    # Seen again at NOW + 1800: the row outlives NOW + SET_RETIRE_AFTER_S. A wired row is invisible
    # to wifi_speakers(); the store's own test reads its seen_at.
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state, device_id=A_WIFI.device_id)], read_at=NOW + 1800)
    set_store.record_wifi_set([], read_at=NOW + SET_RETIRE_AFTER_S + 600)
    assert _wifi_ids(set_store) == ["F0F000000001"]


@pytest.mark.parametrize("state", [NetworkState.WIFI, NetworkState.WIRED])
def test_a_speaker_answering_at_an_address_retires_another_row_there_at_once(
    set_store: WifiSetStore, state: NetworkState
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state)], read_at=NOW + 60)
    assert "F0F000000001" not in _wifi_ids(set_store)


@pytest.mark.parametrize("state", [NetworkState.UNANSWERED, NetworkState.UNCLEAR])
def test_an_entry_that_did_not_answer_with_a_link_takes_no_address(
    set_store: WifiSetStore, state: NetworkState
) -> None:
    set_store.record_wifi_set([A_WIFI], read_at=NOW)
    set_store.record_wifi_set([_at(A_WIFI, state=state)], read_at=NOW + 60)
    assert _wifi_ids(set_store) == ["F0F000000001"]


def test_two_speakers_answering_at_one_address_in_one_set_both_stay(set_store: WifiSetStore) -> None:
    # A real pass reads each address once, so this never comes from a pass; a store given it keeps both.
    set_store.record_wifi_set([A_WIFI, _at(A_WIFI, state=NetworkState.WIFI)], read_at=NOW)
    assert _wifi_ids(set_store) == ["F0F000000001", "F0F000000002"]


def test_the_samples_of_a_retired_speaker_stay_for_retention(tmp_path: Path) -> None:
    unmeasured = dict.fromkeys(
        ("connected", "bssid", "ssid", "freq_mhz", "signal_dbm", "signal_avg_dbm", "tx_bitrate_mbit"), None
    ) | dict.fromkeys(("rx_bitrate_mbit", "tx_retries", "tx_failed", "tx_packets", "rx_packets", "inactive_ms"), None)
    sample = Sample(
        device_id="F0F000000001",
        ts=NOW,
        name="Speaker 1",
        ip="192.0.2.11",
        reachable=False,
        ssh_outcome=SshOutcome.LOST,
        error="timed out",
        took_ms=1,
        **unmeasured,
    )
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        db.record_wifi_set([A_WIFI], read_at=NOW)
        db.write_round([sample])
        db.record_wifi_set([], read_at=NOW + SET_RETIRE_AFTER_S + 1)
        assert db.wifi_speakers().speakers == ()
        assert db.device_ids() == ("F0F000000001",)


# --- the pass records it ------------------------------------------------------------------------


def _settings(tmp_path: Path, *, exclude: tuple[str, ...] = (), sampling: bool = True) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        intervals=Intervals(site_pass_s=SITE_S, pass_deadline_s=300),
        clock_tolerance_s=30 * 86_400,
        alerts=AlertSettings(site="home"),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=sampling, exclude=exclude),
    )


def _on_wifi_and_wired(site: FakeSite) -> FakeSite:
    site.speakers["192.0.2.11"].network_info = (FIXTURES / "network_info_wifi.xml").read_bytes()
    site.speakers["192.0.2.12"].network_info = (FIXTURES / "network_info_wired.xml").read_bytes()
    return site


def _pass(
    site: FakeSite, settings: WatchdogSettings, *, kind: PassKind, wifi_set: WifiSetStore | None, now: int = NOW
) -> PassOutcome:
    store = state_store_opener(clock=FixedClock(now))(settings, create=True)
    opener = site_opener(transport=site.transport(), clock=FixedClock(now))
    with opener(settings) as access:
        config = pass_config(settings, notifiers=())
        return run_pass(access, store, kind=kind, config=config, wifi_set=wifi_set)


@pytest.mark.parametrize("kind", [PassKind.SITE, PassKind.STATION], ids=["site", "station"])
def test_a_regular_pass_records_the_set_it_read(home_site: FakeSite, tmp_path: Path, kind: PassKind) -> None:
    store = RecordingWifiSet()
    _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=kind, wifi_set=store)
    (recorded,) = store.recorded
    assert recorded.read_at == NOW
    assert _states(recorded.entries) == {"F0F000000003": NetworkState.WIFI, "F0F00000000D": NetworkState.WIRED}


def test_a_recheck_records_nothing(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet()
    _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.RECHECK, wifi_set=store)
    assert store.recorded == []


def test_the_pass_takes_the_exclude_list_from_the_settings(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet()
    settings = _settings(tmp_path, exclude=("F0F00000000D",))
    _pass(_on_wifi_and_wired(home_site), settings, kind=PassKind.SITE, wifi_set=store)
    (recorded,) = store.recorded
    assert _states(recorded.entries) == {"F0F000000003": NetworkState.WIFI}


def test_a_refused_write_does_not_fail_the_pass(home_site: FakeSite, tmp_path: Path) -> None:
    store = RecordingWifiSet(refuse=StoreFault.FULL)
    outcome = _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.SITE, wifi_set=store)
    assert all(reading.reachable for reading in outcome.site.speakers)


def test_a_failed_network_info_changes_nothing_the_pass_judges(home_site: FakeSite, tmp_path: Path) -> None:
    # The two speakers answer /networkInfo 404 (no body set): the pass reads them as reachable as
    # without sampling, and the set keeps their rows (UNANSWERED).
    store = RecordingWifiSet()
    sampled = _pass(home_site, _settings(tmp_path / "on"), kind=PassKind.SITE, wifi_set=store)
    asked = [request for request in home_site.requests if request.endswith("/networkInfo")]
    unsampled = _pass(home_site, _settings(tmp_path / "off", sampling=False), kind=PassKind.SITE, wifi_set=None)
    assert len(asked) == 2
    assert all(reading.reachable for reading in sampled.site.speakers)
    assert sampled.site.speakers == unsampled.site.speakers
    assert sampled.findings == unsampled.findings
    (recorded,) = store.recorded
    assert set(_states(recorded.entries).values()) == {NetworkState.UNANSWERED}


def test_a_pass_writes_the_real_database(home_site: FakeSite, tmp_path: Path) -> None:
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        _pass(_on_wifi_and_wired(home_site), _settings(tmp_path), kind=PassKind.SITE, wifi_set=db)
        stored = db.wifi_speakers()
    assert stored.skipped == 0
    assert [(s.device_id, s.address.text, s.interface.name) for s in stored.speakers] == [
        ("F0F000000003", "192.0.2.11", "wlan0")
    ]


def test_the_serve_loop_hands_its_wifi_set_to_every_regular_pass(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    clock = FakeClock(NOW)
    store = RecordingWifiSet()
    opener = site_opener(transport=_on_wifi_and_wired(home_site).transport(), clock=clock)
    ports = ServePorts(
        open_site=lambda: opener(settings),
        store=FileStateStore(state_file(settings.state), clock=clock, create=True),
        notifiers=(SpyNotifier("ntfy"),),
        clock=clock,
        wifi_set=store,
    )
    exits: list[int] = []
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=exits.append, monotonic=ManualMonotonic())
    loop = ServeLoop(ports, serve_config(settings, notifiers=["ntfy"]), seams=ServeSeams(deadline=deadline))
    loop.run(ClockedStop(clock, waits=1))
    # The first pass is a station pass, the second a site pass; both recorded the set.
    assert [recorded.read_at - NOW for recorded in store.recorded] == [0, SITE_S]


def test_a_speaker_the_device_list_dropped_leaves_the_set_after_an_hour(home_site: FakeSite, tmp_path: Path) -> None:
    # Both on Wi-Fi; then the service drops 192.0.2.11 and the box is gone: each pass reads it at its
    # last-known address, unanswered, which keeps its row no longer once the hour has passed.
    site = _on_wifi_and_wired(home_site)
    site.speakers["192.0.2.12"].network_info = site.speakers["192.0.2.11"].network_info
    settings = _settings(tmp_path)
    with WatchdogDb.open(tmp_path / "watchdog.sqlite") as db:
        _pass(site, settings, kind=PassKind.SITE, wifi_set=db)
        both = _wifi_ids(db)
        site.list_only("192.0.2.12")
        site.speakers["192.0.2.11"].reachable = False
        within = _pass(site, settings, kind=PassKind.SITE, wifi_set=db, now=NOW + SITE_S)
        kept = _wifi_ids(db)
        _pass(site, settings, kind=PassKind.SITE, wifi_set=db, now=NOW + SET_RETIRE_AFTER_S + SITE_S)
        after = _wifi_ids(db)
    assert both == ["F0F000000003", "F0F00000000D"]
    assert within.site.read_at_last_known_address == ("F0F000000003",)
    assert kept == both
    assert after == ["F0F00000000D"]
```

Patch `tests/fixtures/README.md`, `tests/fixtures/speaker/network_info_wifi.xml`, `tests/fixtures/speaker/network_info_wired.xml`, `tests/test_store_sqlite.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/fixtures/README.md b/tests/fixtures/README.md
index 4adf90e..dc9849d 100644
--- a/tests/fixtures/README.md
+++ b/tests/fixtures/README.md
@@ -51,6 +51,22 @@ provenance, not a substitute for that check.
 | `clock_time_2015.xml`           | derived from `clock_time_ok.xml`: `utcTime="1436214410"`                                                                                                                                                                                  | the 2015-07-06 reset a power cut produces                                                 |
 | `clock_time_fw20.xml`           | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/clockTime` body                                               |
 
+`network_info_wifi.xml` and `network_info_wired.xml` are re-typed, not run through
+`redact_captures.py`: their structure is the `/networkInfo` answer measured on two speakers on
+2026-12-05 (design `docs/plans/2026-12-05-wifi-sampler-design.md`, section 2): `<networkInfo
+wifiProfileCount="1"><interfaces>`, one `<interface>` per interface with `type`, `name`,
+`macAddress`, `ipAddress` and `state`, and on a Wi-Fi interface `ssid`, `frequencyKHz`, `signal`
+and `mode`. The interface names, states, the Wi-Fi interface's `frequencyKHz` and `signal` are the
+measured ones; MACs are in the `F0F0` namespace, addresses in `192.0.2.0/24`, the SSID is the
+placeholder. The `type` and `mode` values and the disconnected interfaces' `frequencyKHz` and
+`signal` are placeholders (the design does not record them); the parser reads only `type`, `name`,
+`state` and `ipAddress`, and the judgement only `name` and `state`.
+
+| File                     | Provenance                         | Stands for                                                                    |
+|--------------------------|------------------------------------|-------------------------------------------------------------------------------|
+| `network_info_wifi.xml`  | re-typed in the measured structure | a Wi-Fi speaker: `eth0` disconnected, `wlan0` connected, `wlan1` disconnected |
+| `network_info_wired.xml` | re-typed in the measured structure | a wired speaker: `eth0` connected, `wlan0` disconnected with no address       |
+
 ## wifi/
 
 Re-typed, not run through `redact_captures.py`: the format (line by line, tabs kept, including the
diff --git a/tests/fixtures/speaker/network_info_wifi.xml b/tests/fixtures/speaker/network_info_wifi.xml
new file mode 100644
index 0000000..3e2a339
--- /dev/null
+++ b/tests/fixtures/speaker/network_info_wifi.xml
@@ -0,0 +1 @@
+<?xml version="1.0" encoding="UTF-8" ?><networkInfo wifiProfileCount="1"><interfaces><interface type="ETHERNET_INTERFACE" name="eth0" macAddress="F0F000000021" ipAddress="" state="NETWORK_ETHERNET_DISCONNECTED" /><interface type="WIFI_INTERFACE" name="wlan0" macAddress="F0F000000022" ipAddress="192.0.2.21" ssid="Example-SSID" frequencyKHz="5560000" state="NETWORK_WIFI_CONNECTED" signal="EXCELLENT_SIGNAL" mode="STATION" /><interface type="WIFI_INTERFACE" name="wlan1" macAddress="F0F000000023" ipAddress="" ssid="" frequencyKHz="0" state="NETWORK_WIFI_DISCONNECTED" signal="NO_SIGNAL" mode="STATION" /></interfaces></networkInfo>
\ No newline at end of file
diff --git a/tests/fixtures/speaker/network_info_wired.xml b/tests/fixtures/speaker/network_info_wired.xml
new file mode 100644
index 0000000..c52e88b
--- /dev/null
+++ b/tests/fixtures/speaker/network_info_wired.xml
@@ -0,0 +1 @@
+<?xml version="1.0" encoding="UTF-8" ?><networkInfo wifiProfileCount="1"><interfaces><interface type="ETHERNET_INTERFACE" name="eth0" macAddress="F0F000000024" ipAddress="192.0.2.22" state="NETWORK_ETHERNET_CONNECTED" /><interface type="WIFI_INTERFACE" name="wlan0" macAddress="F0F000000025" ipAddress="" ssid="" frequencyKHz="0" state="NETWORK_WIFI_DISCONNECTED" signal="NO_SIGNAL" mode="STATION" /></interfaces></networkInfo>
\ No newline at end of file
diff --git a/tests/test_store_sqlite.py b/tests/test_store_sqlite.py
index 1e3fde2..66457de 100644
--- a/tests/test_store_sqlite.py
+++ b/tests/test_store_sqlite.py
@@ -675,6 +675,22 @@ def test_an_unclear_speaker_keeps_its_row_as_it_was(tmp_path: Path) -> None:
     assert _set_rows(path) == [(SPEAKER_1, "Speaker 1", "192.0.2.5", "wlan0", 1, NOW)]
 
 
+def test_every_entry_stamps_seen_at_while_read_at_stays_the_last_answer(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    wired = {"device_id": SPEAKER_2, "ip": "192.0.2.6", "name": "Speaker 2"}
+    with _open(path) as db:
+        db.record_wifi_set([_entry(NetworkState.WIFI), _entry(NetworkState.WIRED, **wired)], read_at=NOW)
+        db.record_wifi_set([_entry(NetworkState.UNANSWERED), _entry(NetworkState.UNCLEAR, **wired)], read_at=NOW + 60)
+        unanswered = _rows(path, "SELECT device_id, read_at, seen_at FROM wifi_speaker ORDER BY device_id")
+        db.record_wifi_set([_entry(NetworkState.WIRED, **wired)], read_at=NOW + 120)
+
+    assert unanswered == [(SPEAKER_1, NOW, NOW + 60), (SPEAKER_2, NOW, NOW + 60)]
+    assert _rows(path, "SELECT device_id, read_at, seen_at FROM wifi_speaker ORDER BY device_id") == [
+        (SPEAKER_1, NOW, NOW + 60),
+        (SPEAKER_2, NOW + 120, NOW + 120),
+    ]
+
+
 def test_a_wifi_entry_without_an_interface_is_refused_and_nothing_of_the_set_is_written(tmp_path: Path) -> None:
     path = _db_path(tmp_path)
     broken = WifiSetEntry(
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_network_info.py tests/test_store_sqlite.py tests/test_wifi_set.py -q -p no:cacheprovider`

Expected: `4 errors` during collection (`cannot import name 'parse_network_info'`, `No module named 'soundtouch_watchdog.adapters.memory.wifi_set'`). The assertion-level RED is Step 5's battery.

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/memory/wifi_set.py`:

```python
"""An in-memory Wi-Fi set: the ``WifiSetStore`` port without a database, for the pass's tests.

It keeps every set a pass recorded, and the rows those sets leave by the store's rules
(``WIFI``/``WIRED`` replace a row, ``UNANSWERED`` refreshes the name and address of a row it holds,
``UNCLEAR`` changes nothing; every entry marks its row seen; an answer retires another speaker's row
at its address, and a row unseen for longer than ``SET_RETIRE_AFTER_S`` is retired), so
:meth:`RecordingWifiSet.wifi_speakers` answers what the real store would (a test runs both).
``refuse`` makes every call raise the store's own error, as a busy or full database does. Test
support only: it holds every recorded set for the test to read back.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ...domain.errors import StoreFault, WifiStoreError
from ...domain.shell import SpeakerAddress
from ...domain.wifi import SET_RETIRE_AFTER_S, NetworkState, WifiSetEntry, WifiSpeaker
from ..store.sqlite import StoredWifiSet

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["RecordedSet", "RecordingWifiSet"]


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedSet:
    """One call of ``record_wifi_set``, as it was made.

    Attributes:
        entries: The entries given.
        read_at: The pass's time given.
    """

    entries: tuple[WifiSetEntry, ...]
    read_at: int


class RecordingWifiSet:
    """A ``WifiSetStore`` that records every write and keeps the rows in a dict."""

    def __init__(self, *, refuse: StoreFault | None = None) -> None:
        """Start empty; ``refuse`` names the fault every call raises, ``None`` refuses nothing."""
        self.refuse = refuse
        self.recorded: list[RecordedSet] = []
        self._rows: dict[str, WifiSetEntry] = {}
        self._seen: dict[str, int] = {}

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Record ``entries`` and apply them to the rows, or raise the scripted fault first."""
        self._refuse()
        self.recorded.append(RecordedSet(entries=tuple(entries), read_at=read_at))
        for entry in entries:
            self._apply(entry)
        self._seen.update((entry.device_id, read_at) for entry in entries if entry.device_id in self._rows)
        for device_id in self._retired(entries, read_at=read_at):
            del self._rows[device_id]
            del self._seen[device_id]

    def wifi_speakers(self) -> StoredWifiSet:
        """The rows marked Wi-Fi whose address parses, by device id, as the real store reads them."""
        self._refuse()
        wifi = [row for _, row in sorted(self._rows.items()) if row.state is NetworkState.WIFI]
        speakers = tuple(speaker for speaker in map(_speaker, wifi) if speaker is not None)
        return StoredWifiSet(speakers=speakers, skipped=len(wifi) - len(speakers))

    def _refuse(self) -> None:
        if self.refuse is not None:
            raise WifiStoreError("scripted refusal", fault=self.refuse)

    def _retired(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> list[str]:
        answered = [entry for entry in entries if entry.state in {NetworkState.WIFI, NetworkState.WIRED}]
        taken = {entry.ip for entry in answered}
        owners = {entry.device_id for entry in answered}
        cutoff = read_at - SET_RETIRE_AFTER_S
        return [
            device_id
            for device_id, row in self._rows.items()
            if (row.ip in taken and device_id not in owners) or self._seen[device_id] < cutoff
        ]

    def _apply(self, entry: WifiSetEntry) -> None:
        held = self._rows.get(entry.device_id)
        match entry.state:
            case NetworkState.WIFI | NetworkState.WIRED:
                self._rows[entry.device_id] = entry
            case NetworkState.UNANSWERED if held is not None:
                self._rows[entry.device_id] = replace(held, name=entry.name, ip=entry.ip)
            case _:
                pass


def _speaker(row: WifiSetEntry) -> WifiSpeaker | None:
    if row.interface is None:
        return None
    try:
        address = SpeakerAddress(row.ip)
    except ValueError:
        return None
    return WifiSpeaker(device_id=row.device_id, name=row.name, address=address, interface=row.interface)
```

Create `src/soundtouch_watchdog/application/wifi_set.py`:

```python
"""The set of Wi-Fi speakers, as a regular pass reads it: one entry per speaker seen, then one write.

A pass sees a speaker the service's device list names, and one that answered. A speaker read at its
last-known address because the list no longer names it, and that did not answer there, is not seen
and gives no entry: the store retires a row no pass saw for
:data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S`, so a speaker that left the site leaves
the set within that hour.

Each reading of a seen speaker is judged by its ``/networkInfo`` answer
(:func:`~soundtouch_watchdog.domain.wifi.judge_network`): ``WIFI`` with the interface the sampler
probes, ``WIRED``, or ``UNANSWERED`` when the speaker did not answer or its ``/networkInfo`` read
failed, which keeps the stored row as the last good read left it and only refreshes its name and
address (design 6, owner decision Q4). An answer that is neither is ``UNCLEAR``, which changes no
row but marks the speaker seen. A connected Wi-Fi interface whose name
:class:`~soundtouch_watchdog.domain.wifi.Interface` refuses is ``UNCLEAR`` too, with one warning
naming the speaker and the refused value's length, never the value: it would reach a root shell on
the speaker (plan decision D-4).

The set is advisory to the sampler, so a refused write is a warning and the pass goes on.

Memory: one entry per reading given, held for the one write; nothing is kept between passes.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..domain.errors import WifiStoreError
from ..domain.wifi import WifiSetEntry, judge_network

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from ..domain.readings import SpeakerReading
    from .ports import WifiSetStore

__all__ = ["record_wifi_set", "wifi_set_entries"]

logger = logging.getLogger(__name__)


def wifi_set_entries(
    readings: Sequence[SpeakerReading], *, listed: Collection[str], exclude: Collection[str]
) -> tuple[WifiSetEntry, ...]:
    """Judge each reading of a seen speaker for the Wi-Fi set.

    Args:
        readings: The pass's speaker readings.
        listed: The device ids the service's device list named in this pass; a reading that did
            not answer gives an entry only when its speaker is among them.
        exclude: Speaker names and device ids never in the set; a reading matching either, exactly,
            gives no entry.

    Returns:
        One entry per seen speaker that is not excluded, in the readings' order, keyed by the id,
        name and address the reading resolved to.
    """
    resolved = (reading.resolved() for reading in readings)
    return tuple(_entry(reading) for reading in resolved if _seen(reading, listed) and not _excluded(reading, exclude))


def record_wifi_set(
    store: WifiSetStore,
    readings: Sequence[SpeakerReading],
    *,
    listed: Collection[str],
    exclude: Collection[str],
    read_at: int,
) -> None:
    """Write the pass's view of the Wi-Fi set; a refused write is logged and swallowed.

    Args:
        store: Where the set is kept.
        readings: The pass's speaker readings.
        listed: The device ids the service's device list named in this pass.
        exclude: Speaker names and device ids never in the set.
        read_at: The pass's time, epoch seconds.
    """
    entries = wifi_set_entries(readings, listed=listed, exclude=exclude)
    try:
        store.record_wifi_set(entries, read_at=read_at)
    except WifiStoreError as exc:
        # The sampler keeps probing the set it has; the next pass writes it again.
        logger.warning(
            "Wi-Fi set not recorded (%s): %s; the sampler keeps the set it has",
            exc.fault.value,
            exc.detail,
            extra={"wifi_store_fault": exc.fault.value},
        )


def _seen(reading: SpeakerReading, listed: Collection[str]) -> bool:
    return reading.reachable or reading.device.device_id in listed


def _excluded(reading: SpeakerReading, exclude: Collection[str]) -> bool:
    device = reading.device
    return device.device_id in exclude or device.name in exclude


def _entry(reading: SpeakerReading) -> WifiSetEntry:
    # An unreachable reading says nothing about the link, whatever it carries: UNANSWERED keeps the row.
    judgement = judge_network(reading.network if reading.reachable else None)
    device = reading.device
    if judgement.refused_name_length is not None:
        _warn_refused(reading, judgement.refused_name_length)
    return WifiSetEntry(
        device_id=device.device_id, name=device.name, ip=device.ip, state=judgement.state, interface=judgement.interface
    )


def _warn_refused(reading: SpeakerReading, length: int) -> None:
    device = reading.device
    logger.warning(
        "Wi-Fi set: %s (%s) names a connected Wi-Fi interface that is not wlan0 to wlan9 (%d characters); "
        "it is left out of the set",
        device.name,
        device.device_id,
        length,
        extra={"device_id": device.device_id},
    )
```

Patch `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/adapters/memory/site.py`, `src/soundtouch_watchdog/adapters/site_access.py`, `src/soundtouch_watchdog/adapters/speaker/parse.py`, `src/soundtouch_watchdog/adapters/speaker/reader.py`, `src/soundtouch_watchdog/adapters/store/sqlite.py`, `src/soundtouch_watchdog/application/ports.py`, `src/soundtouch_watchdog/application/serve.py`, `src/soundtouch_watchdog/application/watch_pass.py`, `src/soundtouch_watchdog/domain/readings.py`, `src/soundtouch_watchdog/domain/wifi.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index dcc9456..5a922ab 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -1833,6 +1833,7 @@ def pass_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> Pa
         ),
         wedge_repair=wedge_repair_policy(settings),
         latch_words=latch_words(repair.kinds),
+        wifi_exclude=frozenset(settings.wifi.exclude),
     )
 
 
diff --git a/src/soundtouch_watchdog/adapters/memory/site.py b/src/soundtouch_watchdog/adapters/memory/site.py
index 51a67c4..0826934 100644
--- a/src/soundtouch_watchdog/adapters/memory/site.py
+++ b/src/soundtouch_watchdog/adapters/memory/site.py
@@ -36,12 +36,20 @@ __all__ = [
     "TickingClock",
 ]
 
-_SPEAKER_PATHS = {"/info": "info", "/presets": "presets", "/sources": "sources", "/clockTime": "clock_time"}
+_SPEAKER_PATHS = {
+    "/info": "info",
+    "/presets": "presets",
+    "/sources": "sources",
+    "/clockTime": "clock_time",
+    "/networkInfo": "network_info",
+}
 
 
 class FakeSpeaker:
     """One speaker's bodies. Set ``reachable = False`` to make every request to it refuse.
 
+    ``network_info`` is the ``/networkInfo`` body; ``None`` (the default) answers that path 404.
+
     ``now_playing_next`` holds ``(status, body)`` answers ``/now_playing`` gives first, one per
     read, before it falls back to ``now_playing``; ``after_press`` is the answer it gives from then
     on once a POWER press and its release were both taken (``None`` leaves it unchanged).
@@ -72,6 +80,7 @@ class FakeSpeaker:
         self.reachable = reachable
         self.now_playing_next: list[tuple[int, bytes]] = []
         self.after_press: tuple[int, bytes] | None = None
+        self.network_info: bytes | None = None
 
 
 class FakeStream:
@@ -411,11 +420,7 @@ class FakeSite:
             return self._key(request, speaker)
         if request.method == "POST" and request.url.path == "/storePreset":
             return self._store(request)
-        attribute = _SPEAKER_PATHS.get(request.url.path)
-        if attribute is None:
-            return httpx2.Response(404)
-        body: bytes = getattr(speaker, attribute)
-        return httpx2.Response(200, content=body)
+        return _get(speaker, request.url.path)
 
     def _key(self, request: httpx2.Request, speaker: FakeSpeaker) -> httpx2.Response:
         ip = request.url.host
@@ -456,6 +461,13 @@ class FakeSite:
         return json.dumps({"success": True, "data": data}).encode()
 
 
+def _get(speaker: FakeSpeaker, path: str) -> httpx2.Response:
+    # A path the speaker holds no body for answers 404, as a real speaker's unknown path does.
+    attribute = _SPEAKER_PATHS.get(path)
+    body: bytes | None = None if attribute is None else getattr(speaker, attribute)
+    return httpx2.Response(404) if body is None else httpx2.Response(200, content=body)
+
+
 def _registry_body(service_base: str) -> bytes:
     """A BMX registry advertising the service's own host, as a correctly configured one does."""
     services = [
diff --git a/src/soundtouch_watchdog/adapters/site_access.py b/src/soundtouch_watchdog/adapters/site_access.py
index 2bb5382..812c3c2 100644
--- a/src/soundtouch_watchdog/adapters/site_access.py
+++ b/src/soundtouch_watchdog/adapters/site_access.py
@@ -11,7 +11,7 @@ import httpx2
 from ..application.site import SiteAccess
 from .aftertouch.client import AfterTouchClient, ServiceCallLimits
 from .deadline_transport import DeadlineTransport
-from .speaker.reader import HttpSpeakerReader
+from .speaker.reader import HttpSpeakerReader, NetworkSpeakerReader
 from .stream.prober import HttpStreamProber
 
 if TYPE_CHECKING:
@@ -54,6 +54,8 @@ def site_opener(
     @contextmanager
     def open_site(settings: WatchdogSettings) -> Generator[SiteAccess]:
         limits = settings.timeouts
+        # The sixth GET, /networkInfo, only while Wi-Fi sampling is on: it feeds nothing else.
+        reader = NetworkSpeakerReader if settings.wifi.enabled else HttpSpeakerReader
         with (
             httpx2.Client(timeout=limits.service_s, transport=transport or DeadlineTransport()) as service_http,
             httpx2.Client(timeout=limits.speaker_s, transport=transport or DeadlineTransport()) as speaker_http,
@@ -69,9 +71,7 @@ def site_opener(
                     ),
                     clock=monotonic,
                 ),
-                speakers=HttpSpeakerReader(
-                    speaker_http, budget_s=limits.speaker_budget_s, clock=monotonic, now=real_clock.now
-                ),
+                speakers=reader(speaker_http, budget_s=limits.speaker_budget_s, clock=monotonic, now=real_clock.now),
                 prober=HttpStreamProber(
                     stream_http,
                     max_bytes=limits.stream_max_bytes,
diff --git a/src/soundtouch_watchdog/adapters/speaker/parse.py b/src/soundtouch_watchdog/adapters/speaker/parse.py
index c28f815..7119c7a 100644
--- a/src/soundtouch_watchdog/adapters/speaker/parse.py
+++ b/src/soundtouch_watchdog/adapters/speaker/parse.py
@@ -15,12 +15,14 @@ from lxml import etree
 from soundtouch_watchdog.domain.locations import decode_stream
 from soundtouch_watchdog.domain.readings import RADIO_SOURCE, NowPlaying, Preset, SpeakerInfo
 from soundtouch_watchdog.domain.text import exception_text
+from soundtouch_watchdog.domain.wifi import NetworkInfo, NetworkInterface
 
 __all__ = [
     "MAX_BODY_BYTES",
     "SpeakerBodyError",
     "parse_clock",
     "parse_info",
+    "parse_network_info",
     "parse_now_playing",
     "parse_presets",
     "parse_radio_ready",
@@ -151,6 +153,46 @@ def parse_clock(body: bytes) -> int | None:
     return parsed if parsed > 0 else None
 
 
+def parse_network_info(body: bytes) -> NetworkInfo:
+    """Read ``/networkInfo``: one interface per ``interfaces/interface`` element, in the answer's order.
+
+    Only the attributes the Wi-Fi set is judged by are kept (``type``, ``name``, ``state`` and
+    ``ipAddress``); a missing one reads as ``""``. The values are kept as the speaker wrote them:
+    the interface name is untrusted until :class:`~soundtouch_watchdog.domain.wifi.Interface`
+    accepts it. Memory: the one capped body and one small record per element in it.
+
+    Args:
+        body: The answer's body.
+
+    Returns:
+        The interfaces the answer lists.
+
+    Raises:
+        SpeakerBodyError: The body is over :data:`MAX_BODY_BYTES`, not XML, or not ``<networkInfo>``.
+
+    Examples:
+        >>> body = b'<networkInfo><interfaces><interface name="wlan0"/></interfaces></networkInfo>'
+        >>> parse_network_info(body).interfaces[0].name
+        'wlan0'
+        >>> parse_network_info(b"<info/>")
+        Traceback (most recent call last):
+        ...
+        soundtouch_watchdog.adapters.speaker.parse.SpeakerBodyError: expected <networkInfo>, got <info>
+    """
+    root = _parse(body, "networkInfo")
+    return NetworkInfo(
+        interfaces=tuple(
+            NetworkInterface(
+                kind=element.get("type", ""),
+                name=element.get("name", ""),
+                state=element.get("state", ""),
+                ip=element.get("ipAddress", ""),
+            )
+            for element in root.iterfind("interfaces/interface")
+        )
+    )
+
+
 def _refuse_oversized(body: bytes) -> None:
     if len(body) > MAX_BODY_BYTES:
         raise SpeakerBodyError(f"refusing a {len(body)} bytes body (limit {MAX_BODY_BYTES})")
diff --git a/src/soundtouch_watchdog/adapters/speaker/reader.py b/src/soundtouch_watchdog/adapters/speaker/reader.py
index d0a754c..d1cc345 100644
--- a/src/soundtouch_watchdog/adapters/speaker/reader.py
+++ b/src/soundtouch_watchdog/adapters/speaker/reader.py
@@ -18,6 +18,7 @@ from .parse import (
     SpeakerBodyError,
     parse_clock,
     parse_info,
+    parse_network_info,
     parse_now_playing,
     parse_presets,
     parse_radio_ready,
@@ -27,7 +28,9 @@ from .parse import (
 if TYPE_CHECKING:
     from collections.abc import Callable
 
-__all__ = ["SPEAKER_PORT", "HttpSpeakerReader"]
+    from soundtouch_watchdog.domain.wifi import NetworkInfo
+
+__all__ = ["SPEAKER_PORT", "HttpSpeakerReader", "NetworkSpeakerReader"]
 
 SPEAKER_PORT = 8090
 
@@ -37,7 +40,10 @@ def _wall_seconds() -> int:
 
 
 class HttpSpeakerReader:
-    """Reads a speaker with five sequential GETs; see Task 7 for why they are sequential."""
+    """Reads a speaker with five sequential GETs; see Task 7 for why they are sequential.
+
+    :class:`NetworkSpeakerReader` adds a sixth, ``/networkInfo``, under the same deadline.
+    """
 
     def __init__(
         self,
@@ -66,6 +72,9 @@ class HttpSpeakerReader:
         One deadline spans every request to the speaker, so one that answers each request slowly
         but inside its timeout still cannot hold the pass past ``budget_s``. That includes the
         clock: an unreadable clock is only ``clock_epoch=None``, but a spent budget is unreachable.
+        A :class:`NetworkSpeakerReader` makes its sixth GET last, under the same deadline, and
+        nothing about it changes the verdict: any failure of it, a budget spent before it
+        included, is only ``network=None``.
         """
         deadline = Deadline.after(self._budget_s, clock=self._monotonic)
         try:
@@ -76,6 +85,7 @@ class HttpSpeakerReader:
             playing = parse_now_playing(now_playing)
             wedged = wedged_by(playing)
             clock_epoch, clock_read_at = self._clock(device, deadline)
+            network = self._network_info(device, deadline)
         except (httpx2.HTTPError, httpx2.InvalidURL, SpeakerBodyError) as exc:
             # httpx2.InvalidURL is NOT a subclass of HTTPError; the URL is built from the device's
             # IP (validated at the AfterTouch client boundary), but catching it here too means a
@@ -91,6 +101,7 @@ class HttpSpeakerReader:
             playing=playing,
             clock_epoch=clock_epoch,
             clock_read_at=clock_read_at,
+            network=network,
         )
 
     def read_clock(self, device: DeviceRef) -> ClockReading:
@@ -116,6 +127,10 @@ class HttpSpeakerReader:
             return None, None
         return epoch, (None if epoch is None else self._now())
 
+    def _network_info(self, device: DeviceRef, deadline: Deadline) -> NetworkInfo | None:
+        """The sixth read, which only :class:`NetworkSpeakerReader` makes: none here."""
+        return None
+
     def _get(self, device: DeviceRef, path: str, deadline: Deadline, *, keep_error_body: bool = False) -> bytes:
         # httpx2.URL builds the request from host/port parts and brackets an IPv6 host itself;
         # an f-string here would put a bare "::1:8090" in the URL, which httpx2 then reads as
@@ -132,3 +147,20 @@ class HttpSpeakerReader:
                 return read_capped(response, limit=MAX_BODY_BYTES, deadline=deadline)
         except BodyRefusedError as exc:
             raise SpeakerBodyError(f"{url}: {exception_text(exc)}") from exc
+
+
+class NetworkSpeakerReader(HttpSpeakerReader):
+    """Reads a speaker as :class:`HttpSpeakerReader` does, then ``/networkInfo`` for the Wi-Fi set.
+
+    Used only while Wi-Fi sampling is on. The sixth GET is advisory: whatever happens to it, the
+    reading is the one the five reads made, with ``network=None``.
+    """
+
+    def _network_info(self, device: DeviceRef, deadline: Deadline) -> NetworkInfo | None:
+        """Read ``/networkInfo`` under the speaker's deadline; any failure is only ``None``."""
+        # Every failure ends here, inside read()'s try: one that escaped would make a speaker that
+        # answered all five reads unreachable over a read only the Wi-Fi set needs (plan M2).
+        try:
+            return parse_network_info(self._get(device, "/networkInfo", deadline))
+        except httpx2.HTTPError, httpx2.InvalidURL, SpeakerBodyError:
+            return None
diff --git a/src/soundtouch_watchdog/adapters/store/sqlite.py b/src/soundtouch_watchdog/adapters/store/sqlite.py
index d082ec7..98eed6f 100644
--- a/src/soundtouch_watchdog/adapters/store/sqlite.py
+++ b/src/soundtouch_watchdog/adapters/store/sqlite.py
@@ -55,7 +55,7 @@ from ...domain.errors import (
 )
 from ...domain.shell import SpeakerAddress
 from ...domain.text import exception_text
-from ...domain.wifi import Interface, NetworkState, Sample, WifiSpeaker
+from ...domain.wifi import SET_RETIRE_AFTER_S, Interface, NetworkState, Sample, WifiSpeaker
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Generator, Sequence
@@ -104,7 +104,8 @@ CREATE TABLE sample (
 ) WITHOUT ROWID;
 CREATE TABLE wifi_speaker (
     device_id TEXT PRIMARY KEY, name TEXT NOT NULL, ip TEXT NOT NULL,
-    interface TEXT, wifi INTEGER NOT NULL, read_at INTEGER NOT NULL
+    interface TEXT, wifi INTEGER NOT NULL, read_at INTEGER NOT NULL,
+    seen_at INTEGER NOT NULL              -- the last pass that saw the speaker, epoch seconds
 );
 CREATE TABLE import_done (
     source TEXT PRIMARY KEY, imported_at INTEGER NOT NULL,
@@ -135,12 +136,17 @@ _WRITER_PRAGMAS = (
 # The columns in schema order, which is the order of Sample's fields (a test pins the two together).
 _SAMPLE_FIELDS = tuple(field.name for field in dataclasses.fields(Sample))
 _INSERT_SAMPLE = "INSERT OR IGNORE INTO sample VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
+# seen_at is set on insert only because the column is NOT NULL; _MARK_SEEN stamps every entry's row.
 _UPSERT_SPEAKER = (
-    "INSERT INTO wifi_speaker (device_id, name, ip, interface, wifi, read_at) VALUES (?, ?, ?, ?, ?, ?) "
+    "INSERT INTO wifi_speaker (device_id, name, ip, interface, wifi, read_at, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
     "ON CONFLICT (device_id) DO UPDATE SET name = excluded.name, ip = excluded.ip, "
     "interface = excluded.interface, wifi = excluded.wifi, read_at = excluded.read_at"
 )
 _REFRESH_ADDRESS = "UPDATE wifi_speaker SET name = ?, ip = ? WHERE device_id = ?"
+_MARK_SEEN = "UPDATE wifi_speaker SET seen_at = ? WHERE device_id = ?"
+# A row an answer of this set wrote carries this set's read_at; every other row at that address is stale.
+_RETIRE_AT_ADDRESS = "DELETE FROM wifi_speaker WHERE ip = ? AND read_at <> ?"
+_RETIRE_UNSEEN = "DELETE FROM wifi_speaker WHERE seen_at < ?"
 _SELECT_WIFI = "SELECT device_id, name, ip, interface FROM wifi_speaker WHERE wifi = 1 ORDER BY device_id"
 
 
@@ -469,10 +475,10 @@ def _record_entry(connection: sqlite3.Connection, entry: WifiSetEntry, *, read_a
     match entry.state:
         case NetworkState.WIFI:
             connection.execute(
-                _UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, _interface_name(entry), 1, read_at)
+                _UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, _interface_name(entry), 1, read_at, read_at)
             )
         case NetworkState.WIRED:
-            connection.execute(_UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, None, 0, read_at))
+            connection.execute(_UPSERT_SPEAKER, (entry.device_id, entry.name, entry.ip, None, 0, read_at, read_at))
         case NetworkState.UNANSWERED:
             # Keeps the Wi-Fi status and its read time from the last good read; refreshes a row only.
             connection.execute(_REFRESH_ADDRESS, (entry.name, entry.ip, entry.device_id))
@@ -480,6 +486,19 @@ def _record_entry(connection: sqlite3.Connection, entry: WifiSetEntry, *, read_a
             pass
 
 
+def _retire(connection: sqlite3.Connection, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
+    """Mark every entry's speaker seen, then delete the rows the set no longer holds.
+
+    A speaker that answered (``WIFI`` or ``WIRED``) takes its address from every row of another
+    speaker there: the sampler would log in at that address and read another box. A row no pass saw
+    for :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S` goes: its speaker left the site.
+    """
+    connection.executemany(_MARK_SEEN, ((read_at, entry.device_id) for entry in entries))
+    answered = (entry for entry in entries if entry.state in {NetworkState.WIFI, NetworkState.WIRED})
+    connection.executemany(_RETIRE_AT_ADDRESS, ((entry.ip, read_at) for entry in answered))
+    connection.execute(_RETIRE_UNSEEN, (read_at - SET_RETIRE_AFTER_S,))
+
+
 class WatchdogDb:
     """One connection to the watchdog's database; a thread opens its own.
 
@@ -622,10 +641,14 @@ class WatchdogDb:
 
         ``WIFI`` stores the speaker as Wi-Fi with its interface, ``WIRED`` as not Wi-Fi; both stamp
         ``read_at``. ``UNANSWERED`` refreshes the name and address of a speaker the set holds and
-        keeps the rest; ``UNCLEAR`` changes nothing.
+        keeps the rest; ``UNCLEAR`` changes nothing. Every entry stamps its row's ``seen_at``. Then
+        an answer (``WIFI``, ``WIRED``) retires every row of another speaker at its address, and
+        every row whose ``seen_at`` is older than ``read_at`` less
+        :data:`~soundtouch_watchdog.domain.wifi.SET_RETIRE_AFTER_S` is retired; its samples stay
+        for retention to age out.
 
         Args:
-            entries: One entry per speaker the pass read.
+            entries: One entry per speaker the pass saw.
             read_at: The pass's time, epoch seconds.
 
         Raises:
@@ -635,3 +658,4 @@ class WatchdogDb:
         with _translated(), _immediate(self._connection):
             for entry in entries:
                 _record_entry(self._connection, entry, read_at=read_at)
+            _retire(self._connection, entries, read_at=read_at)
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index db8a964..140399b 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -574,6 +574,8 @@ class SampleSink(Protocol):
 class WifiSetStore(Protocol):
     """The set of Wi-Fi speakers: written by a site pass, read by the sampler every round.
 
+    A write marks every entry's speaker seen; a speaker that answered takes its address from every
+    other row there, and a row no write saw for ``SET_RETIRE_AFTER_S`` is retired.
     A refused read or write raises :class:`~soundtouch_watchdog.domain.errors.WifiStoreError`
     naming its fault (busy, full, damaged, other); a refused write leaves the set as it was.
     """
diff --git a/src/soundtouch_watchdog/application/serve.py b/src/soundtouch_watchdog/application/serve.py
index 47eee50..7725715 100644
--- a/src/soundtouch_watchdog/application/serve.py
+++ b/src/soundtouch_watchdog/application/serve.py
@@ -184,7 +184,17 @@ if TYPE_CHECKING:
     from .delivery import Delivery
     from .floor_gate import Gated
     from .pass_guard import DeadlineBudget, StateLock
-    from .ports import Clock, ClockSetter, Heartbeat, KeyPresser, Notifier, PresetStorer, RepairWriter, StateStore
+    from .ports import (
+        Clock,
+        ClockSetter,
+        Heartbeat,
+        KeyPresser,
+        Notifier,
+        PresetStorer,
+        RepairWriter,
+        StateStore,
+        WifiSetStore,
+    )
     from .site import SiteAccess
     from .state import StoredState
     from .watch_pass import PassConfig, PassOutcome
@@ -297,6 +307,8 @@ class ServePorts:
         check_wifi_db: Checks the Wi-Fi sample database at the start and moves a damaged one
             aside, given the clock's reading to name it by; returns where it moved it, or ``None``.
             ``None`` while sampling is off: a site that does not sample never opens or checks the file.
+        wifi_set: Where each site and station pass records the set of Wi-Fi speakers
+            (:mod:`.wifi_set`); ``None`` while Wi-Fi sampling is off, and then nothing is recorded.
     """
 
     open_site: Callable[[], AbstractContextManager[SiteAccess]]
@@ -311,6 +323,7 @@ class ServePorts:
     key_presser: KeyPresser | None = None
     preset_storer: PresetStorer | None = None
     check_wifi_db: Callable[[int], Path | None] | None = None
+    wifi_set: WifiSetStore | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -978,6 +991,7 @@ class ServeLoop:
                 clock_repair=clocks,
                 account_repair=accounts,
                 wedge_repair=presses,
+                wifi_set=self._ports.wifi_set,
             )
 
     def _deliver(self, outcome: PassOutcome, guard: PassGuard) -> None:
diff --git a/src/soundtouch_watchdog/application/watch_pass.py b/src/soundtouch_watchdog/application/watch_pass.py
index d5e5584..117b54f 100644
--- a/src/soundtouch_watchdog/application/watch_pass.py
+++ b/src/soundtouch_watchdog/application/watch_pass.py
@@ -86,6 +86,7 @@ from .account_repair import AccountRepairRun, repair_first_account
 from .clock_repair import ClockRepairRun, repair_clocks
 from .site import read_site
 from .wedge_repair import WedgePorts, WedgeRepairRun, run_press
+from .wifi_set import record_wifi_set
 
 if TYPE_CHECKING:
     from collections.abc import Callable, Collection, Mapping
@@ -105,7 +106,7 @@ if TYPE_CHECKING:
     from .account_repair import AccountRepairPorts, AccountRepairResult
     from .clock_repair import ClockRepairPorts
     from .pass_guard import PassGuard
-    from .ports import StateStore
+    from .ports import StateStore, WifiSetStore
     from .site import SiteAccess
     from .state import FirstPassSummary, StoredState
 
@@ -198,6 +199,7 @@ class PassConfig:
             account step, on what the clock step left of the repair budget.
         latch_words: What the site latch stops, as the configured kinds name it, for every line
             that announces the latch.
+        wifi_exclude: Speaker names and device ids the Wi-Fi set never holds.
     """
 
     policy: AlertPolicy
@@ -213,6 +215,7 @@ class PassConfig:
     latch_words: LatchWords
     tz: tzinfo | None = None
     wedge_repair: WedgePolicy = NO_WEDGE_REPAIR
+    wifi_exclude: frozenset[str] = frozenset()
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -296,6 +299,7 @@ def run_pass(
     clock_repair: ClockRepairPorts | None = None,
     account_repair: AccountRepairPorts | None = None,
     wedge_repair: WedgePorts | None = None,
+    wifi_set: WifiSetStore | None = None,
 ) -> PassOutcome:
     """Run one watched pass under the state lock and save its state.
 
@@ -316,6 +320,10 @@ def run_pass(
     repairs too. The wedge step (:mod:`.wedge_repair`) runs before the account step; a pass whose
     wedge step ran repairs no account: one repair per pass, site-wide.
 
+    While Wi-Fi sampling is on (``wifi_set`` given), a site or station pass records the set of
+    Wi-Fi speakers from what it read (:mod:`.wifi_set`), right after the read; a refused write is
+    a warning, never a failed pass.
+
     Args:
         access: Open connections for this pass; its clock supplies the pass's time.
         store: The state store; ``serve``'s creates the state file.
@@ -327,6 +335,7 @@ def run_pass(
             speaker's button through, with the settle's wait; ``None`` runs dry runs only.
         wedge_repair: The presser ``serve`` presses POWER through, with the settle's wait (a dry
             run waits its settle too); ``None`` runs dry runs only, waiting with ``time.sleep``.
+        wifi_set: The store the set of Wi-Fi speakers is written to; ``None`` while sampling is off.
 
     Returns:
         What the pass read, found and made due, and the state it saved. Nothing is delivered and
@@ -350,6 +359,7 @@ def run_pass(
         )
         width = pass_ending_width(prior, shortest=config.account_ending_chars, site=site)
         this = _Pass(kind, now, probe_stations, config, width)
+        _record_wifi_set(wifi_set, site, this)
         prior = _interrupted(prior, site, this)
         run = _clock_repair_run(access, this, ports=clock_repair, save=_saver(store, prior))
         clocked = _judged(_repaired(site, prior, this=this, run=run), this)
@@ -399,6 +409,16 @@ def run_pass(
     )
 
 
+def _record_wifi_set(store: WifiSetStore | None, site: SiteReading, this: _Pass) -> None:
+    # Every kind reads every speaker, but a station pass stands in for its tick's site pass (the
+    # first pass after a start is one), while a recheck only confirms held alerts and moves nothing
+    # else (PassKind): the set follows the regular cadence.
+    if store is None or this.kind is PassKind.RECHECK:
+        return
+    listed = frozenset(device.device_id for device in site.listed)
+    record_wifi_set(store, site.speakers, listed=listed, exclude=this.config.wifi_exclude, read_at=this.now)
+
+
 def _clock_repair_run(
     access: SiteAccess,
     this: _Pass,
diff --git a/src/soundtouch_watchdog/domain/readings.py b/src/soundtouch_watchdog/domain/readings.py
index 6df95e6..2d9d0b2 100644
--- a/src/soundtouch_watchdog/domain/readings.py
+++ b/src/soundtouch_watchdog/domain/readings.py
@@ -8,6 +8,10 @@ from __future__ import annotations
 
 from dataclasses import dataclass, replace
 from enum import StrEnum
+from typing import TYPE_CHECKING
+
+if TYPE_CHECKING:
+    from .wifi import NetworkInfo
 
 __all__ = [
     "RADIO_SOURCE",
@@ -142,7 +146,9 @@ class SpeakerReading:
     own wall time when ``clock_epoch`` was read: a pass reads speaker after speaker, so its start
     can lie minutes before this read, and a clock judged against that start would show the delay
     as drift. ``playing`` is what ``/now_playing`` named; ``None`` when it named nothing (a wedged
-    answer) or the speaker was not read.
+    answer) or the speaker was not read. ``network`` is what ``/networkInfo`` answered, read only
+    while Wi-Fi sampling is on; ``None`` when it was not asked, did not answer or answered garbage,
+    which says nothing about the speaker's other fields: that read never makes a reading unreachable.
     """
 
     device: DeviceRef
@@ -156,6 +162,7 @@ class SpeakerReading:
     clock_read_at: int | None = None
     stored_rows: tuple[StoredRow, ...] | None = None
     error: str = ""
+    network: NetworkInfo | None = None
 
     def resolved(self) -> SpeakerReading:
         """This reading, keyed by the id the speaker gave for itself.
@@ -164,7 +171,8 @@ class SpeakerReading:
         it; a speaker that answers ``/info`` then takes its own id and name. A box that answers
         with a DIFFERENT id than the one it was read as is not that speaker: the address has
         passed to another box (DHCP), so the speaker read as ``device`` did not answer, and
-        nothing the other box said is kept. A reading without ``/info`` is returned unchanged.
+        nothing the other box said is kept (its ``network`` included). A reading without ``/info``
+        is returned unchanged.
 
         Examples:
             >>> listed = DeviceRef("192.0.2.11", "192.0.2.11", "192.0.2.11")
diff --git a/src/soundtouch_watchdog/domain/wifi.py b/src/soundtouch_watchdog/domain/wifi.py
index e817671..a9123e8 100644
--- a/src/soundtouch_watchdog/domain/wifi.py
+++ b/src/soundtouch_watchdog/domain/wifi.py
@@ -20,6 +20,7 @@ from enum import StrEnum
 from .shell import RunEnd, SpeakerAddress
 
 __all__ = [
+    "SET_RETIRE_AFTER_S",
     "STATION_MARKER",
     "Interface",
     "IwLink",
@@ -44,6 +45,14 @@ __all__ = [
     "split_probe_output",
 ]
 
+#: How long a row of the Wi-Fi set outlives the last pass that saw its speaker, in seconds. A pass
+#: sees a speaker the service's device list names, and one that answered; neither for an hour means
+#: a speaker that left the site (sold, replaced, a new device id), or one switched off through a
+#: service outage, which the first pass it answers in, or is listed again in, adds back. An hour
+#: bounds the minutes the sampler probes a departed speaker to 60, and spans several site passes,
+#: so a list missing a speaker for one pass never drops a speaker that answers.
+SET_RETIRE_AFTER_S = 3600
+
 #: The line the probe echoes between the two ``iw`` calls. Only a session that got in prints it.
 STATION_MARKER = "===STATION==="
 
@@ -564,7 +573,8 @@ class NetworkState(StrEnum):
         WIRED: No Wi-Fi interface is connected, an Ethernet one is: the speaker is not sampled.
         UNANSWERED: No answer: the speaker's row in the set is kept as the last good read left it.
         UNCLEAR: An answer, but neither a usable Wi-Fi link nor a wired one, or a connected Wi-Fi
-            interface whose name :class:`Interface` refuses: the speaker is left out.
+            interface whose name :class:`Interface` refuses: the speaker is left out, and a row the
+            set holds for it is kept as the last good read left it.
     """
 
     WIFI = "wifi"
@@ -666,7 +676,7 @@ def judge_network(info: NetworkInfo | None) -> NetworkJudgement:
 
 @dataclass(frozen=True, slots=True, kw_only=True)
 class WifiSetEntry:
-    """One speaker's line for the Wi-Fi set, as a site pass writes it.
+    """One speaker's line for the Wi-Fi set, as a site pass writes it: one per speaker the pass saw.
 
     Attributes:
         device_id: The speaker's device id.
```

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index 650eb6a..2d9b798 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -72,6 +72,14 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   release before this one refuses every key it does not know, so rolling back to it then sets the
   whole state file aside as corrupt (every speaker's last-known-good is taken anew). The key is
   written only while a notice waits and is removed once a message delivered it.
+- While sampling is on, each site pass reads `/networkInfo` from every speaker, inside that
+  speaker's read budget, and records which speakers are on Wi-Fi and by which interface (`wlan0`
+  to `wlan9` only; another name is left out with a warning giving its length, never the name). A
+  failed `/networkInfo` never makes a speaker unreachable or changes an alert; the speaker keeps
+  what its last good answer recorded. A refused write of the set is a warning, never a failed pass.
+  A speaker the service no longer lists and that has not answered for an hour leaves the set, so
+  the sampler stops probing a speaker that left the site; a speaker answering at an address takes
+  it over at once, and the speaker the set held there before leaves the set.
 
 ### Changed
 - A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
diff --git a/CONFIG.md b/CONFIG.md
index 6012055..d11cb3c 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -1237,6 +1237,23 @@ every site shares.
 | `max_parallel`      | integer         | `8`     | Speakers probed at once, 1..64; more are probed in waves                   |
 | `retention_days`    | integer         | `14`    | Days of samples kept: 1..365                                               |
 
+Which speakers are Wi-Fi speakers, the pass finds out: while `enabled` is true, every site pass
+(and every station pass, which takes a site pass's place) asks each speaker it reads for
+`/networkInfo`, within the speaker's own read budget, and records the set the sampler probes. A
+speaker whose connected Wi-Fi interface is `wlan0` to `wlan9` joins the set with that interface;
+one on its Ethernet port leaves it. A speaker that does not answer, or whose `/networkInfo` answer
+fails, keeps what the last good answer recorded, with its name and address refreshed. A failed
+`/networkInfo` never makes a speaker unreachable or changes any alert. A connected Wi-Fi interface
+with any other name keeps the speaker out of the set and logs a warning that gives the name's
+length, never the name. `exclude` keeps a speaker out of the set and out of sampling.
+
+A speaker leaves the set once no pass has seen it for an hour: a pass sees the speakers the
+service's device list names and every speaker that answers. One the list no longer names, read at
+its last address without an answer, is not seen, so a sold or replaced speaker is probed for at most
+an hour. A speaker that answers at an address takes it over at once: the speaker the set held at
+that address before leaves the set, so the sampler never logs in there expecting the old one. A
+speaker that left the set joins it again on the first pass that finds it on Wi-Fi.
+
 Every value is checked whether or not sampling is on, so switching it on never meets a refusal the
 shipped file hid. Besides each key's range, these are refused (exit 78):
 
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_network_info.py tests/test_store_sqlite.py tests/test_wifi_set.py -q -p no:cacheprovider`

Expected: `114 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t11.json`:

```json
{
 "tests": [
  "tests/test_network_info.py",
  "tests/test_wifi_set.py",
  "tests/test_store_sqlite.py"
 ],
 "arms": [
  {
   "label": "network-failure-unreachable",
   "file": "src/soundtouch_watchdog/adapters/speaker/reader.py",
   "old": "        except httpx2.HTTPError, httpx2.InvalidURL, SpeakerBodyError:\n            return None\n",
   "new": "        except ():\n            return None\n"
  },
  {
   "label": "network-always",
   "file": "src/soundtouch_watchdog/adapters/speaker/reader.py",
   "old": "        \"\"\"The sixth read, which only :class:`NetworkSpeakerReader` makes: none here.\"\"\"\n        return None\n",
   "new": "        \"\"\"The sixth read, which only :class:`NetworkSpeakerReader` makes: none here.\"\"\"\n        return parse_network_info(self._get(device, \"/networkInfo\", deadline))\n"
  },
  {
   "label": "exclude-ignored",
   "file": "src/soundtouch_watchdog/application/wifi_set.py",
   "old": "    return device.device_id in exclude or device.name in exclude\n",
   "new": "    return False\n"
  },
  {
   "label": "refused-name-logged-with-value",
   "file": "src/soundtouch_watchdog/application/wifi_set.py",
   "old": "not wlan0 to wlan9 (%d characters); \"\n        \"it is left out of the set\",\n        device.name,\n        device.device_id,\n        length,\n",
   "new": "not wlan0 to wlan9 (%d characters, %s); \"\n        \"it is left out of the set\",\n        device.name,\n        device.device_id,\n        length,\n        [item.name for item in reading.network.interfaces] if reading.network else \"\",\n"
  },
  {
   "label": "unreachable-as-wired",
   "file": "src/soundtouch_watchdog/application/wifi_set.py",
   "old": "judge_network(reading.network if reading.reachable else None)",
   "new": "judge_network(reading.network)"
  },
  {
   "label": "store-error-raises",
   "file": "src/soundtouch_watchdog/application/wifi_set.py",
   "old": "    except WifiStoreError as exc:\n",
   "new": "    except () as exc:\n"
  },
  {
   "label": "recheck-records",
   "file": "src/soundtouch_watchdog/application/watch_pass.py",
   "old": "    if store is None or this.kind is PassKind.RECHECK:\n",
   "new": "    if store is None:\n"
  },
  {
   "label": "settings-exclude-dropped",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        wifi_exclude=frozenset(settings.wifi.exclude),\n",
   "new": ""
  },
  {
   "label": "retire-disabled",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    connection.execute(_RETIRE_UNSEEN, (read_at - SET_RETIRE_AFTER_S,))\n",
   "new": ""
  },
  {
   "label": "retire-off-by-sign",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "_RETIRE_UNSEEN = \"DELETE FROM wifi_speaker WHERE seen_at < ?\"",
   "new": "_RETIRE_UNSEEN = \"DELETE FROM wifi_speaker WHERE seen_at > ?\""
  },
  {
   "label": "fallback-still-entered",
   "file": "src/soundtouch_watchdog/application/wifi_set.py",
   "old": "    return reading.reachable or reading.device.device_id in listed\n",
   "new": "    return True\n"
  },
  {
   "label": "address-reuse-kept",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    connection.executemany(_RETIRE_AT_ADDRESS, ((entry.ip, read_at) for entry in answered))\n",
   "new": ""
  },
  {
   "label": "seen-only-wifi",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "    connection.executemany(_MARK_SEEN, ((read_at, entry.device_id) for entry in entries))\n",
   "new": "    connection.executemany(\n        _MARK_SEEN, ((read_at, entry.device_id) for entry in entries if entry.state is NetworkState.WIFI)\n    )\n"
  },
  {
   "label": "memory-retire-disabled",
   "file": "src/soundtouch_watchdog/adapters/memory/wifi_set.py",
   "old": " or self._seen[device_id] < cutoff\n",
   "new": "\n"
  },
  {
   "label": "memory-address-reuse-kept",
   "file": "src/soundtouch_watchdog/adapters/memory/wifi_set.py",
   "old": "(row.ip in taken and device_id not in owners) or ",
   "new": ""
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t11.json" --timeout 300 --log-dir "$SCR/arms-t11"`

Expected: `baseline: GREEN`, 15 `KILLED` lines (`network-failure-unreachable`, `network-always`, `exclude-ignored`, `refused-name-logged-with-value`, `unreachable-as-wired`, `store-error-raises`, `recheck-records`, `settings-exclude-dropped`, `retire-disabled`, `retire-off-by-sign`, `fallback-still-entered`, `address-reuse-kept`, `seen-only-wifi`, `memory-retire-disabled`, `memory-address-reuse-kept`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t11.txt` holding this message:

```text
feat(wifi): a regular pass reads /networkInfo and records the set of Wi-Fi speakers (31 Task 11)

While Wi-Fi sampling is on, the speaker reader makes a sixth GET, /networkInfo, last and under
the speaker's one deadline (NetworkSpeakerReader, chosen by site_access from wifi.enabled). The
read is advisory: any failure of it (an HTTP error, an invalid URL, a body the parser refuses, a
budget spent before it) leaves the reading exactly as the five reads made it, with network=None.
parse_network_info reads one NetworkInterface per interfaces/interface element through the capped
lxml parser; SpeakerReading gains network (last field; resolved() keeps it on a replace and drops
it with the other box's data).

application/wifi_set.py judges each reading of a speaker the pass saw (one the service's device
list names, or one that answered): WIFI with its interface, WIRED, UNANSWERED for an unreachable
speaker or a failed /networkInfo (the stored row keeps its last good read), UNCLEAR for an unclear
answer (no row changes), nothing for an excluded speaker (exact match on device id or name). A
connected Wi-Fi interface whose name Interface refuses is UNCLEAR with one warning naming the
speaker and the value's length, never the value (D-4). record_wifi_set writes the entries; a
WifiStoreError is a warning, never a failed pass.

Rows leave the set: wifi_speaker carries seen_at, which every entry stamps, and record_wifi_set
retires, in its one transaction, every row no pass saw for SET_RETIRE_AFTER_S (3600, domain/wifi.py)
and every row of another speaker at an address a WIFI or WIRED entry answered at. A speaker read at
its last-known address because the list no longer names it, and silent there, gives no entry, so a
departed speaker is probed for at most an hour; its samples stay for retention.

run_pass gains wifi_set (None while sampling is off) and records the set right after the site read
on SITE and STATION passes, with the device ids SiteReading.listed names: every kind reads every
speaker, a station pass takes its tick's site pass's place (the first pass after a start is one),
and a recheck moves nothing but held alerts.
PassConfig gains wifi_exclude from [watchdog.wifi] exclude; ServePorts gains wifi_set (last field)
and ServeLoop hands it to every pass. Building the real store for serve is the wiring task's.

Fixtures network_info_wifi.xml and network_info_wired.xml follow the structure measured in design
section 2. The test double RecordingWifiSet lives in adapters/memory/wifi_set.py.

Memory: per pass one entry per speaker seen, held for one write (the retire runs in SQLite);
the parse holds one capped body.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t11.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 12: M2 the sampler: rounds on the wall-clock grid, probes in waves, warnings capped, retention hourly

> **As the code now stands (`f0116a8`; the dedicated review):** the round error line passes through
> `without_url_secrets(describe_exception(error))`, not `type(error).__name__` and the bare error.
> The waves below are one bounded pool (D-31): `_probe` maps `_probe_unless_stopped` over the set on
> a `ThreadPoolExecutor(max_workers=max_parallel)`, each probe returning `None` without probing once
> the stop is set, the `None`s dropped. `_FAULT_TEXT` is a read-only mapping pinned
> to `StoreFault` by a doctest; the hourly cap is `HourlyCap` in `application/wifi_set.py`, shared
> with the set writer; the exclude list is matched by `domain.wifi.excludes`.

**Files:**
- Create: `src/soundtouch_watchdog/adapters/memory/wifi.py`
- Modify: `src/soundtouch_watchdog/adapters/speaker/wifi_probe.py`
- Create: `src/soundtouch_watchdog/application/sampler.py`
- Modify: `src/soundtouch_watchdog/domain/wifi.py`
- Test (new): `tests/test_sampler.py`
- Test: `tests/test_wifi_probe.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 8's `SampleSink` and `WifiSetStore` ports and `WifiStoreError`; Task 9's `WifiProber`; Task 7's `Sample` and `SshOutcome`; serve's `StopSignal`; the doubles `FakeClock` (`adapters/memory/site.py`) and `ClockedStop` (`adapters/memory/serve.py`).
- Produces (read off the built commit):
  - `adapters/memory/wifi.py`: `MemoryWifiStore(speakers: Sequence[WifiSpeaker], *, skipped: int=0, stored: Iterable[tuple[str, int]]=()) with .fail(method: str, fault: StoreFault, *, times: int=1) -> None, .write_round(samples: Sequence[Sample]) -> RoundWritten, .prune(device_id: str, *, before: int) -> int, .vacuum() -> None, .device_ids() -> tuple[str, ...], .wifi_speakers() -> StoredWifiSet, .record_wifi_set(entries: Sequence[WifiSetEntry], *, read_at: int) -> None`; `ProbeScript(outcome: SshOutcome = ..., error: str = ...)`; `ScriptedProber(clock: FakeClock | None=None, *, scripts: Mapping[str, ProbeScript] | None=None, durations_s: Sequence[float]=(), raise_on: Mapping[int, Exception] | None=None, gate: threading.Event | None=None) with .probe(speaker: WifiSpeaker, *, ts: int) -> Sample`; `JumpingStop(clock: FakeClock, *, waits: int, jumps: Mapping[int, int]) with .waited -> list[float], .is_set() -> bool, .set() -> None, .wait(timeout: float | None=None) -> bool`
  - `application/sampler.py`: `SamplerConfig(interval_s: int, exclude: frozenset[str], max_parallel: int, retention_s: int, tz: tzinfo | None)`; `SamplerPorts(sink: SampleSink, speakers: WifiSetStore, prober: WifiProber, clock: Clock)`; `Sampler(config: SamplerConfig, ports: SamplerPorts) with .start(stop: StopSignal) -> None, .alive -> bool, .join(timeout_s: float) -> None, .run(stop: StopSignal) -> None`

**Out of scope** - do NOT touch, though they look related:
- `serve.py`, composition and the restart of a dead thread (Task 13).
- The store module: the sampler reaches it only through the ports.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- a test needs real sleeps other than the stop test's blocked probe.

- [ ] **Step 1: Write the failing tests**

Rounds are driven by a wall clock that `ClockedStop.wait` advances instead of sleeping; the stop test uses real threads and a prober that blocks until released.

Create `tests/test_sampler.py`:

```python
"""The Wi-Fi sampler: rounds on the wall-clock grid, probes in waves, its warnings capped, retention hourly.

The sampler runs on its ports only: :class:`MemoryWifiStore` is its database (rounds, prunes, the
Wi-Fi set), :class:`ScriptedProber` its prober, and a :class:`ClockedStop` (or a
:class:`JumpingStop`, which also steps the wall clock) its stop signal, whose every wait moves the
:class:`FakeClock` instead of sleeping. So :meth:`Sampler.run` runs a day of rounds in the test's
own thread, in no time and in a fixed order. Real threads appear only where the behaviour IS
threads: the stop that arrives while a probe runs.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, timedelta, timezone
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.memory.serve import ClockedStop
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.memory.wifi import JumpingStop, MemoryWifiStore, ProbeScript, ScriptedProber
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.domain.errors import StoreFault
from soundtouch_watchdog.domain.shell import SpeakerAddress
from soundtouch_watchdog.domain.wifi import Interface, SshOutcome, WifiSpeaker

if TYPE_CHECKING:
    from datetime import tzinfo

    from soundtouch_watchdog.application.serve import StopSignal

SAMPLER_LOGGER = "soundtouch_watchdog.application.sampler"
#: 12:00:00 UTC, a whole hour.
NOON = 1_765_022_400
MINUTE = 60
HOUR = 3600
DAY = 86_400
RETENTION_S = 14 * DAY


def _speaker(number: int) -> WifiSpeaker:
    return WifiSpeaker(
        device_id=f"F0F00000000{number}",
        name=f"Speaker {number}",
        address=SpeakerAddress(f"192.0.2.{10 + number}"),
        interface=Interface("wlan0"),
    )


S1, S2, S3 = _speaker(1), _speaker(2), _speaker(3)


def _sampler(
    store: MemoryWifiStore,
    prober: ScriptedProber,
    clock: FakeClock,
    *,
    interval_s: int = MINUTE,
    exclude: frozenset[str] = frozenset(),
    max_parallel: int = 8,
    tz: tzinfo | None = UTC,
) -> Sampler:
    config = SamplerConfig(
        interval_s=interval_s, exclude=exclude, max_parallel=max_parallel, retention_s=RETENTION_S, tz=tz
    )
    return Sampler(config, SamplerPorts(sink=store, speakers=store, prober=prober, clock=clock))


def _round_times(store: MemoryWifiStore) -> list[int]:
    return [samples[0].ts for samples in store.rounds]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == SAMPLER_LOGGER]


def _ran(sampler: Sampler, stop: StopSignal) -> BaseException | None:
    """Run the sampler to its stop; what ended it early, if anything did."""
    try:
        sampler.run(stop)
    except RuntimeError as raised:
        # Caught to be asserted on: a round's exception must never end the thread.
        return raised
    return None


@pytest.mark.parametrize(
    ("interval_s", "waits", "rounds"),
    [
        (MINUTE, [40.0, 60.0, 60.0], [NOON + MINUTE, NOON + 2 * MINUTE]),
        (300, [280.0, 300.0, 300.0], [NOON + 300, NOON + 600]),
    ],
)
def test_rounds_run_on_the_grid_strictly_after_the_wall_clock(
    interval_s: int, waits: list[float], rounds: list[int]
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2])
    stop = ClockedStop(clock, waits=2)
    _sampler(store, ScriptedProber(), clock, interval_s=interval_s).run(stop)
    assert stop.waited == waits
    assert _round_times(store) == rounds
    # Every sample of a round carries the round's grid minute, not the moment it was probed.
    assert [[sample.ts for sample in samples] for samples in store.rounds] == [[ts, ts] for ts in rounds]


@pytest.mark.parametrize(
    ("step_s", "rounds"),
    [
        # Back to 12:00:30: the sampler waits again for 12:01:00, the minute it was waiting for.
        (-30, [NOON + MINUTE, NOON + 2 * MINUTE]),
        # Back to 11:59:30: it waits for the grid minute that clock reads next, 12:00:00, not for
        # the old one; a step back of an hour would otherwise blind it for that hour.
        (-90, [NOON, NOON + MINUTE]),
    ],
)
def test_a_clock_stepped_back_during_the_wait_runs_no_round_before_the_grid_minute(
    step_s: int, rounds: list[int]
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The first wait reaches 12:01:00, then the clock steps back: the sampler waits again.
    stop = JumpingStop(clock, waits=3, jumps={0: step_s})
    _sampler(store, ScriptedProber(), clock).run(stop)
    # Both times 30 s to the next grid minute; the last wait is the one the stop ends.
    assert stop.waited == [40.0, 30.0, 60.0, 60.0]
    assert _round_times(store) == rounds


def test_a_forward_jump_runs_the_minute_now_current_and_no_catch_up_rounds() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # The first wait reaches 12:01:00, then the clock jumps five minutes ahead to 12:06:00.
    stop = JumpingStop(clock, waits=2, jumps={0: 5 * MINUTE})
    _sampler(store, ScriptedProber(), clock).run(stop)
    assert _round_times(store) == [NOON + 6 * MINUTE, NOON + 7 * MINUTE]


def test_excluded_speakers_by_name_or_device_id_are_not_probed() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2, S3])
    prober = ScriptedProber()
    sampler = _sampler(store, prober, clock, exclude=frozenset({S2.name, S3.device_id}))
    sampler.run(ClockedStop(clock, waits=1))
    assert prober.started == [S1.device_id]
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id]]


def test_a_refused_set_read_skips_its_round_with_one_warning(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    store.fail("wifi_speakers", StoreFault.BUSY, times=3)
    prober = ScriptedProber()
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock).run(ClockedStop(clock, waits=4))
    assert _round_times(store) == [NOON + 4 * MINUTE]
    assert prober.started == [S1.device_id]
    busy = [message for message in _warnings(caplog) if "busy" in message]
    assert len(busy) == 1
    assert "reading the Wi-Fi set" in busy[0]


def test_rows_of_the_set_that_do_not_parse_are_warned_about_once(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1], skipped=2)
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=3))
    assert len(store.rounds) == 3
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "2 rows" in warnings[0]


def test_an_overrun_episode_warns_once_at_its_start_and_once_naming_the_minutes_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    # Five rounds take 70 s each, so each runs into the next minute; the sixth fits.
    prober = ScriptedProber(clock, durations_s=[70.0] * 5 + [0.0])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock, max_parallel=1).run(ClockedStop(clock, waits=6))
    # Each overrun skips the minute it ran into: a gap, never a catch-up row.
    assert _round_times(store) == [NOON + minute * MINUTE for minute in (1, 3, 5, 7, 9, 11)]
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert "ran past its minute" in warnings[0]
    assert "5 sampling times were skipped" in warnings[1]


def test_a_run_of_colliding_rounds_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    # 12:01 to 12:03 and 12:05 are stored already (a clock stepped back): those rounds collide.
    stored = [(S1.device_id, NOON + minute * MINUTE) for minute in (1, 2, 3, 5)]
    store = MemoryWifiStore([S1], stored=stored)
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=5))
    assert len(store.rounds) == 5
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert all("stored already" in message for message in warnings)


def test_store_faults_warn_at_most_once_an_hour_each_fault_counted_apart(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON - 10 * MINUTE + 20)
    store = MemoryWifiStore([S1])
    for fault in [StoreFault.FULL, StoreFault.DAMAGED] * 3:
        store.fail("write_round", fault)
    prober = ScriptedProber()
    # Every 15 minutes from 12:00 to 13:15: the faults alternate across two wall-clock hours.
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        _sampler(store, prober, clock, interval_s=15 * MINUTE).run(ClockedStop(clock, waits=6))
    # Every round was dropped, and sampling went on: six rounds probed.
    assert (store.rounds, len(prober.started)) == ([], 6)
    warnings = _warnings(caplog)
    full = [message for message in warnings if "the disk is full" in message]
    damaged = [message for message in warnings if "the database is damaged" in message]
    assert (len(full), len(damaged), len(warnings)) == (2, 2, 4)
    assert "until serve restarts" in damaged[0]


def test_a_changed_host_key_warns_once_per_speaker_and_local_day_naming_the_fix(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fixes = {
        speaker.device_id: (
            "the speaker's ssh host key changed; if it was reset, run: "
            f"ssh-keygen -R {speaker.address.text} -f /var/lib/soundtouch-watchdog/known_hosts"
        )
        for speaker in (S1, S2)
    }
    scripts = {device_id: ProbeScript(outcome=SshOutcome.HOSTKEY, error=fix) for device_id, fix in fixes.items()}
    # UTC+5, no daylight saving: rounds at 17:00 to 20:00 UTC are 22:00 and 23:00 on one local day
    # and 00:00 and 01:00 on the next, all on one UTC day.
    zone = timezone(timedelta(hours=5))
    clock = FakeClock(NOON + 4 * HOUR + 30 * MINUTE + 20)
    store = MemoryWifiStore([S1, S2])
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        sampler = _sampler(store, ScriptedProber(scripts=scripts), clock, interval_s=HOUR, tz=zone)
        sampler.run(ClockedStop(clock, waits=4))
    assert _round_times(store) == [NOON + hours * HOUR for hours in (5, 6, 7, 8)]
    warnings = _warnings(caplog)
    assert len(warnings) == 4
    for speaker in (S1, S2):
        named = [message for message in warnings if fixes[speaker.device_id] in message]
        assert len(named) == 2
        assert all(speaker.name in message and speaker.address.text in message for message in named)


def test_a_round_that_raises_is_logged_and_the_next_round_runs(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1])
    prober = ScriptedProber(raise_on={0: RuntimeError("the probe broke")})
    with caplog.at_level(logging.WARNING, logger=SAMPLER_LOGGER):
        ended_by = _ran(_sampler(store, prober, clock), ClockedStop(clock, waits=2))
    assert ended_by is None
    assert _round_times(store) == [NOON + 2 * MINUTE]
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0]
    assert "the probe broke" in warnings[0]


@pytest.mark.os_linux
def test_a_stop_during_a_wave_lets_that_wave_finish_and_starts_no_later_wave() -> None:
    clock = FakeClock(NOON + 20)
    store = MemoryWifiStore([S1, S2, S3])
    gate = threading.Event()
    prober = ScriptedProber(gate=gate)
    stop = ClockedStop(clock, waits=5)
    sampler = _sampler(store, prober, clock, max_parallel=1)
    sampler.start(stop)
    try:
        assert prober.entered.wait(5.0)
        assert "wifi-sampler" in {thread.name for thread in threading.enumerate()}
        with pytest.raises(RuntimeError, match="already runs"):
            sampler.start(stop)
        stop.set()
        released = time.monotonic()
        gate.set()
        sampler.join(5.0)
        elapsed = time.monotonic() - released
    finally:
        gate.set()
        stop.set()
        sampler.join(5.0)
    assert not sampler.alive
    # The running probe ended, no second or third wave started, and the one sample was written.
    assert (prober.started, prober.ended) == ([S1.device_id], [S1.device_id])
    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id]]
    assert elapsed < 1.0


def test_retention_prunes_every_stored_speaker_once_an_hour_then_vacuums() -> None:
    clock = FakeClock(NOON + HOUR - 2 * MINUTE + 20)
    # Another speaker with a recent minute: retention prunes every stored id, not only the set's.
    other = "F0F000000009"
    store = MemoryWifiStore([S1], stored=[(other, NOON)])
    _sampler(store, ScriptedProber(), clock).run(ClockedStop(clock, waits=3))
    first, second = NOON + HOUR - MINUTE, NOON + HOUR
    assert _round_times(store) == [first, second, NOON + HOUR + MINUTE]
    assert store.prunes == [
        (S1.device_id, first - RETENTION_S),
        (other, first - RETENTION_S),
        (S1.device_id, second - RETENTION_S),
        (other, second - RETENTION_S),
    ]
    assert store.vacuums == 2
```

Patch `tests/test_wifi_probe.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_wifi_probe.py b/tests/test_wifi_probe.py
index b8ce8d0..434485d 100644
--- a/tests/test_wifi_probe.py
+++ b/tests/test_wifi_probe.py
@@ -180,7 +180,9 @@ def test_a_changed_host_key_is_hostkey_and_the_port_is_still_measured(
     ssh = _prints(tmp_path, "", code=255, stderr=KEY_CHANGED)
     sample = _probe(tmp_path, ssh, port=listening if port_open else closed)
     assert (sample.ssh_outcome, sample.reachable) == (SshOutcome.HOSTKEY, port_open)
-    assert (sample.error or "").endswith("@ Host key verification failed.")
+    # The error is the shell's fix, the pasteable command that forgets the old key, not ssh's banner.
+    forget = shlex.join(["ssh-keygen", "-R", "127.0.0.1", "-f", str(tmp_path / "known_hosts")])
+    assert sample.error == f"the speaker's ssh host key changed; if it was reset, run: {forget}"
 
 
 def test_a_stalled_ssh_is_lost_at_its_bound(tmp_path: Path, listening: int) -> None:
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_sampler.py tests/test_wifi_probe.py -q -p no:cacheprovider`

Expected: `2 errors` during collection, `No module named 'soundtouch_watchdog.adapters.memory.wifi'`; `tests/test_wifi_probe.py` alone: `2 failed, 12 passed` (the host-key fix is not yet the error).

- [ ] **Step 3: Write the implementation**

Create `src/soundtouch_watchdog/adapters/memory/wifi.py`:

```python
"""Test doubles for the Wi-Fi sampler: a store for its rounds and its set, a scripted prober, a jumping stop.

:class:`MemoryWifiStore` is the database the sampler sees, both its ports at once
(:class:`~soundtouch_watchdog.application.ports.SampleSink` and
:class:`~soundtouch_watchdog.application.ports.WifiSetStore`): it keeps each round's samples, keys
them by speaker and minute as the real store does (so a minute stored twice is ignored, not
duplicated), records every prune and vacuum, and raises
:class:`~soundtouch_watchdog.domain.errors.WifiStoreError` for the calls a test queues a fault for.

:class:`ScriptedProber` answers each probe with a sample built by the domain's own
:func:`~soundtouch_watchdog.domain.wifi.build_sample`; a test scripts per speaker how it ends, how much
wall-clock time each probe takes, which calls raise, and whether probes block on an event, and
reads back which probes started and ended, in order.

:class:`JumpingStop` is :class:`~.serve.ClockedStop` with a wall clock that a test also steps after
chosen waits, as an NTP step or an operator's ``date -s`` would move it under a sleeping thread.

Memory: the store keeps every round it is given (a test's few rounds); nothing here is for
production.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundtouch_watchdog.domain.errors import StoreFault, WifiStoreError
from soundtouch_watchdog.domain.wifi import ProbeResult, SshOutcome, build_sample

from ..store.sqlite import RoundWritten, StoredWifiSet
from .serve import ClockedStop

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from soundtouch_watchdog.domain.wifi import Sample, WifiSetEntry, WifiSpeaker

    from .site import FakeClock

__all__ = ["JumpingStop", "MemoryWifiStore", "ProbeScript", "ScriptedProber"]

#: How long a gated probe waits for its release at most, so a test that never releases fails
#: instead of hanging the suite.
_GATE_LIMIT_S = 10.0


class MemoryWifiStore:
    """The sampler's database in memory: its rounds, its prunes and vacuums, and the Wi-Fi set.

    Args:
        speakers: The Wi-Fi set :meth:`wifi_speakers` returns.
        skipped: The set's rows that do not parse, as the real store counts them.
        stored: Speaker and minute pairs stored before the first round (minutes a clock stepped
            back will meet again).
    """

    def __init__(
        self,
        speakers: Sequence[WifiSpeaker],
        *,
        skipped: int = 0,
        stored: Iterable[tuple[str, int]] = (),
    ) -> None:
        """Hold the set; nothing written yet."""
        self._speakers = tuple(speakers)
        self._skipped = skipped
        self._keys: set[tuple[str, int]] = set(stored)
        self._faults: dict[str, deque[StoreFault]] = {}
        self.rounds: list[tuple[Sample, ...]] = []
        self.prunes: list[tuple[str, int]] = []
        self.vacuums = 0
        self.recorded: list[tuple[tuple[WifiSetEntry, ...], int]] = []

    def fail(self, method: str, fault: StoreFault, *, times: int = 1) -> None:
        """Make the next ``times`` calls of ``method`` raise a :class:`WifiStoreError` naming ``fault``.

        Faults queued for one method are raised in the order they were queued.
        """
        self._faults.setdefault(method, deque()).extend([fault] * times)

    def _refuse(self, method: str) -> None:
        queued = self._faults.get(method)
        if queued:
            fault = queued.popleft()
            raise WifiStoreError(f"{method} refused by the test", fault=fault)

    def write_round(self, samples: Sequence[Sample]) -> RoundWritten:
        """Store the round; a speaker and minute already stored is ignored, the first row kept."""
        self._refuse("write_round")
        fresh = [sample for sample in samples if (sample.device_id, sample.ts) not in self._keys]
        self._keys.update((sample.device_id, sample.ts) for sample in fresh)
        self.rounds.append(tuple(samples))
        return RoundWritten(inserted=len(fresh), ignored=len(samples) - len(fresh))

    def prune(self, device_id: str, *, before: int) -> int:
        """Record the prune and forget the speaker's minutes before ``before``; how many went."""
        self._refuse("prune")
        self.prunes.append((device_id, before))
        gone = {key for key in self._keys if key[0] == device_id and key[1] < before}
        self._keys -= gone
        return len(gone)

    def vacuum(self) -> None:
        """Count the vacuum."""
        self._refuse("vacuum")
        self.vacuums += 1

    def device_ids(self) -> tuple[str, ...]:
        """The speakers with a stored minute, sorted."""
        self._refuse("device_ids")
        return tuple(sorted({device_id for device_id, _ in self._keys}))

    def wifi_speakers(self) -> StoredWifiSet:
        """The set given at construction."""
        self._refuse("wifi_speakers")
        return StoredWifiSet(speakers=self._speakers, skipped=self._skipped)

    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
        """Record what a site pass would write; the set the sampler reads stays the one given."""
        self._refuse("record_wifi_set")
        self.recorded.append((tuple(entries), read_at))


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeScript:
    """How one speaker's probes end: the outcome and the error the sample carries.

    Attributes:
        outcome: The ssh outcome every probe of the speaker reports.
        error: The sample's ``error`` for an outcome other than ``ok``.
    """

    outcome: SshOutcome = SshOutcome.OK
    error: str = ""


class ScriptedProber:
    """A :class:`~soundtouch_watchdog.application.ports.WifiProber` whose probes a test scripts.

    Each probe records its speaker in :attr:`started`, sets :attr:`entered`, waits for ``gate``
    when one is given (at most ten seconds), moves ``clock`` by the next of ``durations_s``, then
    raises the exception ``raise_on`` names for its call number (from 0), or returns the sample
    its speaker's :class:`ProbeScript` describes, and records the speaker in :attr:`ended`.

    Args:
        clock: The wall clock each probe's duration moves; ``None`` for probes that take no time.
        scripts: Per device id, how its probes end; a speaker without one is ``ok``.
        durations_s: The wall-clock seconds each probe takes, in call order; 0 once used up.
        raise_on: Per call number, the exception that call raises.
        gate: An event every probe waits for before it ends.
    """

    def __init__(
        self,
        clock: FakeClock | None = None,
        *,
        scripts: Mapping[str, ProbeScript] | None = None,
        durations_s: Sequence[float] = (),
        raise_on: Mapping[int, Exception] | None = None,
        gate: threading.Event | None = None,
    ) -> None:
        """Keep the script; nothing probed yet."""
        self._clock = clock
        self._scripts = dict(scripts or {})
        self._durations = deque(durations_s)
        self._raise_on = dict(raise_on or {})
        self._gate = gate
        self._calls = 0
        self._lock = threading.Lock()
        self.entered = threading.Event()
        self.started: list[str] = []
        self.ended: list[str] = []

    def probe(self, speaker: WifiSpeaker, *, ts: int) -> Sample:
        """Run the scripted probe of ``speaker`` for the grid minute ``ts``."""
        with self._lock:
            call = self._calls
            self._calls += 1
            self.started.append(speaker.device_id)
        self.entered.set()
        if self._gate is not None:
            self._gate.wait(_GATE_LIMIT_S)
        self._take_time()
        if call in self._raise_on:
            raise self._raise_on[call]
        script = self._scripts.get(speaker.device_id, ProbeScript())
        found = ProbeResult(reachable=True, outcome=script.outcome, stdout="", stderr_tail=script.error, took_ms=0)
        with self._lock:
            self.ended.append(speaker.device_id)
        return build_sample(speaker, ts=ts, probe=found)

    def _take_time(self) -> None:
        with self._lock:
            seconds = self._durations.popleft() if self._durations else 0.0
        if self._clock is not None:
            self._clock.advance(seconds)


class JumpingStop:
    """:class:`~.serve.ClockedStop` whose wall clock a test also steps after chosen waits.

    Every wait first behaves as :class:`~.serve.ClockedStop`'s (the clock moves by the whole
    timeout, or the signal stops); a wait that resumes then steps the clock by ``jumps`` for its
    number (from 0), back for a negative value.

    Args:
        clock: The wall clock the waits and the steps move.
        waits: How many waits resume before one stops.
        jumps: Per wait number, the seconds the clock steps after that wait.
    """

    def __init__(self, clock: FakeClock, *, waits: int, jumps: Mapping[int, int]) -> None:
        """Start unset, no wait yet."""
        self._clock = clock
        self._stop = ClockedStop(clock, waits=waits)
        self._jumps = dict(jumps)
        self._count = 0

    @property
    def waited(self) -> list[float]:
        """The timeouts of the waits so far."""
        return self._stop.waited

    def is_set(self) -> bool:
        """The loop was asked to stop."""
        return self._stop.is_set()

    def set(self) -> None:
        """Ask the loop to stop."""
        self._stop.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait as :class:`~.serve.ClockedStop` does, then step the clock if this wait has a jump."""
        stopped = self._stop.wait(timeout)
        if not stopped:
            self._clock.advance(self._jumps.get(self._count, 0))
        self._count += 1
        return stopped
```

Create `src/soundtouch_watchdog/application/sampler.py`:

```python
"""The Wi-Fi sampler: one round per wall-clock grid minute, probed in waves, written as one transaction.

A round runs at each multiple of ``interval_s`` of the wall clock (design 4.1): it reads the Wi-Fi
set, leaves out the excluded speakers, probes the rest on a pool of at most ``max_parallel``
workers and writes what it gathered with one :meth:`~.ports.SampleSink.write_round`, every sample
stamped with the round's grid minute. On the grid a minute without a row is a gap, unambiguously:

* The wait for the next grid minute is ``stop.wait(seconds)``, which runs on the monotonic clock,
  so a wall clock stepped under the wait never makes it sleep an hour. After it the wall clock is
  read again: still before the minute (it stepped back), the sampler waits for the grid minute
  that clock now reads next; at or past it (it stepped forward), the round runs for the grid
  minute now current, and the minutes jumped over stay gaps, never catch-up rows.
* A round that ends at or after the next grid minute skips the minutes it ran into. An overrun
  episode logs one warning when it starts and one, naming the minutes skipped, when a round fits
  again (not one per minute: a site always over its minute would log 1440 a day).
* Speakers are probed in waves of ``max_parallel``; the stop signal is checked before each wave,
  so a stop waits for the running wave only (one speaker's worst case, ``tcp_timeout_s +
  ssh_timeout_s``, which the settings keep below the interval) and starts no later one. The
  samples gathered before a stop are real measurements and are written. Waves rather than one
  queue of futures: the stop's wait is one wave by construction, with no queued probe left to
  cancel. The pool lives for one round, so no worker outlives it.
* Every warning is capped. A store fault (busy, full, damaged, other) on reading the set, writing
  the round or pruning: at most once per wall-clock hour per fault, the round dropped (or
  skipped) and sampling going on every minute. Any other exception in a round: logged with its
  type and message at most once per hour per exception type (a defect that fails every round
  would otherwise log 1440 lines a day; one an hour still shows it persists), and the next round
  runs. Minutes stored already (a clock stepped back): one warning per run of such rounds, the
  rows measured first kept. Rows of the set that do not parse: one warning per process. A changed
  host key: one warning per speaker and local day (``tz``), naming the speaker, its address and
  the sample's error, which is the shell's fix with the pasteable ``ssh-keygen -R``.
* Retention runs in the first round of each wall-clock hour (the hour of the round's grid minute,
  not a monotonic hour): every stored device id is pruned of the rows older than
  ``retention_s`` before the round's minute, then the file is vacuumed once. A refused retention
  is warned about as any store fault and tried again in the next round.

Only a stop ends :meth:`Sampler.run`; a ``BaseException`` that is not an ``Exception`` ends the
thread too, and the serve loop's restart covers it.

Memory: a round holds the set it read (one :class:`~..domain.wifi.WifiSpeaker` per Wi-Fi speaker),
one :class:`~..domain.wifi.Sample` per speaker probed, and at most ``max_parallel`` running
probes, each bounded by the speaker shell's output caps (64 KiB of stdout, 16 KiB of stderr); the
write holds that one round. Between rounds the sampler keeps its warning memory only: the hour each
store fault and each exception type was last warned in (one entry per fault and type seen), the
speakers warned about a changed host key on the current local day (cleared when the day changes),
and three flags and counters. Nothing grows with the rounds run or with time.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from ..domain.errors import StoreFault, WifiStoreError
from ..domain.wifi import SshOutcome

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date, tzinfo

    from ..domain.wifi import Sample, WifiSpeaker
    from .ports import Clock, SampleSink, WifiProber, WifiSetStore
    from .serve import StopSignal

__all__ = ["Sampler", "SamplerConfig", "SamplerPorts"]

logger = logging.getLogger(__name__)

_HOUR_S = 3600

#: What each store fault means for the sampling, as its warning says it.
_FAULT_TEXT: dict[StoreFault, str] = {
    StoreFault.FULL: "the disk is full; rounds are dropped until there is space again",
    StoreFault.DAMAGED: (
        "the database is damaged; rounds are dropped until serve restarts, when it is checked and moved aside"
    ),
    StoreFault.BUSY: "the database stayed locked past its busy timeout; the next round tries again",
    StoreFault.OTHER: "the database refused; the next round tries again",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class SamplerConfig:
    """What the sampler runs on, taken from ``[watchdog.wifi]`` (and ``alerts.timezone``) once.

    Attributes:
        interval_s: Seconds between rounds, a divisor of 3600 (the settings refuse any other).
        exclude: Speakers never probed, by name or device id.
        max_parallel: The most probes running at once, the size of a wave.
        retention_s: How long a sample is kept, seconds.
        tz: The zone whose local day a changed host key is warned about once in; ``None`` for the
            host's own.
    """

    interval_s: int
    exclude: frozenset[str]
    max_parallel: int
    retention_s: int
    tz: tzinfo | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SamplerPorts:
    """What the sampler talks to.

    Attributes:
        sink: Where rounds are written and pruned.
        speakers: The Wi-Fi set, read every round.
        prober: Probes one speaker.
        clock: The wall clock the grid is read on.
    """

    sink: SampleSink
    speakers: WifiSetStore
    prober: WifiProber
    clock: Clock


@dataclass(slots=True)
class _Memory:
    """What the sampler keeps between rounds, only to cap its warnings and to run retention hourly."""

    hour_warned: dict[str, int] = field(default_factory=dict[str, int])
    skipped_warned: bool = False
    overrun_skipped: int | None = None
    colliding: bool = False
    hostkey_day: date | None = None
    hostkey_warned: set[str] = field(default_factory=set[str])
    retained_hour: int | None = None


class Sampler:
    """Samples the Wi-Fi speakers once per grid minute until stopped.

    Args:
        config: The cadence, the exclusions, the wave size, the retention and the zone.
        ports: The store, the set, the prober and the wall clock.
    """

    def __init__(self, config: SamplerConfig, ports: SamplerPorts) -> None:
        """Keep the configuration and the ports; no thread yet."""
        self._config = config
        self._ports = ports
        self._memory = _Memory()
        self._thread: threading.Thread | None = None

    def start(self, stop: StopSignal) -> None:
        """Run :meth:`run` on a daemon thread named ``wifi-sampler``.

        Args:
            stop: The signal that ends it.

        Raises:
            RuntimeError: The sampler's thread is still alive.
        """
        if self.alive:
            raise RuntimeError("the Wi-Fi sampler already runs")
        thread = threading.Thread(target=self.run, args=(stop,), name="wifi-sampler", daemon=True)
        self._thread = thread
        thread.start()

    @property
    def alive(self) -> bool:
        """The thread :meth:`start` started is running."""
        return self._thread is not None and self._thread.is_alive()

    def join(self, timeout_s: float) -> None:
        """Wait up to ``timeout_s`` seconds for the thread to end (at once when none was started)."""
        if self._thread is not None:
            self._thread.join(timeout_s)

    def run(self, stop: StopSignal) -> None:
        """Run a round at every grid minute until ``stop`` is set: the thread's body.

        Args:
            stop: The signal that ends it, checked before each wait and each wave.
        """
        due = self._next_grid(self._ports.clock.now())
        while (ts := self._await(due, stop)) is not None:
            self._guarded_round(ts, stop)
            due = self._after_round(ts)

    def _next_grid(self, now: int) -> int:
        """The grid minute strictly after ``now``."""
        return now - now % self._config.interval_s + self._config.interval_s

    def _await(self, due: int, stop: StopSignal) -> int | None:
        """Wait for the wall clock to reach ``due``: the grid minute then current, or None on a stop."""
        clock = self._ports.clock
        while not stop.is_set():
            now = clock.now()
            if now >= due:
                # Past ``due`` after a forward jump: this minute, never the ones jumped over.
                return now - now % self._config.interval_s
            # A clock stepped back reads an earlier minute next: wait for that one, not an hour.
            due = self._next_grid(now)
            if stop.wait(due - now):
                return None
        return None

    def _after_round(self, ts: int) -> int:
        """The next round's grid minute: the first after the round ended, skipping what it ran into."""
        due = self._next_grid(self._ports.clock.now())
        self._note_overrun(ts, skipped=max(0, (due - ts) // self._config.interval_s - 1))
        return due

    def _note_overrun(self, ts: int, *, skipped: int) -> None:
        memory = self._memory
        if skipped:
            if memory.overrun_skipped is None:
                logger.warning(
                    "a sampling round ran past its minute: the round of %s ran into the next one; "
                    "rounds skip the minutes they run into (gaps) until one fits again",
                    self._minute(ts),
                )
                memory.overrun_skipped = 0
            memory.overrun_skipped += skipped
            return
        if memory.overrun_skipped is not None:
            logger.warning(
                "sampling rounds fit their minute again; %d sampling times were skipped while they overran",
                memory.overrun_skipped,
            )
            memory.overrun_skipped = None

    def _guarded_round(self, ts: int, stop: StopSignal) -> None:
        try:
            self._round(ts, stop)
        except Exception as error:
            # A round never ends the thread: the next minute is sampled whatever broke this one.
            if self._first_this_hour(f"exception:{type(error).__name__}", ts):
                logger.error(
                    "a Wi-Fi sampling round failed (%s: %s); the next round runs (logged at most once an hour)",
                    type(error).__name__,
                    error,
                )

    def _round(self, ts: int, stop: StopSignal) -> None:
        speakers = self._read_set(ts)
        if speakers is None:
            return
        samples = self._probe(speakers, ts=ts, stop=stop)
        self._write(samples, ts)
        self._warn_host_keys(samples, ts)
        self._retain(ts)

    def _read_set(self, ts: int) -> tuple[WifiSpeaker, ...] | None:
        """The speakers to probe, or None when the set could not be read (the round is skipped)."""
        try:
            stored = self._ports.speakers.wifi_speakers()
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing="reading the Wi-Fi set; the round is skipped")
            return None
        if stored.skipped and not self._memory.skipped_warned:
            self._memory.skipped_warned = True
            logger.warning(
                "the Wi-Fi set holds %d rows the sampler cannot use (an address or interface that does not "
                "parse); they are not sampled",
                stored.skipped,
            )
        exclude = self._config.exclude
        return tuple(
            speaker for speaker in stored.speakers if speaker.device_id not in exclude and speaker.name not in exclude
        )

    def _probe(self, speakers: Sequence[WifiSpeaker], *, ts: int, stop: StopSignal) -> list[Sample]:
        """Probe ``speakers`` in waves of ``max_parallel``; a stop starts no further wave."""
        size = self._config.max_parallel
        probe = partial(self._ports.prober.probe, ts=ts)
        samples: list[Sample] = []
        with ThreadPoolExecutor(max_workers=size, thread_name_prefix="wifi-probe") as pool:
            for first in range(0, len(speakers), size):
                if stop.is_set():
                    break
                samples.extend(pool.map(probe, speakers[first : first + size]))
        return samples

    def _write(self, samples: Sequence[Sample], ts: int) -> None:
        if not samples:
            return
        try:
            written = self._ports.sink.write_round(samples)
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing=f"writing the round of {self._minute(ts)}; the round is dropped")
            return
        if not written.ignored:
            self._memory.colliding = False
            return
        if self._memory.colliding:
            return
        self._memory.colliding = True
        logger.warning(
            "the round of %s met %d samples stored already (the wall clock stepped back); the samples "
            "measured first are kept, and this run of such rounds is not warned about again",
            self._minute(ts),
            written.ignored,
        )

    def _warn_host_keys(self, samples: Sequence[Sample], ts: int) -> None:
        memory = self._memory
        day = datetime.fromtimestamp(ts, self._config.tz).date()
        if memory.hostkey_day != day:
            # Only today's speakers are remembered: a new day warns afresh and frees the old entries.
            memory.hostkey_day = day
            memory.hostkey_warned.clear()
        for sample in samples:
            if sample.ssh_outcome is not SshOutcome.HOSTKEY or sample.device_id in memory.hostkey_warned:
                continue
            memory.hostkey_warned.add(sample.device_id)
            logger.warning(
                "the Wi-Fi probe of %s at %s was refused: %s (warned once a day per speaker)",
                sample.name,
                sample.ip,
                sample.error,
            )

    def _retain(self, ts: int) -> None:
        hour = ts // _HOUR_S
        if self._memory.retained_hour == hour:
            return
        sink = self._ports.sink
        before = ts - self._config.retention_s
        try:
            for device_id in sink.device_ids():
                sink.prune(device_id, before=before)
            sink.vacuum()
        except WifiStoreError as error:
            self._warn_fault(error, ts, doing="pruning the samples past their retention; the next round tries again")
            return
        self._memory.retained_hour = hour

    def _warn_fault(self, error: WifiStoreError, ts: int, *, doing: str) -> None:
        if self._first_this_hour(f"fault:{error.fault}", ts):
            logger.warning(
                "Wi-Fi sampling failed %s: %s (%s); warned at most once an hour",
                doing,
                _FAULT_TEXT[error.fault],
                error.detail,
            )

    def _first_this_hour(self, key: str, ts: int) -> bool:
        """Whether ``key`` was not yet warned about in the wall-clock hour of ``ts``; marks it warned."""
        hour = ts // _HOUR_S
        if self._memory.hour_warned.get(key) == hour:
            return False
        self._memory.hour_warned[key] = hour
        return True

    def _minute(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self._config.tz).isoformat(timespec="minutes")
```

Patch `src/soundtouch_watchdog/adapters/speaker/wifi_probe.py`, `src/soundtouch_watchdog/domain/wifi.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/speaker/wifi_probe.py b/src/soundtouch_watchdog/adapters/speaker/wifi_probe.py
index 009df9f..9920545 100644
--- a/src/soundtouch_watchdog/adapters/speaker/wifi_probe.py
+++ b/src/soundtouch_watchdog/adapters/speaker/wifi_probe.py
@@ -12,8 +12,11 @@ never ``lost``, as nothing reached the speaker. One whose wait left ssh too litt
 in a timeout is ``unusable`` too: this host cut its time short, not the speaker's link.
 
 A sample's ``error`` is taken from ssh's stderr tail only, never from stdout or the shell's
-``detail`` (which falls back to stdout): stdout carries the SSID and the BSSID. When the call
-waited for another speaker's first contact and ssh then ran, the error names that wait first.
+``detail`` (which falls back to stdout): stdout carries the SSID and the BSSID. For a changed host
+key it is the shell's fix instead: the sentence with the pasteable ``ssh-keygen -R`` naming the
+address and the ``known_hosts`` path, kept whole (a cut command would not paste), which the
+sampler's daily warning shows. When the call waited for another speaker's first contact and ssh
+then ran, the error names that wait first.
 
 Memory: one probe holds at most the shell's output caps (64 KiB of stdout, 16 KiB of stderr) and
 the one sample built from them; nothing grows with the number of probes.
@@ -110,6 +113,9 @@ class WifiProbe:
 
 
 def _error_line(result: ShellResult) -> str:
+    # A changed key's stderr is ssh's banner; the owner needs the command that forgets the key.
+    if result.host_key is not None:
+        return result.host_key.fix
     # A NOT_STARTED line already says why ssh never ran; any other end of a call that waited names
     # the wait first, as what follows (a timeout above all) came after this host cut its time short.
     if result.waited_for_first_contact and result.end is not RunEnd.NOT_STARTED:
diff --git a/src/soundtouch_watchdog/domain/wifi.py b/src/soundtouch_watchdog/domain/wifi.py
index a9123e8..39ba549 100644
--- a/src/soundtouch_watchdog/domain/wifi.py
+++ b/src/soundtouch_watchdog/domain/wifi.py
@@ -444,7 +444,8 @@ class ProbeResult:
         reachable: Whether port 8090 took a TCP connect within the bound.
         outcome: How the ssh call ended (:func:`classify`).
         stdout: The ssh call's stdout (holds the SSID and the BSSID).
-        stderr_tail: One line of ssh's stderr, the only text a sample's ``error`` is taken from.
+        stderr_tail: One line of ssh's stderr, or for a changed host key the shell's fix sentence;
+            the only text a sample's ``error`` is taken from.
         took_ms: The probe's wall time.
     """
 
@@ -482,7 +483,8 @@ class Sample:
         tx_packets: Packets sent since association.
         rx_packets: Packets received since association.
         inactive_ms: Milliseconds since the station was last active.
-        error: One line of ssh's stderr when the outcome is not ``ok``.
+        error: One line of ssh's stderr when the outcome is not ``ok``; for ``hostkey`` the fix
+            sentence naming the pasteable ``ssh-keygen -R``.
         took_ms: The probe's wall time.
     """
 
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_sampler.py tests/test_wifi_probe.py -q -p no:cacheprovider`

Expected: `29 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t12.json`:

```json
{
 "tests": [
  "tests/test_sampler.py",
  "tests/test_wifi_probe.py::test_a_changed_host_key_is_hostkey_and_the_port_is_still_measured"
 ],
 "arms": [
  {
   "label": "no-stop-check-between-waves",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "                if stop.is_set():\n                    break\n",
   "new": "                if first < 0:\n                    break\n"
  },
  {
   "label": "overrun-warning-every-round",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "            if memory.overrun_skipped is None:",
   "new": "            if skipped:"
  },
  {
   "label": "retention-every-round",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        if self._memory.retained_hour == hour:\n            return\n",
   "new": "        if hour < 0:\n            return\n"
  },
  {
   "label": "full-warning-uncapped",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        if self._memory.hour_warned.get(key) == hour:\n            return False\n",
   "new": "        if hour < 0:\n            return False\n"
  },
  {
   "label": "hostkey-warning-per-round",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": " or sample.device_id in memory.hostkey_warned:",
   "new": ":"
  },
  {
   "label": "grid-catch-up",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "                return now - now % self._config.interval_s\n",
   "new": "                return due\n"
  },
  {
   "label": "collision-warning-every-round",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        if self._memory.colliding:\n            return\n",
   "new": "        if written.ignored < 0:\n            return\n"
  },
  {
   "label": "exception-ends-thread",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "            # A round never ends the thread: the next minute is sampled whatever broke this one.\n",
   "new": "            raise\n"
  },
  {
   "label": "stepped-back-waits-for-old-minute",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "            due = self._next_grid(now)\n",
   "new": "            due = max(due, self._next_grid(now))\n"
  },
  {
   "label": "hostkey-day-in-utc",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        day = datetime.fromtimestamp(ts, self._config.tz).date()\n",
   "new": "        day = ts // 86400\n"
  },
  {
   "label": "exclude-by-name-ignored",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": " and speaker.name not in exclude",
   "new": ""
  },
  {
   "label": "skipped-warning-every-round",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "if stored.skipped and not self._memory.skipped_warned:",
   "new": "if stored.skipped:"
  },
  {
   "label": "start-twice-allowed",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        if self.alive:\n            raise RuntimeError",
   "new": "        if self.alive and not self.alive:\n            raise RuntimeError"
  },
  {
   "label": "probe-error-is-stderr",
   "file": "src/soundtouch_watchdog/adapters/speaker/wifi_probe.py",
   "old": "        return result.host_key.fix\n",
   "new": "        return result.stderr_tail\n"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t12.json" --timeout 300 --log-dir "$SCR/arms-t12"`

Expected: `baseline: GREEN`, 14 `KILLED` lines (`no-stop-check-between-waves`, `overrun-warning-every-round`, `retention-every-round`, `full-warning-uncapped`, `hostkey-warning-per-round`, `grid-catch-up`, `collision-warning-every-round`, `exception-ends-thread`, `stepped-back-waits-for-old-minute`, `hostkey-day-in-utc`, `exclude-by-name-ignored`, `skipped-warning-every-round`, `start-twice-allowed`, `probe-error-is-stderr`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t12.txt` holding this message:

```text
feat(wifi): the sampler: rounds on the wall-clock grid, probes in waves, warnings capped, retention hourly (31 Task 12)

application/sampler.py: Sampler runs one round per grid minute of interval_s on its own
"wifi-sampler" daemon thread (start, alive, join; run is the thread body). The wait is
stop.wait on the monotonic clock; after it the wall clock is read again: stepped back, the
sampler waits for the grid minute that clock reads next; stepped forward, the round runs for the
minute now current and the minutes jumped over stay gaps. A round reads the Wi-Fi set, leaves out
the excluded names and device ids, probes in waves of max_parallel on one pool per round, checks
the stop before every wave, and writes what it gathered (a partial round on stop too) with one
write_round, every sample stamped with the grid minute.

Warnings are capped: an overrun episode logs at its start and once when a round fits again,
naming the minutes skipped; a run of colliding rounds once; a store fault at most once per
wall-clock hour per fault (reading the set skips the round, writing drops it, retention retries
next round); any other exception at most once per hour per type, and the next round runs; a
changed host key once per speaker and local day, naming the fix. Retention prunes every stored
device id and vacuums once in the first round of each wall-clock hour.

adapters/speaker/wifi_probe.py: a changed host key's sample carries the shell's fix sentence
(the pasteable ssh-keygen -R) as its error instead of ssh's banner.

adapters/memory/wifi.py: MemoryWifiStore (sink and set, faults on demand), ScriptedProber,
JumpingStop.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t12.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 13: M2 serve runs the sampler while [watchdog.wifi] enabled is on, and nothing while it is off

**Files:**
- Modify: `CHANGELOG.md`
- Modify: `CONFIG.md`
- Modify: `src/soundtouch_watchdog/adapters/config/watchdog.py`
- Modify: `src/soundtouch_watchdog/adapters/memory/serve.py`
- Modify: `src/soundtouch_watchdog/adapters/memory/wifi.py`
- Modify: `src/soundtouch_watchdog/adapters/process.py`
- Modify: `src/soundtouch_watchdog/adapters/store/__init__.py`
- Modify: `src/soundtouch_watchdog/adapters/store/sqlite.py`
- Modify: `src/soundtouch_watchdog/application/ports.py`
- Modify: `src/soundtouch_watchdog/application/sampler.py`
- Modify: `src/soundtouch_watchdog/application/serve.py`
- Modify: `src/soundtouch_watchdog/composition/__init__.py`
- Test: `tests/test_process_bounded.py`
- Test: `tests/test_sampler.py`
- Test (new): `tests/test_sampler_live.py`
- Test (new): `tests/test_serve_sampler.py`
- Test: `tests/test_store_sqlite.py`

**Skills:** none

**Interfaces:**
- Consumes: Task 12's `Sampler`; Task 9's `WifiProbe`; Task 8's `WatchdogDb`; Task 10's `set_aside_if_damaged` and `ServePorts.check_wifi_db`; Task 11's `ServePorts.wifi_set`; M1's one `SpeakerShell` per loop.
- Produces (read off the built commit):
  - `adapters/memory/serve.py`: `ServeDoubles(heartbeat: SpyHeartbeat = ..., clock_setter: RecordingClockSetter = ..., sampler_shells: list[SpeakerShell] = ...)`
  - `adapters/memory/wifi.py`: `StoreOpener(store: MemoryWifiStore, *, fails_with: Exception | None=None, close_delay_s: float=0.0, hold_close: threading.Event | None=None)`; `SharedStop(clock: FakeClock, *, waits: int, on_check: Callable[[], None] | None=None) with .waited -> list[float], .is_set() -> bool, .set() -> None, .wait(timeout: float | None=None) -> bool`
  - `adapters/store/sqlite.py`: `PerCallWifiSet(path: Path, *, busy_timeout_ms: int=5000) with .wifi_speakers() -> StoredWifiSet, .record_wifi_set(entries: Sequence[WifiSetEntry], *, read_at: int) -> None`
  - `application/ports.py`: `MakeSampler`; `SamplerStore`
  - `application/sampler.py`: `SamplerPorts(open_store: Callable[[], AbstractContextManager[SamplerStore]], prober: WifiProber, clock: Clock)`; `Sampler(config: SamplerConfig, ports: SamplerPorts) with .start(stop: StopSignal) -> None, .alive -> bool, .refused -> str | None, .ended_by -> str | None, .join(timeout_s: float) -> None, .run(stop: StopSignal) -> None`
  - `application/serve.py`: `SAMPLER_JOIN_MARGIN_S = LOCK_WAITS_AFTER_A_FAILING_PASS * LOCK_WAIT_SLICE_S`; `ServeConfig(passes: PassConfig, site_pass_s: int, station_pass_s: int, budget: DeadlineBudget, lock_wait_s: float, min_interval_s: int, failing_passes_reported_at: int, repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ..., repair_warnings: tuple[str, ...] = ..., wifi_probe_s: float = ...)`; `ServePorts(open_site: Callable[[], AbstractContextManager[SiteAccess]], store: StateStore, notifiers: tuple[Notifier, ...], clock: Clock, heartbeat: Heartbeat | None = ..., instance: Callable[[], AbstractContextManager[None]] | None = ..., instance_check: Callable[[], None] | None = ..., clock_setter: ClockSetter | None = ..., repair_writer: RepairWriter | None = ..., key_presser: KeyPresser | None = ..., preset_storer: PresetStorer | None = ..., check_wifi_db: Callable[[int], Path | None] | None = ..., wifi_set: WifiSetStore | None = ..., sampler: Sampler | None = ...)`; `ServeLoop(ports: ServePorts, config: ServeConfig, *, seams: ServeSeams | None=None) with .ports -> ServePorts, .failing_passes -> FailingPasses, .check_instance() -> None, .run(stop: StopSignal) -> None`
  - `composition/__init__.py`: `sampler_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock) -> Sampler`; `ServeMakers(heartbeat: MakeHeartbeat = ..., clock_setter: MakeClockSetter = ..., repair_writer: MakeRepairWriter = ..., key_presser: MakeKeyPresser = ..., preset_storer: MakePresetStorer = ..., sampler: MakeSampler = ...)`

**Out of scope** - do NOT touch, though they look related:
- The report (M3), `wifi-link` (M4), the import and self-check's sample lines (M5).
- `stop_latency_s`: unchanged; the sampler's last wave runs while the pass finishes.

**STOP conditions** - stop and report rather than improvise, if:
- the code at the paths above does not match what this task describes;
- a step's verification fails twice after one reasonable fix attempt;
- the change turns out to need a file that is not listed in **Files:**;
- a site with sampling off creates or opens `watchdog.sqlite` in any test.

- [ ] **Step 1: Write the failing tests**

Composition through `serve_loop_builder` with a maker seam that shows what was built; the live tests run the real sampler, probe, store and stand-in `ssh` against a real socket; memory by `tracemalloc` over a round of 1 and of 8 flooding speakers (D-19).

Create `tests/test_sampler_live.py`:

```python
"""The Wi-Fi sampler on its real pieces: the probe, the speaker shell, the database, a listening socket.

The sampler, :class:`WifiProbe`, :class:`SpeakerShell` and :class:`WatchdogDb` are the production
classes; the speakers are 127.0.0.1 with a real listening socket as their port, and ``#!/bin/sh``
stand-ins named ``ssh`` and ``ssh-keygen`` in ``tmp_path`` (the keygen exits 0, so every address
reads as known and no first-contact lock is taken). Only the wall clock is a :class:`FakeClock` and
the stop a :class:`ClockedStop`, whose waits move that clock, so rounds come at once on the grid.
"""

from __future__ import annotations

import shlex
import socket
import sqlite3
import time
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from soundtouch_watchdog.adapters.config.watchdog import SshSettings
from soundtouch_watchdog.adapters.memory.serve import ClockedStop
from soundtouch_watchdog.adapters.memory.site import FakeClock
from soundtouch_watchdog.adapters.process import OutputCaps
from soundtouch_watchdog.adapters.speaker.ssh import SpeakerShell
from soundtouch_watchdog.adapters.speaker.wifi_probe import WifiProbe
from soundtouch_watchdog.adapters.store.sqlite import DB_FILE_NAME, WatchdogDb
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.domain.wifi import STATION_MARKER, Interface, NetworkState, WifiSetEntry

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.os_linux

FIXTURES = Path(__file__).parent / "fixtures" / "wifi"
LINK = (FIXTURES / "iw_link_connected.txt").read_text(encoding="utf-8").rstrip("\n") + "\n"
STATION = (FIXTURES / "iw_station_dump.txt").read_text(encoding="utf-8")
#: 12:00:00 UTC, a whole hour.
NOON = 1_765_022_400
MINUTE = 60
TCP_TIMEOUT_S = 3.0
SSH_TIMEOUT_S = 5
#: 16 MiB, far past the shell's stdout cap: a finite flood, never an endless stream.
FLOOD = "head -c 16777216 /dev/zero"


@pytest.fixture
def listening() -> Iterator[int]:
    """A port on 127.0.0.1 that takes a TCP connect (never accepted: the probe closes at once)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(64)
        yield int(server.getsockname()[1])


def _program(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _shell(tmp_path: Path, body: str) -> SpeakerShell:
    _program(tmp_path / "ssh", body)
    _program(tmp_path / "ssh-keygen", "exit 0")
    return SpeakerShell(SshSettings(binary=str(tmp_path / "ssh")), state_dir=tmp_path)


def _printing_iw(tmp_path: Path, *, log: Path | None = None, sleep_s: int = 0) -> SpeakerShell:
    # The output is cat from a file: the stand-in prints the fixtures byte for byte.
    out = tmp_path / "stdout.txt"
    out.write_text(f"{LINK}{STATION_MARKER}\n{STATION}", encoding="utf-8")
    logged = "" if log is None else f"echo started >> {shlex.quote(str(log))}\n"
    slept = f"sleep {sleep_s}\n" if sleep_s else ""
    return _shell(tmp_path, f"{logged}{slept}cat {shlex.quote(str(out))}")


def _speakers(count: int) -> list[WifiSetEntry]:
    return [
        WifiSetEntry(
            device_id=f"F0F00000000{number}",
            name=f"Speaker {number}",
            ip="127.0.0.1",
            state=NetworkState.WIFI,
            interface=Interface("wlan0"),
        )
        for number in range(1, count + 1)
    ]


def _database(tmp_path: Path, speakers: int) -> Path:
    path = tmp_path / DB_FILE_NAME
    with WatchdogDb.open(path) as db:
        db.record_wifi_set(_speakers(speakers), read_at=NOON)
    return path


def _sampler(path: Path, shell: SpeakerShell, clock: FakeClock, *, port: int, max_parallel: int = 8) -> Sampler:
    config = SamplerConfig(
        interval_s=MINUTE, exclude=frozenset(), max_parallel=max_parallel, retention_s=14 * 86_400, tz=None
    )
    probe = WifiProbe(shell, tcp_timeout_s=TCP_TIMEOUT_S, ssh_timeout_s=SSH_TIMEOUT_S, port=port)
    return Sampler(config, SamplerPorts(open_store=lambda: WatchdogDb.open(path), prober=probe, clock=clock))


def _rows(path: Path) -> list[tuple[str, int, str, int, str | None]]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT device_id, ts, ssh_outcome, reachable, ssid FROM sample ORDER BY ts, device_id"
        ).fetchall()
    connection.close()
    return [(str(r[0]), int(r[1]), str(r[2]), int(r[3]), r[4]) for r in rows]


def test_two_rounds_write_two_rows_per_speaker_on_the_grid_into_the_real_file(tmp_path: Path, listening: int) -> None:
    path = _database(tmp_path, speakers=2)
    clock = FakeClock(NOON + 50)
    _sampler(path, _printing_iw(tmp_path), clock, port=listening).run(ClockedStop(clock, waits=2))
    first, second = NOON + MINUTE, NOON + 2 * MINUTE
    assert _rows(path) == [
        ("F0F000000001", first, "ok", 1, "Example-SSID"),
        ("F0F000000002", first, "ok", 1, "Example-SSID"),
        ("F0F000000001", second, "ok", 1, "Example-SSID"),
        ("F0F000000002", second, "ok", 1, "Example-SSID"),
    ]


def test_a_stop_during_the_first_probe_returns_within_that_probe_and_starts_no_later_one(
    tmp_path: Path, listening: int
) -> None:
    # Three speakers in waves of one, each ssh taking 2 s: a sampler that ignored the stop between
    # waves would start two more and take 6 s.
    path = _database(tmp_path, speakers=3)
    log = tmp_path / "ssh.log"
    clock = FakeClock(NOON + 50)
    stop = ClockedStop(clock, waits=5)
    sampler = _sampler(path, _printing_iw(tmp_path, log=log, sleep_s=2), clock, port=listening, max_parallel=1)
    sampler.start(stop)
    try:
        deadline = time.monotonic() + 5.0
        while not log.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert log.exists()
        stop.set()
        stopped = time.monotonic()
        sampler.join(TCP_TIMEOUT_S + SSH_TIMEOUT_S + 5.0)
        elapsed = time.monotonic() - stopped
    finally:
        stop.set()
        sampler.join(15.0)
    assert not sampler.alive
    assert elapsed < TCP_TIMEOUT_S + SSH_TIMEOUT_S
    assert log.read_text(encoding="utf-8").splitlines() == ["started"]
    # The probe that ran is a real measurement: it is written.
    assert [row[0] for row in _rows(path)] == ["F0F000000001"]


def _round_peak(directory: Path, *, speakers: int, port: int) -> int:
    """The traced peak of one round of ``speakers`` flooding speakers, every thread's allocations counted."""
    directory.mkdir()
    path = _database(directory, speakers=speakers)
    clock = FakeClock(NOON + 50)
    sampler = _sampler(path, _shell(directory, FLOOD), clock, port=port)
    tracemalloc.start()
    try:
        sampler.run(ClockedStop(clock, waits=1))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(_rows(path)) == speakers
    return peak


def test_a_round_of_eight_flooding_speakers_holds_no_more_than_their_capped_output_over_a_round_of_one(
    tmp_path: Path, listening: int
) -> None:
    # A first round warms what any round imports or caches once, so neither measured round pays it.
    _round_peak(tmp_path / "warm", speakers=1, port=listening)
    one = _round_peak(tmp_path / "one", speakers=1, port=listening)
    eight = _round_peak(tmp_path / "eight", speakers=8, port=listening)
    caps = OutputCaps()
    # Seven more probes run at once. Each holds at most its capped stdout and stderr (80 KiB) and,
    # for the moment the output is cut, one copy of them: 2 x 80 KiB, which also covers its worker
    # thread, its child's bookkeeping and its sample (measured: about 25 KiB a probe). 16 MiB each
    # read whole would be 112 MiB more; a buffered reader per pipe, 256 KiB a probe, 1.75 MiB.
    assert eight - one < 7 * 2 * (caps.stdout + caps.stderr)
```

Create `tests/test_serve_sampler.py`:

```python
"""``serve`` runs the Wi-Fi sampler while ``[watchdog.wifi] enabled`` is on, and nothing at all while it is off.

The loop runs on the real state store in ``tmp_path`` and the serve doubles; the sampler is the real
:class:`~soundtouch_watchdog.application.sampler.Sampler` on its own thread, its store opened through a
:class:`StoreOpener` (or the real :class:`WatchdogDb` where the file itself is the point). The loop and
the sampler share one :class:`SharedStop`: the loop's waits move the fake clock, the sampler's wait on
a real event that the loop's stop sets. Where a test counts restarts, the stop's ``on_check`` waits
for the sampler's thread to end before every pass, so a check never races the thread.
"""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.config.watchdog import (
    AlertSettings,
    Intervals,
    StateSettings,
    WatchdogSettings,
    WifiSettings,
    serve_config,
    state_file,
)
from soundtouch_watchdog.adapters.memory.serve import ClockedStop, RecordingTimers, ServeDoubles, SpyNotifier
from soundtouch_watchdog.adapters.memory.site import FakeClock, FakeSite, ManualMonotonic
from soundtouch_watchdog.adapters.memory.wifi import MemoryWifiStore, ScriptedProber, SharedStop, StoreOpener
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.state.store import FileStateStore
from soundtouch_watchdog.adapters.store.sqlite import (
    DB_FILE_NAME,
    PerCallWifiSet,
    WatchdogDb,
    set_aside_if_damaged,
)
from soundtouch_watchdog.application.pass_guard import ProcessDeadline
from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
from soundtouch_watchdog.application.serve import SAMPLER_JOIN_MARGIN_S, ServeLoop, ServePorts, ServeSeams
from soundtouch_watchdog.composition import build_testing

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    import pytest

    from soundtouch_watchdog.application.ports import SamplerStore, WifiSetStore

NOW = 1_790_519_120
LOOP_LOGGER = "soundtouch_watchdog.application.serve"
RESTARTED = "the Wi-Fi sampler's thread ended"


@dataclass
class Rig:
    """One serve loop's world on the real state store."""

    site: FakeSite
    settings: WatchdogSettings
    clock: FakeClock
    store: FileStateStore

    @property
    def db_path(self) -> Path:
        return self.store.path.with_name(DB_FILE_NAME)

    def loop(
        self,
        notifier: SpyNotifier,
        *,
        sampler: Sampler,
        wifi_set: WifiSetStore | None = None,
        check: Callable[[int], Path | None] | None = None,
        probe_s: float | None = None,
    ) -> ServeLoop:
        config = serve_config(self.settings, notifiers=[notifier.name])
        if probe_s is not None:
            config = dataclasses.replace(config, wifi_probe_s=probe_s)
        opener = site_opener(transport=self.site.transport(), clock=self.clock)
        ports = ServePorts(
            open_site=lambda: opener(self.settings),
            store=self.store,
            notifiers=(notifier,),
            clock=self.clock,
            check_wifi_db=check,
            wifi_set=wifi_set,
            sampler=sampler,
        )
        deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=_no_exit, monotonic=ManualMonotonic())
        return ServeLoop(ports, config, seams=ServeSeams(deadline=deadline))


def _no_exit(code: int) -> None:
    raise AssertionError(f"the deadline ended the process with {code}")


def _settings(tmp_path: Path, *, wifi: bool = False) -> WatchdogSettings:
    return WatchdogSettings(
        service_url="http://192.0.2.10:8000",
        clock_tolerance_s=30 * 86_400,
        intervals=Intervals(site_pass_s=600, station_pass_s=86_400, pass_deadline_s=300),
        alerts=AlertSettings(site="home", timezone="UTC", min_interval_s=0),
        state=StateSettings(directory=str(tmp_path / "state")),
        wifi=WifiSettings(enabled=wifi),
    )


def _rig(site: FakeSite, tmp_path: Path) -> Rig:
    settings = _settings(tmp_path)
    clock = FakeClock(NOW)
    store = FileStateStore(state_file(settings.state), clock=clock, create=True)
    return Rig(site=site, settings=settings, clock=clock, store=store)


def _sampler(open_store: Callable[[], AbstractContextManager[SamplerStore]]) -> Sampler:
    # Its own clock, 40 s before a grid minute: its thread waits on the real event until serve stops.
    config = SamplerConfig(interval_s=60, exclude=frozenset(), max_parallel=8, retention_s=14 * 86_400, tz=None)
    return Sampler(config, SamplerPorts(open_store=open_store, prober=ScriptedProber(), clock=FakeClock(NOW + 20)))


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]


def _restarts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOOP_LOGGER and record.getMessage().startswith(RESTARTED)
    ]


def _newer_database(path: Path) -> None:
    # A file a newer release wrote: schema version 2, which this release does not know.
    path.parent.mkdir(parents=True, exist_ok=True)
    WatchdogDb.open(path, now=lambda: NOW).close()
    with sqlite3.connect(path, autocommit=True) as connection:
        connection.execute("INSERT INTO schema_version (version, applied_at) VALUES (2, ?)", (NOW,))
    connection.close()


def _schema_version(path: Path) -> int:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        return int(connection.execute("SELECT max(version) FROM schema_version").fetchone()[0])
    finally:
        connection.close()


def test_the_sampler_starts_after_the_start_message_and_serve_returns_once_it_ended(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    # Closing takes a moment: a loop that did not wait for the sampler would return before it closed.
    opener = StoreOpener(MemoryWifiStore([]), close_delay_s=0.3)
    sampler = _sampler(opener)
    alive_at_send: list[bool] = []
    ntfy = SpyNotifier("ntfy", on_send=lambda _message: alive_at_send.append(sampler.alive))
    rig.loop(ntfy, sampler=sampler).run(SharedStop(rig.clock, waits=1))
    assert "started" in ntfy.sent[0].subject
    # The start message went out before the sampler's thread existed.
    assert alive_at_send[0] is False
    assert opener.opened == ["wifi-sampler"]
    assert opener.closed == ["wifi-sampler"]
    assert not sampler.alive


def test_the_join_after_the_stop_gives_up_after_one_speakers_worst_case_and_the_margin(
    home_site: FakeSite, tmp_path: Path
) -> None:
    rig = _rig(home_site, tmp_path)
    held = threading.Event()
    sampler = _sampler(StoreOpener(MemoryWifiStore([]), hold_close=held))
    loop = rig.loop(SpyNotifier("ntfy"), sampler=sampler, probe_s=0.5)
    started = time.monotonic()
    try:
        loop.run(SharedStop(rig.clock, waits=0))
        elapsed = time.monotonic() - started
        still_closing = sampler.alive
    finally:
        held.set()
        sampler.join(5.0)
    bound = 0.5 + SAMPLER_JOIN_MARGIN_S
    assert still_closing
    assert bound <= elapsed < bound + 2.0


def test_the_join_waits_one_speakers_worst_case_from_the_settings(tmp_path: Path) -> None:
    settings = _settings(tmp_path).model_copy(update={"wifi": WifiSettings(tcp_timeout_s=2.5, ssh_timeout_s=20)})
    assert serve_config(settings, notifiers=["ntfy"]).wifi_probe_s == 22.5


def test_a_dead_sampler_thread_is_logged_and_started_again_once_per_site_pass(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    opener = StoreOpener(MemoryWifiStore([]), fails_with=RuntimeError("the open broke"))
    sampler = _sampler(opener)
    # A station pass first (every start's), then two site passes.
    stop = SharedStop(rig.clock, waits=2, on_check=lambda: sampler.join(5.0))
    with caplog.at_level(logging.INFO):
        rig.loop(SpyNotifier("ntfy"), sampler=sampler).run(stop)
    restarts = _restarts(caplog)
    assert len(restarts) == 2
    assert all("RuntimeError: the open broke" in line for line in restarts)
    # The first start, then one per site pass: never at the station pass, never twice in one pass.
    assert opener.opened == ["wifi-sampler"] * 3
    assert all(r.levelno == logging.ERROR for r in caplog.records if r.getMessage().startswith(RESTARTED))


def test_a_database_a_newer_release_wrote_turns_sampling_off_for_the_run_and_the_passes_run_on(
    home_site: FakeSite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = _rig(home_site, tmp_path)
    path = rig.db_path
    _newer_database(path)
    opens: list[str] = []

    def open_store() -> WatchdogDb:
        opens.append(threading.current_thread().name)
        return WatchdogDb.open(path)

    sampler = _sampler(open_store)
    stop = SharedStop(rig.clock, waits=2, on_check=lambda: sampler.join(5.0))
    loop = rig.loop(
        SpyNotifier("ntfy"),
        sampler=sampler,
        wifi_set=PerCallWifiSet(path),
        check=lambda now: set_aside_if_damaged(path, now=now),
    )
    with caplog.at_level(logging.INFO):
        loop.run(stop)
    errors = _errors(caplog)
    assert len(errors) == 1
    error = errors[0]
    assert str(path) in error
    assert "schema version 2, newer than 1" in error
    assert "Wi-Fi sampling is off until serve restarts" in error
    assert sampler.refused is not None
    # Ended on purpose: no site pass starts it again.
    assert opens == ["wifi-sampler"]
    assert _restarts(caplog) == []
    # The passes ran on, and the file is left as the newer release wrote it.
    assert loop.failing_passes.consecutive == 0
    with rig.store.lock():
        assert rig.store.load().watch.last_pass_at == NOW + 1200
    assert _schema_version(path) == 2


def test_with_sampling_off_serve_gets_no_wifi_port_and_creates_no_database(home_site: FakeSite, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    doubles = ServeDoubles()
    loop = build_testing(site=home_site, now=NOW, doubles=doubles).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    ports = loop.ports
    assert (ports.sampler, ports.check_wifi_db, ports.wifi_set) == (None, None, None)
    assert doubles.sampler_shells == []
    loop.run(ClockedStop(FakeClock(NOW), waits=1))
    state_dir = state_file(settings.state).parent
    assert (state_dir / "state.json").exists()
    assert not any(path.name.startswith(DB_FILE_NAME) for path in state_dir.iterdir())


def test_with_sampling_on_serve_gets_the_three_and_the_probes_share_the_clock_setters_shell(
    home_site: FakeSite, tmp_path: Path
) -> None:
    settings = _settings(tmp_path, wifi=True)
    doubles = ServeDoubles()
    loop = build_testing(site=home_site, now=NOW, doubles=doubles).serve_loop(
        settings, notifiers=(SpyNotifier("ntfy"),)
    )
    ports = loop.ports
    assert isinstance(ports.sampler, Sampler)
    assert isinstance(ports.wifi_set, PerCallWifiSet)
    assert ports.check_wifi_db is not None
    [setter_shell] = doubles.clock_setter.shells
    [sampler_shell] = doubles.sampler_shells
    # One shell: a speaker's first ssh contact is serialised across the clock repair and the probes.
    assert sampler_shell is setter_shell
    state_dir = state_file(settings.state).parent
    assert sampler_shell.known_hosts == state_dir / "known_hosts"
    # The check finds no file and makes none; nothing was created by building the loop.
    assert ports.check_wifi_db(NOW) is None
    assert not (state_dir / DB_FILE_NAME).exists()
    # It checks the file beside the state file: a damaged one there is moved aside.
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / DB_FILE_NAME).write_bytes(b"not a database" * 512)
    assert ports.check_wifi_db(NOW) == state_dir / f"{DB_FILE_NAME}.corrupt-{NOW}"
```

Patch `tests/test_process_bounded.py`, `tests/test_sampler.py`, `tests/test_store_sqlite.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/tests/test_process_bounded.py b/tests/test_process_bounded.py
index c09caf0..944d853 100644
--- a/tests/test_process_bounded.py
+++ b/tests/test_process_bounded.py
@@ -6,6 +6,7 @@ pipe and a process do, which a recording runner cannot show.
 
 from __future__ import annotations
 
+import io
 import os
 import signal
 import time
@@ -153,6 +154,14 @@ def _peak(argv: list[str], *, returncode: int) -> int:
         tracemalloc.stop()
 
 
+def test_a_running_child_holds_no_buffered_reader_beside_the_capped_output(tmp_path: Path) -> None:
+    # The output is read from the descriptors: a buffered reader per pipe (io.DEFAULT_BUFFER_SIZE
+    # each) would be held unused for every child running at once, as many as the sampler's waves.
+    program = _program(tmp_path, "echo hi", "quiet")
+    _peak([program], returncode=0)
+    assert _peak([program], returncode=0) < 2 * io.DEFAULT_BUFFER_SIZE
+
+
 def test_memory_stays_at_the_cap_whatever_the_command_prints(tmp_path: Path) -> None:
     # A quiet command measures what starting a child costs; 1 MiB and 64 MiB of output both stop
     # at the cap, so neither adds more than the cap to it, nor differs from the other.
diff --git a/tests/test_sampler.py b/tests/test_sampler.py
index bb3a3dd..a778361 100644
--- a/tests/test_sampler.py
+++ b/tests/test_sampler.py
@@ -13,16 +13,24 @@ from __future__ import annotations
 import logging
 import threading
 import time
+from contextlib import nullcontext
 from datetime import UTC, timedelta, timezone
+from pathlib import Path
 from typing import TYPE_CHECKING
 
 import pytest
 
 from soundtouch_watchdog.adapters.memory.serve import ClockedStop
 from soundtouch_watchdog.adapters.memory.site import FakeClock
-from soundtouch_watchdog.adapters.memory.wifi import JumpingStop, MemoryWifiStore, ProbeScript, ScriptedProber
+from soundtouch_watchdog.adapters.memory.wifi import (
+    JumpingStop,
+    MemoryWifiStore,
+    ProbeScript,
+    ScriptedProber,
+    StoreOpener,
+)
 from soundtouch_watchdog.application.sampler import Sampler, SamplerConfig, SamplerPorts
-from soundtouch_watchdog.domain.errors import StoreFault
+from soundtouch_watchdog.domain.errors import DatabaseNewerError, SqliteTooOldError, StoreFault
 from soundtouch_watchdog.domain.shell import SpeakerAddress
 from soundtouch_watchdog.domain.wifi import Interface, SshOutcome, WifiSpeaker
 
@@ -65,7 +73,7 @@ def _sampler(
     config = SamplerConfig(
         interval_s=interval_s, exclude=exclude, max_parallel=max_parallel, retention_s=RETENTION_S, tz=tz
     )
-    return Sampler(config, SamplerPorts(sink=store, speakers=store, prober=prober, clock=clock))
+    return Sampler(config, SamplerPorts(open_store=lambda: nullcontext(store), prober=prober, clock=clock))
 
 
 def _round_times(store: MemoryWifiStore) -> list[int]:
@@ -308,3 +316,84 @@ def test_retention_prunes_every_stored_speaker_once_an_hour_then_vacuums() -> No
         (other, second - RETENTION_S),
     ]
     assert store.vacuums == 2
+
+
+# --- the store, opened on the sampler's own thread (31 Task 13) -------------------------------------
+
+
+def _opened_sampler(opener: StoreOpener, clock: FakeClock, prober: ScriptedProber | None = None) -> Sampler:
+    config = SamplerConfig(interval_s=MINUTE, exclude=frozenset(), max_parallel=8, retention_s=RETENTION_S, tz=UTC)
+    return Sampler(config, SamplerPorts(open_store=opener, prober=prober or ScriptedProber(), clock=clock))
+
+
+@pytest.mark.os_linux
+def test_the_store_is_opened_on_the_samplers_own_thread_and_closed_when_its_run_ends() -> None:
+    clock = FakeClock(NOON + 20)
+    store = MemoryWifiStore([S1])
+    opener = StoreOpener(store)
+    sampler = _opened_sampler(opener, clock)
+    sampler.start(ClockedStop(clock, waits=2))
+    sampler.join(5.0)
+    assert not sampler.alive
+    # An sqlite3 connection may only be used by the thread that opened it.
+    assert (opener.opened, opener.closed) == (["wifi-sampler"], ["wifi-sampler"])
+    assert _round_times(store) == [NOON + MINUTE, NOON + 2 * MINUTE]
+    assert (sampler.refused, sampler.ended_by) == (None, None)
+
+
+@pytest.mark.parametrize(
+    ("refusal", "names"),
+    [
+        (
+            DatabaseNewerError(Path("/srv/state/watchdog.sqlite"), stored=2, known=1),
+            ("/srv/state/watchdog.sqlite", "schema version 2, newer than 1"),
+        ),
+        (SqliteTooOldError((3, 29, 9), floor=(3, 30, 0)), ("SQLite 3.29.9", "3.30.0")),
+    ],
+    ids=["newer-schema", "sqlite-too-old"],
+)
+def test_a_store_the_sampler_may_not_use_ends_its_run_on_purpose_with_one_error(
+    caplog: pytest.LogCaptureFixture, refusal: Exception, names: tuple[str, str]
+) -> None:
+    clock = FakeClock(NOON + 20)
+    opener = StoreOpener(MemoryWifiStore([S1]), fails_with=refusal)
+    sampler = _opened_sampler(opener, clock)
+    with caplog.at_level(logging.INFO, logger=SAMPLER_LOGGER):
+        sampler.run(ClockedStop(clock, waits=5))
+    [line] = _warnings(caplog)
+    assert line.startswith("Wi-Fi sampling is off until serve restarts: ")
+    assert all(name in line for name in names)
+    assert sampler.refused is not None
+    assert all(name in sampler.refused for name in names)
+    assert opener.opened == [threading.current_thread().name]
+
+
+@pytest.mark.os_linux
+def test_an_exception_that_ends_the_thread_is_kept_for_the_loops_error_line() -> None:
+    clock = FakeClock(NOON + 20)
+    sampler = _opened_sampler(StoreOpener(MemoryWifiStore([S1]), fails_with=RuntimeError("the open broke")), clock)
+    sampler.start(ClockedStop(clock, waits=2))
+    sampler.join(5.0)
+    assert not sampler.alive
+    assert (sampler.ended_by, sampler.refused) == ("RuntimeError: the open broke", None)
+
+
+@pytest.mark.os_linux
+def test_a_stopped_round_writes_what_it_gathered_and_leaves_retention_to_the_next_run() -> None:
+    # 12:00:20: the round of 12:01 is the hour's first, which would prune and vacuum.
+    clock = FakeClock(NOON + 20)
+    store = MemoryWifiStore([S1, S2], stored=[("F0F000000009", NOON)])
+    gate = threading.Event()
+    prober = ScriptedProber(gate=gate)
+    stop = ClockedStop(clock, waits=5)
+    sampler = _opened_sampler(StoreOpener(store), clock, prober)
+    sampler.start(stop)
+    try:
+        assert prober.entered.wait(5.0)
+        stop.set()
+    finally:
+        gate.set()
+        stop.set()
+        sampler.join(5.0)
+    assert [[sample.device_id for sample in samples] for samples in store.rounds] == [[S1.device_id, S2.device_id]]
+    assert (store.prunes, store.vacuums) == ([], 0)
diff --git a/tests/test_store_sqlite.py b/tests/test_store_sqlite.py
index 66457de..d86a9d4 100644
--- a/tests/test_store_sqlite.py
+++ b/tests/test_store_sqlite.py
@@ -23,6 +23,7 @@ from soundtouch_watchdog.adapters.store.sqlite import (
     MIGRATIONS,
     SCHEMA_V1,
     SQLITE_FLOOR,
+    PerCallWifiSet,
     RoundWritten,
     WatchdogDb,
     fault_of,
@@ -50,7 +51,7 @@ if TYPE_CHECKING:
     from collections.abc import Callable
     from pathlib import Path
 
-    from soundtouch_watchdog.application.ports import SampleSink, WifiSetStore
+    from soundtouch_watchdog.application.ports import SamplerStore, SampleSink, WifiSetStore
 
 pytestmark = pytest.mark.os_linux
 
@@ -736,5 +737,53 @@ def test_the_store_conforms_to_the_sampler_ports(tmp_path: Path) -> None:
         sink: SampleSink = db
         wifi_set: WifiSetStore = db
 
+        store: SamplerStore = db
+
         assert sink.device_ids() == ()
         assert wifi_set.wifi_speakers().speakers == ()
+        assert store.device_ids() == ()
+
+
+# ------------------------------------------------------------------------------- the pass's set store
+
+
+def _in_thread(call: Callable[[], object]) -> object:
+    # The pass's thread is another than the sampler's: a store holding one connection fails there.
+    found: list[object] = []
+    worker = threading.Thread(target=lambda: found.append(call()))
+    worker.start()
+    worker.join(10.0)
+    return found[0]
+
+
+def test_the_pass_set_store_opens_for_each_call_so_any_thread_may_call_it(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    store: WifiSetStore = PerCallWifiSet(path)
+    _in_thread(lambda: store.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW))
+    found = store.wifi_speakers()
+    assert [speaker.device_id for speaker in found.speakers] == [SPEAKER_1]
+    assert stat.S_IMODE(path.stat().st_mode) == 0o600
+    # Closed after each call: nothing of this process holds the file, so a writer gets the lock at once.
+    with _open(path, busy_timeout_ms=0) as other:
+        other.record_wifi_set([_entry(NetworkState.WIRED)], read_at=NOW + 60)
+
+
+def test_the_pass_set_store_leaves_a_newer_file_alone_and_raises_nothing(tmp_path: Path) -> None:
+    path = _db_path(tmp_path)
+    _make_version_2(path)
+    before = _sha256(path)
+    store = PerCallWifiSet(path)
+    store.record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
+    assert store.wifi_speakers().speakers == ()
+    assert _sha256(path) == before
+    assert _set_rows(path) == []
+
+
+def test_the_pass_set_store_raises_the_store_error_of_a_damaged_file(tmp_path: Path) -> None:
+    # Busy, full and damaged stay WifiStoreError, so the pass warns (record_wifi_set) and goes on.
+    path = _db_path(tmp_path)
+    path.write_bytes(b"not a database" * 512)
+    with pytest.raises(_REFUSALS) as refused:
+        PerCallWifiSet(path).record_wifi_set([_entry(NetworkState.WIFI)], read_at=NOW)
+    assert isinstance(refused.value, WifiStoreError)
+    assert refused.value.fault is StoreFault.DAMAGED
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_process_bounded.py tests/test_sampler.py tests/test_sampler_live.py tests/test_serve_sampler.py tests/test_store_sqlite.py -q -p no:cacheprovider`

Expected: `6 errors` during collection (`PerCallWifiSet`, `SharedStop`, `StoreOpener`). Measured while building, at assertion level in `tests/test_sampler_live.py` and `tests/test_process_bounded.py`: `4 failed, 20 passed` (three `SamplerPorts(open_store=)`, one buffered reader of 339584 bytes over its bound).

- [ ] **Step 3: Write the implementation**

Patch `src/soundtouch_watchdog/adapters/config/watchdog.py`, `src/soundtouch_watchdog/adapters/memory/serve.py`, `src/soundtouch_watchdog/adapters/memory/wifi.py`, `src/soundtouch_watchdog/adapters/process.py`, `src/soundtouch_watchdog/adapters/store/__init__.py`, `src/soundtouch_watchdog/adapters/store/sqlite.py`, `src/soundtouch_watchdog/application/ports.py`, `src/soundtouch_watchdog/application/sampler.py`, `src/soundtouch_watchdog/application/serve.py`, `src/soundtouch_watchdog/composition/__init__.py` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/src/soundtouch_watchdog/adapters/config/watchdog.py b/src/soundtouch_watchdog/adapters/config/watchdog.py
index 5a922ab..cd29fc1 100644
--- a/src/soundtouch_watchdog/adapters/config/watchdog.py
+++ b/src/soundtouch_watchdog/adapters/config/watchdog.py
@@ -1931,6 +1931,8 @@ def serve_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> S
         True
         >>> config.budget.base_s, config.budget.speaker_wave_s, config.budget.stream_wave_s
         (300, 60.0, 15.0)
+        >>> config.wifi_probe_s
+        33.0
     """
     intervals = settings.intervals
     return ServeConfig(
@@ -1943,6 +1945,7 @@ def serve_config(settings: WatchdogSettings, *, notifiers: Collection[str]) -> S
         failing_passes_reported_at=settings.alerts.failing_passes_reported_at,
         repair_modes=settings.repair.repair_modes,
         repair_warnings=repair_warnings(settings),
+        wifi_probe_s=settings.wifi.probe_s,
     )
 
 
diff --git a/src/soundtouch_watchdog/adapters/memory/serve.py b/src/soundtouch_watchdog/adapters/memory/serve.py
index 1f686a9..73d4a7c 100644
--- a/src/soundtouch_watchdog/adapters/memory/serve.py
+++ b/src/soundtouch_watchdog/adapters/memory/serve.py
@@ -29,6 +29,7 @@ if TYPE_CHECKING:
 
     from ..config.watchdog import WatchdogSettings
     from ..email.config import EmailConfig
+    from ..speaker.ssh import SpeakerShell
     from .site import FakeClock
 
 __all__ = [
@@ -107,10 +108,13 @@ class ServeDoubles:
         heartbeat: Pinged when the settings name a heartbeat URL.
         clock_setter: Repairs reset clocks while the settings make the clock repair live, and
             records the state directory each maker built it for.
+        sampler_shells: Each speaker shell the Wi-Fi sampler's maker was handed (only while
+            sampling is on), so a test sees which shell its probes' ssh runs through.
     """
 
     heartbeat: SpyHeartbeat = field(default_factory=SpyHeartbeat)
     clock_setter: RecordingClockSetter = field(default_factory=RecordingClockSetter)
+    sampler_shells: list[SpeakerShell] = field(default_factory=list["SpeakerShell"])
 
 
 class RecordedTimer:
diff --git a/src/soundtouch_watchdog/adapters/memory/wifi.py b/src/soundtouch_watchdog/adapters/memory/wifi.py
index 1b4fe1d..1272559 100644
--- a/src/soundtouch_watchdog/adapters/memory/wifi.py
+++ b/src/soundtouch_watchdog/adapters/memory/wifi.py
@@ -1,4 +1,4 @@
-"""Test doubles for the Wi-Fi sampler: a store for its rounds and its set, a scripted prober, a jumping stop.
+"""Test doubles for the Wi-Fi sampler: its store and how it is opened, a scripted prober, two stops.
 
 :class:`MemoryWifiStore` is the database the sampler sees, both its ports at once
 (:class:`~soundtouch_watchdog.application.ports.SampleSink` and
@@ -12,9 +12,16 @@ duplicated), records every prune and vacuum, and raises
 wall-clock time each probe takes, which calls raise, and whether probes block on an event, and
 reads back which probes started and ended, in order.
 
+:class:`StoreOpener` is the sampler's ``open_store`` port over a :class:`MemoryWifiStore`: it records
+on which thread each open and close ran, refuses opens as a test scripts, and can hold a close.
+
 :class:`JumpingStop` is :class:`~.serve.ClockedStop` with a wall clock that a test also steps after
 chosen waits, as an NTP step or an operator's ``date -s`` would move it under a sleeping thread.
 
+:class:`SharedStop` is the stop one ``serve`` hands its loop and its sampler: the loop's thread sees
+a :class:`~.serve.ClockedStop` (its waits move the fake clock), every other thread a real event that
+is set when the loop's stop is, so a sampler waiting for its grid minute wakes when ``serve`` stops.
+
 Memory: the store keeps every round it is given (a test's few rounds); nothing here is for
 production.
 """
@@ -22,7 +29,9 @@ production.
 from __future__ import annotations
 
 import threading
+import time
 from collections import deque
+from contextlib import contextmanager
 from dataclasses import dataclass
 from typing import TYPE_CHECKING
 
@@ -33,13 +42,13 @@ from ..store.sqlite import RoundWritten, StoredWifiSet
 from .serve import ClockedStop
 
 if TYPE_CHECKING:
-    from collections.abc import Iterable, Mapping, Sequence
+    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
 
     from soundtouch_watchdog.domain.wifi import Sample, WifiSetEntry, WifiSpeaker
 
     from .site import FakeClock
 
-__all__ = ["JumpingStop", "MemoryWifiStore", "ProbeScript", "ScriptedProber"]
+__all__ = ["JumpingStop", "MemoryWifiStore", "ProbeScript", "ScriptedProber", "SharedStop", "StoreOpener"]
 
 #: How long a gated probe waits for its release at most, so a test that never releases fails
 #: instead of hanging the suite.
@@ -238,3 +247,99 @@ class JumpingStop:
             self._clock.advance(self._jumps.get(self._count, 0))
         self._count += 1
         return stopped
+
+
+class StoreOpener:
+    """The sampler's ``open_store`` port over one :class:`MemoryWifiStore`, recording every open and close.
+
+    Each open records the name of the thread it ran on in :attr:`opened`, then raises ``fails_with``
+    when one is given (every open), or yields the store; each close records its thread in
+    :attr:`closed` after sleeping ``close_delay_s`` and waiting for ``hold_close`` (at most ten
+    seconds), so a test sees a sampler that is still closing.
+
+    Args:
+        store: The store every open yields.
+        fails_with: The exception every open raises; ``None`` opens.
+        close_delay_s: Real seconds each close takes.
+        hold_close: An event each close waits for before it ends.
+    """
+
+    def __init__(
+        self,
+        store: MemoryWifiStore,
+        *,
+        fails_with: Exception | None = None,
+        close_delay_s: float = 0.0,
+        hold_close: threading.Event | None = None,
+    ) -> None:
+        """Keep the store and the script; nothing opened yet."""
+        self._store = store
+        self._fails_with = fails_with
+        self._close_delay_s = close_delay_s
+        self._hold_close = hold_close
+        self.opened: list[str] = []
+        self.closed: list[str] = []
+
+    @contextmanager
+    def __call__(self) -> Generator[MemoryWifiStore]:
+        """Open the store on the calling thread, or refuse as scripted; close it after the block."""
+        self.opened.append(threading.current_thread().name)
+        if self._fails_with is not None:
+            raise self._fails_with
+        try:
+            yield self._store
+        finally:
+            time.sleep(self._close_delay_s)
+            if self._hold_close is not None:
+                self._hold_close.wait(_GATE_LIMIT_S)
+            self.closed.append(threading.current_thread().name)
+
+
+class SharedStop:
+    """One stop for a serve loop and its sampler: a :class:`~.serve.ClockedStop` for the loop's thread.
+
+    The thread that made it (the test's, which runs the loop) waits as :class:`~.serve.ClockedStop`
+    does, moving the fake clock; every other thread waits on a real event, for at most its timeout.
+    Setting the stop, or the clocked stop setting itself once its waits are used up, sets the event.
+    ``on_check`` runs on the loop's thread each time it asks whether to stop, before every pass: a
+    test hands it a wait for the sampler's thread to end, so a check never races the thread.
+
+    Args:
+        clock: The clock the loop's waits move.
+        waits: How many of the loop's waits resume it before one stops it.
+        on_check: Run each time the loop's thread asks :meth:`is_set`.
+    """
+
+    def __init__(self, clock: FakeClock, *, waits: int, on_check: Callable[[], None] | None = None) -> None:
+        """Start unset."""
+        self._clocked = ClockedStop(clock, waits=waits)
+        self._event = threading.Event()
+        self._owner = threading.get_ident()
+        self._on_check = on_check
+
+    @property
+    def waited(self) -> list[float]:
+        """The timeouts of the loop's waits so far."""
+        return self._clocked.waited
+
+    def is_set(self) -> bool:
+        """The loop was asked to stop."""
+        if threading.get_ident() != self._owner:
+            return self._event.is_set()
+        if self._on_check is not None:
+            self._on_check()
+        return self._clocked.is_set()
+
+    def set(self) -> None:
+        """Ask the loop and the sampler to stop."""
+        self._clocked.set()
+        self._event.set()
+
+    def wait(self, timeout: float | None = None) -> bool:
+        """Wait as the loop's :class:`~.serve.ClockedStop`, or on the real event from any other thread."""
+        if threading.get_ident() != self._owner:
+            return self._event.wait(timeout)
+        stopped = self._clocked.wait(timeout)
+        if stopped:
+            self._event.set()
+        return stopped
diff --git a/src/soundtouch_watchdog/adapters/process.py b/src/soundtouch_watchdog/adapters/process.py
index 9456afa..c0fae5f 100644
--- a/src/soundtouch_watchdog/adapters/process.py
+++ b/src/soundtouch_watchdog/adapters/process.py
@@ -209,6 +209,10 @@ def run_bounded(
             stdout=subprocess.PIPE,
             stderr=subprocess.PIPE,
             env=child_environment(env_overrides=env_overrides, drop_env_prefixes=drop_env_prefixes),
+            # Unbuffered: _drain reads the descriptors with os.read, so a buffered reader's buffer
+            # (io.DEFAULT_BUFFER_SIZE, 128 KiB on 3.15) per pipe would be held unused, more than
+            # either cap, for every child running at once.
+            bufsize=0,
         )
     except FileNotFoundError:
         return _not_found(argv)
diff --git a/src/soundtouch_watchdog/adapters/store/__init__.py b/src/soundtouch_watchdog/adapters/store/__init__.py
index d27ccf5..9436e1b 100644
--- a/src/soundtouch_watchdog/adapters/store/__init__.py
+++ b/src/soundtouch_watchdog/adapters/store/__init__.py
@@ -7,6 +7,7 @@ from .sqlite import (
     MIGRATIONS,
     SCHEMA_V1,
     SQLITE_FLOOR,
+    PerCallWifiSet,
     RoundWritten,
     StoredWifiSet,
     WatchdogDb,
@@ -19,6 +20,7 @@ __all__ = [
     "MIGRATIONS",
     "SCHEMA_V1",
     "SQLITE_FLOOR",
+    "PerCallWifiSet",
     "RoundWritten",
     "StoredWifiSet",
     "WatchdogDb",
diff --git a/src/soundtouch_watchdog/adapters/store/sqlite.py b/src/soundtouch_watchdog/adapters/store/sqlite.py
index 98eed6f..ffdb7d9 100644
--- a/src/soundtouch_watchdog/adapters/store/sqlite.py
+++ b/src/soundtouch_watchdog/adapters/store/sqlite.py
@@ -8,6 +8,8 @@ not had yet. A file a newer release wrote is refused and left untouched
 :data:`SQLITE_FLOOR` is refused before any file is touched.
 
 Connections: each thread opens its own (``sqlite3`` refuses a connection used from another thread).
+The sampler holds one on its own thread for its run; a pass records the Wi-Fi set through
+:class:`PerCallWifiSet`, which opens one for each call and closes it after.
 Every connection runs with ``autocommit=True``, so no transaction stays open between two queries: a
 reader left inside one would keep its snapshot, never see a new sample, and stop the WAL checkpoint.
 Every write that spans statements runs in ``BEGIN IMMEDIATE``, which takes the write lock first and
@@ -29,9 +31,10 @@ Memory: :meth:`WatchdogDb.write_round` holds the one round it is given, :meth:`W
 the one set; :meth:`WatchdogDb.wifi_speakers` and :meth:`WatchdogDb.device_ids` hold one entry per
 speaker, bounded by the speakers sampled within the retention window. Retention and vacuum run
 inside SQLite and load nothing. SQLite's page cache is capped at 2 MB per connection
-(``cache_size=-2000``). Nothing grows with the number of stored samples. On disk, the ``-wal`` may
-grow while a reader holds back the checkpoint; a writer cuts it back to :data:`WAL_SIZE_LIMIT` when
-it restarts it.
+(``cache_size=-2000``), and ``serve`` holds two at most: the sampler's, and a pass's while it writes
+the set. Nothing grows with the number of stored samples. On disk, the ``-wal`` may grow while a
+reader holds back the checkpoint; a writer cuts it back to :data:`WAL_SIZE_LIMIT` when it restarts
+it.
 """
 
 from __future__ import annotations
@@ -70,6 +73,7 @@ __all__ = [
     "SCHEMA_V1",
     "SQLITE_FLOOR",
     "WAL_SIZE_LIMIT",
+    "PerCallWifiSet",
     "RoundWritten",
     "StoredWifiSet",
     "WatchdogDb",
@@ -659,3 +663,62 @@ class WatchdogDb:
             for entry in entries:
                 _record_entry(self._connection, entry, read_at=read_at)
             _retire(self._connection, entries, read_at=read_at)
+
+
+class PerCallWifiSet:
+    """The Wi-Fi set as a pass records it: each call opens the database, runs, and closes it.
+
+    A pass runs on ``serve``'s own thread every ``site_pass_s`` and writes the set in one short
+    transaction, so a connection held between passes would buy nothing and would tie the file to
+    that thread. A file a newer release wrote, or a library older than the floor, is no store this
+    release may use: the sampler's own open names it in its error line and sampling stays off, so
+    here the set is neither read nor written (nothing is raised, so the passes run on) and the
+    file is not opened again until ``serve`` restarts.
+
+    Args:
+        path: The database file; created by the first call, as :meth:`WatchdogDb.open` does.
+        busy_timeout_ms: How long a call waits for a lock the sampler holds.
+    """
+
+    __slots__ = ("_busy_timeout_ms", "_path", "_refused")
+
+    def __init__(self, path: Path, *, busy_timeout_ms: int = 5000) -> None:
+        """Keep the path; nothing is opened until a call."""
+        self._path = path
+        self._busy_timeout_ms = busy_timeout_ms
+        self._refused = False
+
+    def wifi_speakers(self) -> StoredWifiSet:
+        """Read the set, as :meth:`WatchdogDb.wifi_speakers`; empty once the file was refused.
+
+        Raises:
+            WifiStoreError: The open or the read was refused.
+        """
+        with self._opened() as db:
+            return StoredWifiSet(speakers=(), skipped=0) if db is None else db.wifi_speakers()
+
+    def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None:
+        """Write a pass's view of the set, as :meth:`WatchdogDb.record_wifi_set`; nothing once refused.
+
+        Raises:
+            ValueError: A ``WIFI`` entry carries no interface; nothing of the set is written.
+            WifiStoreError: The open or the write was refused; nothing of the set is written.
+        """
+        with self._opened() as db:
+            if db is not None:
+                db.record_wifi_set(entries, read_at=read_at)
+
+    @contextmanager
+    def _opened(self) -> Generator[WatchdogDb | None]:
+        """The database open for one call, or None once this release may not use the file."""
+        if self._refused:
+            yield None
+            return
+        try:
+            db = WatchdogDb.open(self._path, busy_timeout_ms=self._busy_timeout_ms)
+        except DatabaseNewerError, SqliteTooOldError:
+            self._refused = True
+            yield None
+            return
+        with db:
+            yield db
diff --git a/src/soundtouch_watchdog/application/ports.py b/src/soundtouch_watchdog/application/ports.py
index 140399b..cf5aa77 100644
--- a/src/soundtouch_watchdog/application/ports.py
+++ b/src/soundtouch_watchdog/application/ports.py
@@ -38,6 +38,7 @@ if TYPE_CHECKING:
     from .release_speaker import ReleaseOutcome, ReleaseRequest
     from .repair_command import RepairCommandOutcome, RepairCommandRequest
     from .repair_reset import ResetOutcome, ResetRequest
+    from .sampler import Sampler
     from .self_check import StateAccess
     from .serve import ServeLoop
     from .site import SiteAccess
@@ -524,6 +525,19 @@ class MakeClockSetter(Protocol):
     def __call__(self, settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None: ...
 
 
+class MakeSampler(Protocol):
+    """Build the Wi-Fi sampler ``serve`` runs, for settings that switch sampling on.
+
+    Its probes' ssh runs through ``speaker_shell``, the one speaker shell ``serve`` holds for every
+    ssh it runs; its thread opens the database at ``db_path``; ``clock`` is the wall clock its grid
+    is read on.
+    """
+
+    def __call__(
+        self, settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock
+    ) -> Sampler: ...
+
+
 class MakeRepairWriter(Protocol):
     """Build the writer ``serve`` adopts presets through, or ``None`` when the account repair is not live."""
 
@@ -585,6 +599,14 @@ class WifiSetStore(Protocol):
     def record_wifi_set(self, entries: Sequence[WifiSetEntry], *, read_at: int) -> None: ...
 
 
+class SamplerStore(SampleSink, WifiSetStore, Protocol):
+    """The database as the sampler's thread uses it: its rounds, its retention and the Wi-Fi set.
+
+    The sampler opens it on its own thread and closes it when it ends (an ``sqlite3`` connection
+    may only be used by the thread that opened it).
+    """
+
+
 class WifiProber(Protocol):
     """Probes one speaker's Wi-Fi link once: the sampler's view of ``adapters/speaker/wifi_probe.py``."""
 
@@ -613,6 +635,7 @@ __all__ = [
     "MakeKeyPresser",
     "MakePresetStorer",
     "MakeRepairWriter",
+    "MakeSampler",
     "Notifier",
     "Now",
     "OpenSite",
@@ -625,6 +648,7 @@ __all__ = [
     "RunRepair",
     "RunRepairReset",
     "SampleSink",
+    "SamplerStore",
     "SendEmail",
     "SendNotification",
     "ServiceReader",
diff --git a/src/soundtouch_watchdog/application/sampler.py b/src/soundtouch_watchdog/application/sampler.py
index cd69315..5564dbb 100644
--- a/src/soundtouch_watchdog/application/sampler.py
+++ b/src/soundtouch_watchdog/application/sampler.py
@@ -33,16 +33,30 @@ stamped with the round's grid minute. On the grid a minute without a row is a ga
   ``retention_s`` before the round's minute, then the file is vacuumed once. A refused retention
   is warned about as any store fault and tried again in the next round.
 
-Only a stop ends :meth:`Sampler.run`; a ``BaseException`` that is not an ``Exception`` ends the
-thread too, and the serve loop's restart covers it.
+The store: :meth:`Sampler.run` opens its own (``SamplerPorts.open_store``) on the thread it runs on
+and closes it when it ends, since an ``sqlite3`` connection may only be used by the thread that
+opened it. A store the sampler may not use ends :meth:`Sampler.run` on purpose, with one error line
+naming why (design 7.3): a file a newer release wrote (its path and both schema versions) or an
+SQLite library older than the floor (both library versions). Sampling is then off until ``serve``
+restarts, :attr:`Sampler.refused` says why, and the serve loop, which runs its passes on, does not
+start the sampler again.
+
+Otherwise only a stop ends :meth:`Sampler.run`. On the thread :meth:`Sampler.start` starts, any
+other exception (an open the store refused, a defect outside a round) ends the thread with its text
+kept in :attr:`Sampler.ended_by`, and the serve loop starts a new thread at its next site pass,
+naming it; a ``BaseException`` that is not an ``Exception`` ends the thread as well, with nothing
+kept. A stopped round writes what it gathered and leaves retention to the next run, so a stop waits
+for the running wave and that one write only.
 
 Memory: a round holds the set it read (one :class:`~..domain.wifi.WifiSpeaker` per Wi-Fi speaker),
 one :class:`~..domain.wifi.Sample` per speaker probed, and at most ``max_parallel`` running
 probes, each bounded by the speaker shell's output caps (64 KiB of stdout, 16 KiB of stderr); the
-write holds that one round. Between rounds the sampler keeps its warning memory only: the hour each
+write holds that one round. The store is one connection for the whole run, its SQLite page cache
+capped at 2 MB. Between rounds the sampler keeps its warning memory only: the hour each
 store fault and each exception type was last warned in (one entry per fault and type seen), the
 speakers warned about a changed host key on the current local day (cleared when the day changes),
-and three flags and counters. Nothing grows with the rounds run or with time.
+three flags and counters, and the two texts :attr:`Sampler.refused` and :attr:`Sampler.ended_by`.
+Nothing grows with the rounds run or with time.
 """
 
 from __future__ import annotations
@@ -55,15 +69,17 @@ from datetime import datetime
 from functools import partial
 from typing import TYPE_CHECKING
 
-from ..domain.errors import StoreFault, WifiStoreError
+from ..domain.errors import DatabaseNewerError, SqliteTooOldError, StoreFault, WifiStoreError
+from ..domain.text import describe_exception, without_url_secrets
 from ..domain.wifi import SshOutcome
 
 if TYPE_CHECKING:
-    from collections.abc import Sequence
+    from collections.abc import Callable, Sequence
+    from contextlib import AbstractContextManager
     from datetime import date, tzinfo
 
     from ..domain.wifi import Sample, WifiSpeaker
-    from .ports import Clock, SampleSink, WifiProber, WifiSetStore
+    from .ports import Clock, SamplerStore, WifiProber
     from .serve import StopSignal
 
 __all__ = ["Sampler", "SamplerConfig", "SamplerPorts"]
@@ -108,14 +124,13 @@ class SamplerPorts:
     """What the sampler talks to.
 
     Attributes:
-        sink: Where rounds are written and pruned.
-        speakers: The Wi-Fi set, read every round.
+        open_store: Opens the database :meth:`Sampler.run` writes its rounds to, prunes and reads the
+            Wi-Fi set from, on the thread it runs on; closed when it ends.
         prober: Probes one speaker.
         clock: The wall clock the grid is read on.
     """
 
-    sink: SampleSink
-    speakers: WifiSetStore
+    open_store: Callable[[], AbstractContextManager[SamplerStore]]
     prober: WifiProber
     clock: Clock
 
@@ -147,6 +162,8 @@ class Sampler:
         self._ports = ports
         self._memory = _Memory()
         self._thread: threading.Thread | None = None
+        self._refused: str | None = None
+        self._ended_by: str | None = None
 
     def start(self, stop: StopSignal) -> None:
         """Run :meth:`run` on a daemon thread named ``wifi-sampler``.
@@ -159,7 +176,8 @@ class Sampler:
         """
         if self.alive:
             raise RuntimeError("the Wi-Fi sampler already runs")
-        thread = threading.Thread(target=self.run, args=(stop,), name="wifi-sampler", daemon=True)
+        self._ended_by = None
+        thread = threading.Thread(target=self._thread_body, args=(stop,), name="wifi-sampler", daemon=True)
         self._thread = thread
         thread.start()
 
@@ -168,20 +186,50 @@ class Sampler:
         """The thread :meth:`start` started is running."""
         return self._thread is not None and self._thread.is_alive()
 
+    @property
+    def refused(self) -> str | None:
+        """Why sampling is off until ``serve`` restarts: the store's refusal; ``None`` while it is not."""
+        return self._refused
+
+    @property
+    def ended_by(self) -> str | None:
+        """The exception that ended the latest thread :meth:`start` started; ``None`` while none did."""
+        return self._ended_by
+
     def join(self, timeout_s: float) -> None:
         """Wait up to ``timeout_s`` seconds for the thread to end (at once when none was started)."""
         if self._thread is not None:
             self._thread.join(timeout_s)
 
     def run(self, stop: StopSignal) -> None:
-        """Run a round at every grid minute until ``stop`` is set: the thread's body.
+        """Open the store, then run a round at every grid minute until ``stop`` is set.
 
         Args:
             stop: The signal that ends it, checked before each wait and each wave.
+
+        Raises:
+            WifiStoreError: The store refused the open (busy past its timeout, damaged).
         """
+        try:
+            with self._ports.open_store() as store:
+                self._sample(store, stop)
+        except (DatabaseNewerError, SqliteTooOldError) as refusal:
+            # Raised by the open only (a round catches every Exception): this store is not ours to
+            # use, so sampling stays off for the run and the passes run on (design 7.3).
+            self._refused = without_url_secrets(describe_exception(refusal))
+            logger.error("Wi-Fi sampling is off until serve restarts: %s; the passes run on", self._refused)
+
+    def _thread_body(self, stop: StopSignal) -> None:
+        try:
+            self.run(stop)
+        except Exception as error:
+            # Kept for the serve loop's error line, which starts a new thread at its next site pass.
+            self._ended_by = without_url_secrets(describe_exception(error))
+
+    def _sample(self, store: SamplerStore, stop: StopSignal) -> None:
         due = self._next_grid(self._ports.clock.now())
         while (ts := self._await(due, stop)) is not None:
-            self._guarded_round(ts, stop)
+            self._guarded_round(store, ts=ts, stop=stop)
             due = self._after_round(ts)
 
     def _next_grid(self, now: int) -> int:
@@ -227,9 +275,9 @@ class Sampler:
             )
             memory.overrun_skipped = None
 
-    def _guarded_round(self, ts: int, stop: StopSignal) -> None:
+    def _guarded_round(self, store: SamplerStore, *, ts: int, stop: StopSignal) -> None:
         try:
-            self._round(ts, stop)
+            self._round(store, ts=ts, stop=stop)
         except Exception as error:
             # A round never ends the thread: the next minute is sampled whatever broke this one.
             if self._first_this_hour(f"exception:{type(error).__name__}", ts):
@@ -239,19 +287,22 @@ class Sampler:
                     error,
                 )
 
-    def _round(self, ts: int, stop: StopSignal) -> None:
-        speakers = self._read_set(ts)
+    def _round(self, store: SamplerStore, *, ts: int, stop: StopSignal) -> None:
+        speakers = self._read_set(store, ts)
         if speakers is None:
             return
         samples = self._probe(speakers, ts=ts, stop=stop)
-        self._write(samples, ts)
+        self._write(store, samples, ts)
         self._warn_host_keys(samples, ts)
-        self._retain(ts)
+        if stop.is_set():
+            # The stop waits for the running wave and its write only; retention is the next run's.
+            return
+        self._retain(store, ts)
 
-    def _read_set(self, ts: int) -> tuple[WifiSpeaker, ...] | None:
+    def _read_set(self, store: SamplerStore, ts: int) -> tuple[WifiSpeaker, ...] | None:
         """The speakers to probe, or None when the set could not be read (the round is skipped)."""
         try:
-            stored = self._ports.speakers.wifi_speakers()
+            stored = store.wifi_speakers()
         except WifiStoreError as error:
             self._warn_fault(error, ts, doing="reading the Wi-Fi set; the round is skipped")
             return None
@@ -279,11 +330,11 @@ class Sampler:
                 samples.extend(pool.map(probe, speakers[first : first + size]))
         return samples
 
-    def _write(self, samples: Sequence[Sample], ts: int) -> None:
+    def _write(self, store: SamplerStore, samples: Sequence[Sample], ts: int) -> None:
         if not samples:
             return
         try:
-            written = self._ports.sink.write_round(samples)
+            written = store.write_round(samples)
         except WifiStoreError as error:
             self._warn_fault(error, ts, doing=f"writing the round of {self._minute(ts)}; the round is dropped")
             return
@@ -318,16 +369,15 @@ class Sampler:
                 sample.error,
             )
 
-    def _retain(self, ts: int) -> None:
+    def _retain(self, store: SamplerStore, ts: int) -> None:
         hour = ts // _HOUR_S
         if self._memory.retained_hour == hour:
             return
-        sink = self._ports.sink
         before = ts - self._config.retention_s
         try:
-            for device_id in sink.device_ids():
-                sink.prune(device_id, before=before)
-            sink.vacuum()
+            for device_id in store.device_ids():
+                store.prune(device_id, before=before)
+            store.vacuum()
         except WifiStoreError as error:
             self._warn_fault(error, ts, doing="pruning the samples past their retention; the next round tries again")
             return
diff --git a/src/soundtouch_watchdog/application/serve.py b/src/soundtouch_watchdog/application/serve.py
index 7725715..79e2625 100644
--- a/src/soundtouch_watchdog/application/serve.py
+++ b/src/soundtouch_watchdog/application/serve.py
@@ -139,6 +139,21 @@ a site read in one wave that is 300 s + 70 s + 10 s + 1 s = 381 s for a pass tha
 300 s + 70 s + 3 s for a failing one, each extra speaker wave adding 60 s and each extra stream
 wave 15 s. A service manager's stop timeout must be longer (``TimeoutStopSec``): :func:`stop_latency_s`
 computes this figure, and ``install-service`` sizes the unit's timeout from it.
+
+While Wi-Fi sampling is on (:attr:`ServePorts.sampler`), the sampler runs on its own thread
+(:mod:`.sampler`), started right after the start message and on the same stop signal. Before each
+site pass the loop checks it: a thread that ended though nobody asked it to stop, and not on
+purpose (:attr:`~.sampler.Sampler.refused`: a database a newer release wrote, an SQLite older than
+the floor, which leave sampling off until a restart while the passes run on), is logged as an error
+and started anew, at most once per site pass. After the stop the loop joins the sampler for at most
+one speaker's worst case (``ServeConfig.wifi_probe_s``, ``tcp_timeout_s + ssh_timeout_s``) plus
+:data:`SAMPLER_JOIN_MARGIN_S`. That adds nothing to the figure above: the sampler sees the same
+stop, so the wave it was running when the stop came ends within one speaker's worst case of the
+stop, WHILE the running pass finishes, and its one write follows; that worst case is at most the
+pass deadline (the settings refuse more while sampling is on), and every stop latency is at least
+the pass deadline plus the margin. So :func:`stop_latency_s` stays the stop's bound. A write that a
+busy database holds past the join's bound is left to the process exit, which ends the daemon thread;
+SQLite rolls that one round back on the next open.
 """
 
 from __future__ import annotations
@@ -195,6 +210,7 @@ if TYPE_CHECKING:
         StateStore,
         WifiSetStore,
     )
+    from .sampler import Sampler
     from .site import SiteAccess
     from .state import StoredState
     from .watch_pass import PassConfig, PassOutcome
@@ -204,6 +220,7 @@ __all__ = [
     "DELIVERY_NOT_RECORDED_ON_STOP",
     "LOCK_WAITS_AFTER_A_FAILING_PASS",
     "LOCK_WAITS_AFTER_A_PINGED_PASS",
+    "SAMPLER_JOIN_MARGIN_S",
     "Carried",
     "ServeConfig",
     "ServeLoop",
@@ -228,6 +245,10 @@ LOCK_WAITS_AFTER_A_PINGED_PASS = 1
 #: Lock waits after its working time that a failing pass meets at most: the record, the failing
 #: count and the report's mark.
 LOCK_WAITS_AFTER_A_FAILING_PASS = 3
+#: What the join of the Wi-Fi sampler after a stop waits past one speaker's worst case: the lock-wait
+#: slices a failing pass adds past its working time, the least any stop latency adds past the pass
+#: deadline, so the join's bound never exceeds :func:`stop_latency_s`.
+SAMPLER_JOIN_MARGIN_S = LOCK_WAITS_AFTER_A_FAILING_PASS * LOCK_WAIT_SLICE_S
 
 
 class StopSignal(Protocol):
@@ -264,6 +285,8 @@ class ServeConfig:
             repair is off.
         repair_warnings: What the repair settings leave to refuse pass by pass, each logged as a
             warning at start.
+        wifi_probe_s: One Wi-Fi speaker's worst case, ``tcp_timeout_s + ssh_timeout_s``: what the
+            join of the sampler after a stop waits, plus :data:`SAMPLER_JOIN_MARGIN_S`.
     """
 
     passes: PassConfig
@@ -275,6 +298,7 @@ class ServeConfig:
     failing_passes_reported_at: int
     repair_modes: tuple[tuple[FindingKind, RepairMode], ...] = ()
     repair_warnings: tuple[str, ...] = ()
+    wifi_probe_s: float = 0.0
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -309,6 +333,8 @@ class ServePorts:
             ``None`` while sampling is off: a site that does not sample never opens or checks the file.
         wifi_set: Where each site and station pass records the set of Wi-Fi speakers
             (:mod:`.wifi_set`); ``None`` while Wi-Fi sampling is off, and then nothing is recorded.
+        sampler: The Wi-Fi sampler the loop runs on its own thread (see the module); ``None`` while
+            Wi-Fi sampling is off, and then nothing samples.
     """
 
     open_site: Callable[[], AbstractContextManager[SiteAccess]]
@@ -324,6 +350,7 @@ class ServePorts:
     preset_storer: PresetStorer | None = None
     check_wifi_db: Callable[[int], Path | None] | None = None
     wifi_set: WifiSetStore | None = None
+    sampler: Sampler | None = None
 
 
 @dataclass(frozen=True, slots=True, kw_only=True)
@@ -667,6 +694,11 @@ class ServeLoop:
         # reading that site.
         self._site = SiteWaves()
 
+    @property
+    def ports(self) -> ServePorts:
+        """What the loop reads, writes and sends through, as it was built."""
+        return self._ports
+
     @property
     def failing_passes(self) -> FailingPasses:
         """Passes in a row that raised, as this process counts them, and which streak was reported.
@@ -728,15 +760,41 @@ class ServeLoop:
                 )
             self._stop = stop
             self._start()
+            # After the start message: a sampler never runs for a serve that could not announce itself.
+            self._start_sampler(stop)
             while not stop.is_set():
                 now = self._ports.clock.now()
                 kind = self._schedule.due(now)
                 if kind is None:
                     stop.wait(self._schedule.wait_s(now))
-                else:
-                    self._tick(kind, started=now)
+                    continue
+                if kind is PassKind.SITE:
+                    self._revive_sampler(stop)
+                self._tick(kind, started=now)
+            self._join_sampler()
             logger.info("serve stopped")
 
+    def _start_sampler(self, stop: StopSignal) -> None:
+        sampler = self._ports.sampler
+        if sampler is not None:
+            sampler.start(stop)
+
+    def _revive_sampler(self, stop: StopSignal) -> None:
+        # Once per site pass, never more: a thread that dies at once is retried at the next one.
+        sampler = self._ports.sampler
+        if sampler is None or sampler.alive or sampler.refused is not None or stop.is_set():
+            return
+        logger.error(
+            "the Wi-Fi sampler's thread ended (%s); a new one is started",
+            sampler.ended_by or "no exception kept",
+        )
+        sampler.start(stop)
+
+    def _join_sampler(self) -> None:
+        sampler = self._ports.sampler
+        if sampler is not None:
+            sampler.join(self._config.wifi_probe_s + SAMPLER_JOIN_MARGIN_S)
+
     def _guard(self, deadline_s: float) -> tuple[PassGuard, Callable[[], None]]:
         deadline = self._deadline.budget(deadline_s)
         stop = self._stop
diff --git a/src/soundtouch_watchdog/composition/__init__.py b/src/soundtouch_watchdog/composition/__init__.py
index 95a7c2e..9e2c06d 100644
--- a/src/soundtouch_watchdog/composition/__init__.py
+++ b/src/soundtouch_watchdog/composition/__init__.py
@@ -44,7 +44,9 @@ from ..adapters.speaker.key_presser import HttpKeyPresser
 from ..adapters.speaker.preset_storer import HttpPresetStorer
 from ..adapters.speaker.ssh import SpeakerShell
 from ..adapters.speaker.ssh_clock import SshClockSetter
+from ..adapters.speaker.wifi_probe import WifiProbe
 from ..adapters.state import check_serve_instance, probe_state_access, serve_instance_lock, state_store_opener
+from ..adapters.store.sqlite import DB_FILE_NAME, PerCallWifiSet, WatchdogDb, set_aside_if_damaged
 from ..adapters.systemd import production_install_ports
 from ..adapters.user_name import this_user
 from ..application.accept import AcceptConfig, run_accept
@@ -53,12 +55,14 @@ from ..application.pass_guard import ProcessDeadline
 from ..application.release_speaker import ReleaseConfig, run_release_speaker
 from ..application.repair_command import RepairCommandConfig, run_repair_command
 from ..application.repair_reset import ResetConfig, run_repair_reset
+from ..application.sampler import Sampler, SamplerConfig, SamplerPorts
 from ..application.serve import ServeLoop, ServePorts, ServeSeams
 
 # Static conformance assertions - pyright verifies that each adapter function
 # structurally satisfies its corresponding Protocol at type-check time.
 if TYPE_CHECKING:
     from collections.abc import Callable, Mapping, Sequence
+    from pathlib import Path
     from typing import Any
 
     import httpx2
@@ -89,6 +93,7 @@ if TYPE_CHECKING:
         MakeKeyPresser,
         MakePresetStorer,
         MakeRepairWriter,
+        MakeSampler,
         Notifier,
         Now,
         OpenSite,
@@ -105,6 +110,7 @@ if TYPE_CHECKING:
         StateStore,
         Which,
         WhoRuns,
+        WifiSetStore,
     )
     from ..application.release_speaker import ReleaseOutcome, ReleaseRequest
     from ..application.repair_command import RepairCommandOutcome, RepairCommandRequest
@@ -352,6 +358,66 @@ def preset_storer_for(
     return HttpPresetStorer(timeout_s=timeouts.speaker_s, budget_s=timeouts.speaker_budget_s, transport=transport)
 
 
+_DAY_S = 86_400
+
+
+def sampler_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock) -> Sampler:
+    """The Wi-Fi sampler ``serve`` runs while ``[watchdog.wifi] enabled`` is on.
+
+    It samples on the grid of ``sample_interval_s``, in waves of ``max_parallel``, keeps
+    ``retention_days`` and warns about a changed host key once per local day of ``alerts.timezone``.
+    Its thread opens the database at ``db_path`` (created 0600 by the first open) and closes it
+    when it ends; each probe is a :class:`~..adapters.speaker.wifi_probe.WifiProbe` whose ssh runs
+    through ``speaker_shell``.
+
+    Args:
+        settings: The watchdog settings: ``[watchdog.wifi]`` and ``alerts.timezone``.
+        speaker_shell: The speaker shell ``serve`` holds, the one the clock repair's ssh runs through
+            too: a speaker's first contact is serialised across both.
+        db_path: The database file, ``watchdog.sqlite`` in the state directory.
+        clock: The wall clock the grid is read on and a migration is stamped with.
+
+    Returns:
+        The sampler, not started.
+    """
+    wifi = settings.wifi
+    config = SamplerConfig(
+        interval_s=wifi.sample_interval_s,
+        exclude=frozenset(wifi.exclude),
+        max_parallel=wifi.max_parallel,
+        retention_s=wifi.retention_days * _DAY_S,
+        tz=settings.alerts.zone(),
+    )
+    prober = WifiProbe(speaker_shell, tcp_timeout_s=wifi.tcp_timeout_s, ssh_timeout_s=wifi.ssh_timeout_s)
+    return Sampler(
+        config,
+        SamplerPorts(open_store=lambda: WatchdogDb.open(db_path, now=clock.now), prober=prober, clock=clock),
+    )
+
+
+@dataclass(frozen=True, slots=True, kw_only=True)
+class _WifiPorts:
+    # serve's three Wi-Fi ports, all None while sampling is off.
+    check_wifi_db: Callable[[int], Path | None] | None = None
+    wifi_set: WifiSetStore | None = None
+    sampler: Sampler | None = None
+
+
+def _wifi_ports(
+    settings: WatchdogSettings, *, state_dir: Path, speaker_shell: SpeakerShell, clock: Clock, make: MakeSampler
+) -> _WifiPorts:
+    # While sampling is off nothing may open, check or create the database: a site that does not
+    # sample keeps its state directory as it was.
+    if not settings.wifi.enabled:
+        return _WifiPorts()
+    path = state_dir / DB_FILE_NAME
+    return _WifiPorts(
+        check_wifi_db=lambda now: set_aside_if_damaged(path, now=now),
+        wifi_set=PerCallWifiSet(path),
+        sampler=make(settings, speaker_shell=speaker_shell, db_path=path, clock=clock),
+    )
+
+
 @dataclass(frozen=True, slots=True, kw_only=True)
 class ServeMakers:
     """What makes ``serve``'s optional ports from their settings sections.
@@ -362,6 +428,7 @@ class ServeMakers:
         repair_writer: Makes the preset writer, or ``None`` while the account repair is not live.
         key_presser: Makes the POWER presser, or ``None`` while the wedge repair is not live.
         preset_storer: Makes the preset storer, or ``None`` while the short repair is not live.
+        sampler: Makes the Wi-Fi sampler; asked only while ``[watchdog.wifi] enabled`` is on.
     """
 
     heartbeat: MakeHeartbeat = HttpHeartbeat
@@ -369,6 +436,7 @@ class ServeMakers:
     repair_writer: MakeRepairWriter = writer_for
     key_presser: MakeKeyPresser = key_presser_for
     preset_storer: MakePresetStorer = preset_storer_for
+    sampler: MakeSampler = sampler_for
 
 
 def serve_loop_builder(
@@ -386,15 +454,21 @@ def serve_loop_builder(
     anew and closes them after it. The intervals, the deadline budget and the lock-wait bound come
     from the settings (:func:`~..adapters.config.watchdog.serve_config`); ``deadline`` is how a
     pass past its deadline ends the process. ``makers`` (the production ones when ``None``) makes
-    the dead-man heartbeat, only when the settings name its URL, and the clock setter. Each loop
-    holds one speaker shell, which keeps the speakers' ``known_hosts`` beside the state file, and
-    hands it to every maker whose port runs ssh, so they all share it.
+    the dead-man heartbeat, only when the settings name its URL, the clock setter and the Wi-Fi
+    sampler. Each loop holds one speaker shell, which keeps the speakers' ``known_hosts`` beside the
+    state file, and hands it to every maker whose port runs ssh, so they all share it.
+
+    While ``[watchdog.wifi] enabled`` is on, the loop gets the Wi-Fi sample database
+    (``watchdog.sqlite`` beside the state file): the start's check that moves a damaged one aside,
+    the per-pass store of the Wi-Fi set, and the sampler. While it is off it gets none of them, and
+    nothing opens, checks or creates that file.
     """
     made = makers if makers is not None else ServeMakers()
 
     def build_serve_loop(settings: WatchdogSettings, *, notifiers: Sequence[Notifier]) -> ServeLoop:
         store = open_state_store(settings, create=True)
         shell = SpeakerShell(settings.ssh, state_dir=store.path.parent)
+        wifi = _wifi_ports(settings, state_dir=store.path.parent, speaker_shell=shell, clock=clock, make=made.sampler)
         ports = ServePorts(
             open_site=lambda: open_site(settings),
             store=store,
@@ -407,6 +481,9 @@ def serve_loop_builder(
             repair_writer=made.repair_writer(settings),
             key_presser=made.key_presser(settings),
             preset_storer=made.preset_storer(settings),
+            check_wifi_db=wifi.check_wifi_db,
+            wifi_set=wifi.wifi_set,
+            sampler=wifi.sampler,
         )
         return ServeLoop(
             ports, serve_config(settings, notifiers=[n.name for n in notifiers]), seams=ServeSeams(deadline=deadline)
@@ -532,7 +609,8 @@ def build_testing(
             no test reaches a real dead-man service, and the clock setter ``serve`` repairs reset
             clocks through while the settings make the clock repair live, so no test runs ssh; it
             records each speaker shell ``serve`` hands its maker in ``shells``, and the state
-            directory of each one it was built for in ``made_for``.
+            directory of each one it was built for in ``made_for``. The Wi-Fi sampler is the
+            production one; ``sampler_shells`` records the shell its maker was handed.
         host_addresses: What each host name resolves to when the settings check
             ``repair.speaker_service_url``, keyed by the name as it is written there, in lower
             case and with no final dot added (``aftertouch.lan``, ``aftertouch``); a name not in it
@@ -580,6 +658,14 @@ def build_testing(
         # FakeSite.stored_presets, and nothing reaches a network.
         return preset_storer_for(settings, transport=fake.transport())
 
+    def make_sampler(
+        settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock
+    ) -> Sampler:
+        # The production sampler, its shell recorded: a test that runs serve with sampling on
+        # chooses the ssh its probes run (``[watchdog.ssh] binary``), as it does for any ssh.
+        made.sampler_shells.append(speaker_shell)
+        return sampler_for(settings, speaker_shell=speaker_shell, db_path=db_path, clock=clock)
+
     def make_clock_setter(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
         # The same rule as production, but no test runs ssh through it: the shell is recorded, and
         # the directory its known_hosts is kept in, where the real setter's ssh would use it.
@@ -604,6 +690,7 @@ def build_testing(
             clock_setter=make_clock_setter,
             repair_writer=make_repair_writer,
             preset_storer=make_preset_storer,
+            sampler=make_sampler,
         ),
     )
 
@@ -664,6 +751,7 @@ __all__ = [
     "release_speaker_runner",
     "repair_reset_runner",
     "repair_runner",
+    "sampler_for",
     "send_email",
     "send_notification",
     "serve_loop_builder",
```

Patch `CHANGELOG.md`, `CONFIG.md` (apply with `git -C "$WT" apply` from a file holding this block):

```diff
diff --git a/CHANGELOG.md b/CHANGELOG.md
index 2d9b798..2249d41 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -80,6 +80,16 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   A speaker the service no longer lists and that has not answered for an hour leaves the set, so
   the sampler stops probing a speaker that left the site; a speaker answering at an address takes
   it over at once, and the speaker the set held there before leaves the set.
+- **Wi-Fi sampling runs in `serve`** while `[watchdog.wifi] enabled = true`: right after the start
+  message, a thread of its own probes every Wi-Fi speaker of the set once per `sample_interval_s`,
+  on the wall-clock grid, and writes each round into `watchdog.sqlite` in the state directory
+  (mode 0600, created by `serve`), keeping `retention_days` of samples. A stop of `serve` waits
+  for at most one round's running probes (one speaker's `tcp_timeout_s + ssh_timeout_s`), inside
+  the stop timeout `install-service` already gives the unit. A `watchdog.sqlite` a newer release
+  wrote is left untouched: sampling is off until `serve` restarts, one error line names the file and
+  both schema versions, and the passes run on. A sampler thread that ends any other way is logged as
+  an error and started again at the next site pass. With `enabled = false` nothing samples, and
+  `watchdog.sqlite` is neither created nor read.
 
 ### Changed
 - A speaker's first ssh contact runs alone, so no two logins append to `known_hosts` at once. The
@@ -99,7 +109,8 @@ the [Keep a Changelog](https://keepachangelog.com/) format.
   tried again until that has passed, where an ssh that could not connect is tried on the next
   pass. The `ip route` lookup of the default gateway is bounded the same way. The cap lives in a
   new runner, `run_bounded`; `run_command`, which `install-service` uses, is unchanged, so its
-  `systemctl` output stays uncapped.
+  `systemctl` output stays uncapped. `run_bounded` reads its pipes unbuffered, so a running
+  command holds no read buffer beside its capped output.
 - The refusals of `[watchdog.ssh] user`, `ntp_servers` and `fallback_server` name the rule as it
   is checked: letters, digits, `.` and `-`, starting with a letter or digit, at most 253
   characters. Before, these refusals (the user one under its old name `ssh_user`) said only "not
diff --git a/CONFIG.md b/CONFIG.md
index d11cb3c..f0dcd1d 100644
--- a/CONFIG.md
+++ b/CONFIG.md
@@ -1227,6 +1227,18 @@ link. Nothing is sampled while `enabled` is false, which is the default. Turn it
 that site's host configuration (`hosts/<hostname>.toml`, see "Configuration Layers"), not in a file
 every site shares.
 
+While `enabled` is true, `serve` starts the sampler right after its start message, on a thread of
+its own beside the passes. Every Wi-Fi speaker of the set is sampled once per `sample_interval_s`,
+on the wall-clock grid (each sample stamped with its grid minute), and each round is written to
+`watchdog.sqlite` in the state directory (mode 0600, created by `serve`), which keeps
+`retention_days` of samples. A stop of `serve` waits for at most the probes of the round then
+running, one speaker's `tcp_timeout_s + ssh_timeout_s`, which fits inside the stop timeout
+`install-service` gives the unit. A `watchdog.sqlite` that a newer release wrote is left untouched:
+sampling is off until `serve` restarts, an error line names the file and both schema versions, and
+the passes run on. A sampler thread that ends any other way is logged as an error and started again
+at the next site pass. While `enabled` is false, nothing samples and `watchdog.sqlite` is neither
+created nor read.
+
 | Key                 | Type            | Default | What it sets                                                               |
 |---------------------|-----------------|---------|----------------------------------------------------------------------------|
 | `enabled`           | boolean         | `false` | Sample the Wi-Fi speakers                                                  |
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd "$WT" && .venv/bin/python -m pytest tests/test_process_bounded.py tests/test_sampler.py tests/test_sampler_live.py tests/test_serve_sampler.py tests/test_store_sqlite.py -q -p no:cacheprovider`

Expected: `104 passed`.

- [ ] **Step 5: Prove each guard with a mutation battery**

Write this spec to `$SCR/battery-t13.json`:

```json
{
 "tests": [
  "tests/test_serve_sampler.py::test_the_sampler_starts_after_the_start_message_and_serve_returns_once_it_ended",
  "tests/test_serve_sampler.py::test_the_join_after_the_stop_gives_up_after_one_speakers_worst_case_and_the_margin",
  "tests/test_serve_sampler.py::test_the_join_waits_one_speakers_worst_case_from_the_settings",
  "tests/test_serve_sampler.py::test_a_dead_sampler_thread_is_logged_and_started_again_once_per_site_pass",
  "tests/test_serve_sampler.py::test_a_database_a_newer_release_wrote_turns_sampling_off_for_the_run_and_the_passes_run_on",
  "tests/test_serve_sampler.py::test_with_sampling_off_serve_gets_no_wifi_port_and_creates_no_database",
  "tests/test_serve_sampler.py::test_with_sampling_on_serve_gets_the_three_and_the_probes_share_the_clock_setters_shell",
  "tests/test_sampler_live.py::test_a_stop_during_the_first_probe_returns_within_that_probe_and_starts_no_later_one",
  "tests/test_sampler_live.py::test_a_round_of_eight_flooding_speakers_holds_no_more_than_their_capped_output_over_a_round_of_one",
  "tests/test_process_bounded.py::test_a_running_child_holds_no_buffered_reader_beside_the_capped_output",
  "tests/test_sampler.py::test_a_stopped_round_writes_what_it_gathered_and_leaves_retention_to_the_next_run",
  "tests/test_store_sqlite.py::test_the_pass_set_store_leaves_a_newer_file_alone_and_raises_nothing"
 ],
 "arms": [
  {
   "label": "sampler-on-when-disabled",
   "file": "src/soundtouch_watchdog/composition/__init__.py",
   "old": "    if not settings.wifi.enabled:\n        return _WifiPorts()\n",
   "new": "    if False:\n        return _WifiPorts()\n"
  },
  {
   "label": "separate-shells",
   "file": "src/soundtouch_watchdog/composition/__init__.py",
   "old": "speaker_shell=shell, clock=clock, make=made.sampler)",
   "new": "speaker_shell=SpeakerShell(settings.ssh, state_dir=store.path.parent), clock=clock, make=made.sampler)"
  },
  {
   "label": "restart-on-purpose-end",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "if sampler is None or sampler.alive or sampler.refused is not None or stop.is_set():",
   "new": "if sampler is None or sampler.alive or stop.is_set():"
  },
  {
   "label": "restart-every-tick",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "                if kind is PassKind.SITE:\n                    self._revive_sampler(stop)\n",
   "new": "                if True:\n                    self._revive_sampler(stop)\n"
  },
  {
   "label": "no-join",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "            self._join_sampler()\n            logger.info(\"serve stopped\")\n",
   "new": "            logger.info(\"serve stopped\")\n"
  },
  {
   "label": "started-before-start-message",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "            self._start()\n            # After the start message: a sampler never runs for a serve that could not announce itself.\n            self._start_sampler(stop)\n",
   "new": "            self._start_sampler(stop)\n            self._start()\n"
  },
  {
   "label": "join-bound",
   "file": "src/soundtouch_watchdog/application/serve.py",
   "old": "sampler.join(self._config.wifi_probe_s + SAMPLER_JOIN_MARGIN_S)",
   "new": "sampler.join(self._config.wifi_probe_s + 30)"
  },
  {
   "label": "join-bound-from-settings",
   "file": "src/soundtouch_watchdog/adapters/config/watchdog.py",
   "old": "        wifi_probe_s=settings.wifi.probe_s,\n",
   "new": "        wifi_probe_s=0.0,\n"
  },
  {
   "label": "no-stop-check-between-waves",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "                if stop.is_set():\n                    break\n",
   "new": "                if False:\n                    break\n"
  },
  {
   "label": "retention-after-stop",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        if stop.is_set():\n            # The stop waits for the running wave and its write only; retention is the next run's.\n            return\n",
   "new": ""
  },
  {
   "label": "refusal-is-a-crash",
   "file": "src/soundtouch_watchdog/application/sampler.py",
   "old": "        except (DatabaseNewerError, SqliteTooOldError) as refusal:",
   "new": "        except ArithmeticError as refusal:"
  },
  {
   "label": "pass-set-store-raises-on-newer",
   "file": "src/soundtouch_watchdog/adapters/store/sqlite.py",
   "old": "        except DatabaseNewerError, SqliteTooOldError:\n            self._refused = True\n",
   "new": "        except ArithmeticError:\n            self._refused = True\n"
  },
  {
   "label": "buffered-pipes",
   "file": "src/soundtouch_watchdog/adapters/process.py",
   "old": "            bufsize=0,\n",
   "new": "            bufsize=-1,\n"
  }
 ]
}
```

Run: `cd "$WT" && python3 "$MA" --battery "$SCR/battery-t13.json" --timeout 300 --log-dir "$SCR/arms-t13"`

Expected: `baseline: GREEN`, 13 `KILLED` lines (`sampler-on-when-disabled`, `separate-shells`, `restart-on-purpose-end`, `restart-every-tick`, `no-join`, `started-before-start-message`, `join-bound`, `join-bound-from-settings`, `no-stop-check-between-waves`, `retention-after-stop`, `refusal-is-a-crash`, `pass-set-store-raises-on-newer`, `buffered-pipes`), `final baseline: GREEN`.

- [ ] **Step 6: Run the gate**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 7: Commit**

Write `$SCR/msg-t13.txt` holding this message:

```text
feat(wifi): serve runs the sampler while [watchdog.wifi] enabled is on, and nothing while it is off (31 Task 13)

composition: serve_loop_builder gives the loop its three Wi-Fi ports only while sampling is on:
the start's check (set_aside_if_damaged on <state dir>/watchdog.sqlite), the pass's set store
(PerCallWifiSet) and the sampler (ServeMakers.sampler, sampler_for: SamplerConfig from
[watchdog.wifi] and alerts.timezone, a WifiProbe on the SAME SpeakerShell the clock setter gets).
While it is off all three are None and nothing opens, checks or creates the file.
build_testing's maker records the shell in ServeDoubles.sampler_shells.

sampler: SamplerPorts takes open_store (a factory of a SamplerStore, the new port joining
SampleSink and WifiSetStore) instead of an open sink and set: run() opens the store on its own
thread and closes it when it ends. A DatabaseNewerError or SqliteTooOldError at the open ends run()
on purpose with one ERROR line naming the file and both versions (Sampler.refused); any other
exception that ends the thread is kept in Sampler.ended_by. A stopped round writes what it gathered
and leaves retention to the next run.

serve: ServePorts.sampler (last field) is started right after the start message on the same stop
signal; before each site pass a thread that ended though not stopped and not on purpose is logged
as an error and started again (at most once per site pass); after the stop it is joined for at
most ServeConfig.wifi_probe_s (tcp_timeout_s + ssh_timeout_s) plus SAMPLER_JOIN_MARGIN_S (3 s, the
lock-wait slices every stop latency adds past the pass deadline), so stop_latency_s is unchanged.
ServeLoop.ports exposes what the loop was built with.

store: PerCallWifiSet opens WatchdogDb for each call and closes it after (a pass runs on serve's
thread, the sampler on its own); a file a newer release wrote is neither read nor written and
raises nothing, so the passes run on.

process: run_bounded opens its pipes unbuffered. _drain reads the descriptors with os.read, so
Popen's buffered readers (128 KiB per pipe on 3.15) were held unused for every running child:
measured, 8 flooding probes held 2.07 MB over one, now under 0.5 MB.

Memory: per running probe its capped stdout and stderr (80 KiB) and one copy of them as the
output is cut, at most max_parallel at once; one round's samples for its write; one SQLite
connection (page cache capped at 2 MB) on the sampler's thread for its run, and one on serve's
thread while a pass writes the set.
```

then in its own call: `git -C "$WT" add -A && git -C "$WT" commit -F "$SCR/msg-t13.txt"` (after
`git -C "$WT" status --short` shows only this task's files).

### Task 14: M2 merge step

**Files:** none of its own; `CHANGELOG.md` only if the rebase conflicts there.

**Skills:** none

**Interfaces:** none.

**Out of scope** - do NOT touch, though they look related:
- A release, a tag or a version bump: each on the owner's word only (Q3: M1 and M2 ship in one
  release).
- Any site's configuration: switching sampling on is CP-2's, through the site's machine repository.

**STOP conditions** - stop and report rather than improvise, if:
- the rebase conflicts anywhere but `CHANGELOG.md`, or a conflict there is not two additions at the
  same place;
- the gate fails on the rebased tree;
- `origin/main` gained a commit that touches `adapters/config/not_sensitive.py`'s list and a new
  `[watchdog.wifi]` key's name now looks secret to the name rule (none does at `3ec7fb7`).

- [ ] **Step 1: Rebase onto `origin/main`**

Run: `git -C "$WT" fetch origin && git -C "$WT" rebase origin/main`

Expected: nothing to do while `origin/main` is still `c5ed4c1`, the base the tasks were written on.
If it moved and `CHANGELOG.md` conflicts, keep `[Unreleased]` above the newest release heading with
every entry of both sides under it, none moved under a released one.

- [ ] **Step 2: Run the gate on the rebased tree**

Run: `git -C "$WT" add -A && make -C "$WT" test`

Expected: `{"result":"pass","stages":6,"scripts":15}`. Then `git -C "$WT" checkout -- pyproject.toml`.

- [ ] **Step 3: Merge and push on the owner's word**

Merge the branch to `main` and push only when the owner says so; the release with M1 likewise.

### CP-2: the side-by-side run (Q1)

Two days of the new sampler beside the old one at the site that samples today, then a minute by
minute comparison of lost and slow. M3 starts on its result. Nothing here is a task of this
repository: the switch is the site's machine repository's, and the comparison script below is a
scratch tool, never committed.

1. **The site runs a release that knows `[watchdog.wifi]`.** A release before M2 refuses the table
   (`WatchdogSettings` forbids unknown keys: exit 78, `serve` does not start), so the switch goes in
   only after such a release is installed and verified there, never before. How M2 reaches that
   site was settled with CP-1's Q3 (Q6): M1 and M2 ship in one release.
2. **Switch on at that site only**, through its machine repository: a drop-in setting
   `[watchdog.wifi] enabled = true` (and `exclude` for a speaker that must not be probed), deployed
   and `serve` restarted. Every other site keeps the default `false`, and so creates no
   `watchdog.sqlite`.
3. **Check it runs**, read-only, once the first site pass after the restart has written the Wi-Fi
   set (until then the set is empty and the rounds probe nothing): `self-check` reports no
   `ssh-missing`; `watchdog.sqlite` exists in the state directory with mode 0600; its sample count
   grows by N each minute, N being the Wi-Fi speakers in the set less the excluded ones
   (`SELECT COUNT(*) FROM wifi_speaker WHERE wifi = 1`, read the same way)
   (`python3 -I -c 'import sqlite3,sys; c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro", uri=True); print(c.execute("SELECT COUNT(*) FROM sample").fetchone()[0])' <state dir>/watchdog.sqlite`);
   the journal of the unit holds none of `Wi-Fi sampling is off until serve restarts`,
   `the Wi-Fi sampler's thread ended`, `Wi-Fi sampling failed`, `a Wi-Fi sampling round failed`,
   `Wi-Fi set not recorded`, `a sampling round ran past its minute`.
4. **Two whole local days** with both samplers running, the first beginning after step 3 passed
   (the script's `--since`). Both start their ssh on the full minute, so
   each Wi-Fi speaker gets two logins a minute (accepted with Q1).
5. **Compare** with the script below, run on the site as the service user over the two days, the
   old log's rotations named too, with the site's own `python3 -I` (measured read-only 2026-12-20:
   the site's container runs Python 3.14.4, which reads the script's PEP 758 `except` clause, 3.14
   or newer, and `sqlite3`'s `autocommit=`, 3.12 or newer, so no other interpreter is needed). It keys both sides by (address, wall-clock minute) and reports per
   address the minutes each side holds and lost and slow found by both, by one side only, or (a
   minute the old sampler calls lost and the new one "no login": a changed host key, a refused
   connection or login (D-34), or a local failure) reclassified. The rule, fixed before the run (D-23 and Q8's answer): an address is alike when lost
   and slow each disagree on at most 2 plus 5 % of the minutes either side found, the new side holds
   at least 99 % of the minutes the old log holds, and on at least 99 % of the shared minutes
   `reachable`, `connected`, BSSID and frequency agree and the signal agrees within 8 dB. Every address alike:
   M3 starts. Any address not alike: M3 waits, the minutes that disagree are read from both sides
   and the cause is found before the cut-over is planned.
6. **Afterwards** sampling is switched off again (Q7's answer) and comes back at the cut-over
   (CP-3), until which the old sampler stays.

The script (tested in scratch against a real schema-v1 database and a partly gzipped old log, with
a battery of 22 mutation arms, every one killed, and replayed over two real days of the old log: a
faithful copy is alike; every other minute missing, a wrong frequency and a signal 20 dB off are not):

Create `$SCR/compare_wifi_samples.py`, copy it to the site and run it there:

```python
"""Compare the new sampler's minutes with the old sampler's log, minute by minute (backlog [31], CP-2).

Run on the sampling site as the watchdog's service user, after both samplers ran side by side:

    python3 -I compare_wifi_samples.py --db <state dir>/watchdog.sqlite \
        --jsonl <old log>.1.gz --jsonl <old log> --since 2027-01-04T00:00 --until 2027-01-06T00:00

The old log is read line by line (its rotations ``.N`` and ``.N.gz`` may be named too); the
database is opened read-only. Both are keyed by (address, wall-clock minute). The old sampler
counted a minute lost whenever ssh did not exit 0; the new one says lost only when ssh did not get
in (255) or ran out of time, and "no login" for a changed host key, a refused connection or login
(D-34) or a local failure, so a minute the old log calls lost and the new one calls "no login" is
counted apart, not as a lost or slow disagreement.

An address is alike when all three checks hold (fixed before the run, owner, 2026-12-21):

- lost_slow: lost and slow each disagree on at most 2 + 5 % of the minutes either side found;
- coverage: the new side holds at least 99 % of the minutes the old side holds;
- fields: on at least 99 % of the shared minutes reachable, connected, BSSID and frequency are equal
  and the signal differs by at most 8 dB. A value only one side has is a difference, and sides that
  never both hold a link compared nothing, which is not alike.

Memory: the old log's minutes inside the window, one small tuple per (address, minute); the
database rows are streamed. Two days of three speakers are about 8640 entries.

Exit codes: 0 compared (the verdict is in the output), 2 an input could not be read or the window
holds no minute.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

__all__ = ["main"]


@dataclass(frozen=True, slots=True)
class Minute:
    lost: bool
    slow: bool
    no_login: bool
    reachable: bool
    connected: bool | None = None
    bssid: str | None = None
    freq_mhz: int | None = None
    signal_dbm: int | None = None


#: The largest signal difference that still agrees. On 14 days of the old log no speaker moved by more
#: from one minute to the next on more than 0.33 % of its minutes (at 6 dB one did on 1.11 %).
SIGNAL_TOLERANCE_DB = 8


def _link(connected: object, bssid: object, freq_mhz: object, signal_dbm: object) -> dict[str, object]:
    return {
        "connected": None if connected is None else bool(connected),
        "bssid": str(bssid).lower() if bssid else None,
        "freq_mhz": freq_mhz,
        "signal_dbm": signal_dbm,
    }


def _lines(path: Path) -> Iterator[str]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
        yield from handle


def old_minutes(paths: list[Path], *, since: int, until: int) -> tuple[dict[tuple[str, int], Minute], int]:
    """The old log's minutes in [since, until) by (address, minute), and how many lines were torn."""
    found: dict[tuple[str, int], Minute] = {}
    torn = 0
    for path in paths:
        for line in _lines(path):
            try:
                record = json.loads(line)
                ts, ip = int(float(record["ts"]) // 60 * 60), str(record["ip"])
            except ValueError, KeyError, TypeError:
                torn += 1
                continue
            if since <= ts < until:
                ok = bool(record.get("ssh_ok"))
                reachable = bool(record.get("reachable"))
                link = _link(*(record.get(key) for key in ("connected", "bssid", "freq_mhz", "signal_dbm")))
                found[(ip, ts)] = Minute(
                    lost=not ok, slow=ok and not reachable, no_login=False, reachable=reachable, **link
                )
    return found, torn


def new_minutes(db: Path, *, since: int, until: int) -> Iterator[tuple[tuple[str, int], Minute]]:
    """The new database's minutes in [since, until), streamed in (address, minute) order."""
    connection = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, autocommit=True)
    try:
        rows = connection.execute(
            "SELECT ip, ts, ssh_outcome, reachable, connected, bssid, freq_mhz, signal_dbm FROM sample"
            " WHERE ts >= ? AND ts < ? ORDER BY ip, ts",
            (since, until),
        )
        for ip, ts, outcome, reachable, *link in rows:
            minute = Minute(
                lost=outcome == "lost",
                slow=outcome == "ok" and not reachable,
                no_login=outcome in ("hostkey", "refused", "unusable"),
                reachable=bool(reachable),
                **_link(*link),
            )
            yield (ip, ts), minute
    finally:
        connection.close()


def compare(
    old: dict[tuple[str, int], Minute], new: Iterator[tuple[tuple[str, int], Minute]]
) -> dict[str, Counter[str]]:
    """Per address: minutes each side holds, and lost and slow found by both, by one only, or reclassified."""
    by_ip: dict[str, Counter[str]] = {}
    seen: set[tuple[str, int]] = set()
    for key, mine in new:
        seen.add(key)
        count = by_ip.setdefault(key[0], Counter())
        count["new_minutes"] += 1
        theirs = old.get(key)
        if theirs is None:
            count["new_only_minutes"] += 1
            count["lost_new_only"] += mine.lost
            count["slow_new_only"] += mine.slow
            continue
        count["both_minutes"] += 1
        _tally(count, theirs, mine)
        _tally_fields(count, theirs, mine)
    for key, theirs in old.items():
        count = by_ip.setdefault(key[0], Counter())
        count["old_minutes"] += 1
        if key not in seen:
            count["old_only_minutes"] += 1
            count["lost_old_only"] += theirs.lost
            count["slow_old_only"] += theirs.slow
    return by_ip


def _tally(count: Counter[str], theirs: Minute, mine: Minute) -> None:
    if theirs.lost and mine.no_login:
        count["lost_old_no_login_new"] += 1
        return
    for name, a, b in (("lost", theirs.lost, mine.lost), ("slow", theirs.slow, mine.slow)):
        if a and b:
            count[f"{name}_both"] += 1
        elif a:
            count[f"{name}_old_only"] += 1
        elif b:
            count[f"{name}_new_only"] += 1


def _tally_fields(count: Counter[str], theirs: Minute, mine: Minute) -> None:
    count["link_minutes"] += theirs.connected is not None and mine.connected is not None
    differing = [
        name for name in ("reachable", "connected", "bssid", "freq_mhz") if getattr(theirs, name) != getattr(mine, name)
    ]
    if _signals_differ(theirs.signal_dbm, mine.signal_dbm):
        differing.append("signal_dbm")
    for name in differing:
        count[f"{name}_differs"] += 1
    count["fields_differ_minutes"] += bool(differing)


def _signals_differ(a: int | None, b: int | None) -> bool:
    if a is None or b is None:
        return a is not b
    return abs(a - b) > SIGNAL_TOLERANCE_DB


def checks(count: Counter[str]) -> dict[str, bool]:
    """The pre-registered rule's three checks for one address."""
    shared, old = count["both_minutes"], count["old_minutes"]
    return {
        "lost_slow": alike(count),
        "coverage": old > 0 and shared * 100 >= old * 99,
        "fields": count["link_minutes"] > 0 and count["fields_differ_minutes"] * 100 <= shared,
    }


def alike(count: Counter[str]) -> bool:
    """The lost and slow check: per address, lost and slow disagree on at most 2 + 5 % of the minutes either found."""
    for name in ("lost", "slow"):
        either = count[f"{name}_both"] + count[f"{name}_old_only"] + count[f"{name}_new_only"]
        if count[f"{name}_old_only"] + count[f"{name}_new_only"] > 2 + either // 20:
            return False
    return True


def _epoch(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--jsonl", type=Path, action="append", required=True)
    parser.add_argument("--since", required=True, help="local ISO time, inclusive")
    parser.add_argument("--until", required=True, help="local ISO time, exclusive")
    args = parser.parse_args(argv)
    since, until = _epoch(args.since), _epoch(args.until)
    try:
        old, torn = old_minutes(args.jsonl, since=since, until=until)
        by_ip = compare(old, new_minutes(args.db, since=since, until=until))
    except (OSError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not by_ip:
        print("error: neither side holds a minute in the window", file=sys.stderr)
        return 2
    data = {}
    for ip, count in sorted(by_ip.items()):
        verdicts = checks(count)
        data[ip] = {**dict(sorted(count.items())), "checks": verdicts, "alike": all(verdicts.values())}
    verdict = all(entry["alike"] for entry in data.values())
    envelope = {"ok": True, "command": "compare", "alike": verdict, "data": data, "skipped": {"torn_lines": torn}}
    print(json.dumps(envelope, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

## False premises found while planning

- **"52 commits behind origin/main."** The branch shared no history with `origin/main`:
  `git merge-base HEAD origin/main` printed nothing (exit 1), because `origin/main` starts at the
  public 0.2.0 import of 2026-12-14. `git rebase origin/main` tried to replay all 246 commits of the
  old history and stopped on add/add conflicts in the first one; it was aborted
  (`git rebase --abort`, branch back at `a0d84fe`). The three docs commits touch one new file only,
  so they were replayed alone: `git rebase --onto origin/main cde1c8d` gave `4a0a24e`, `fde5e3d`,
  `29b95f6` on `87fcac9`, without a conflict. The old tip stays reachable as `a0d84fe` in the reflog.
- **Design 5.1, "its tests stay as they are and must stay green."** Not possible with decision 3:
  five places in `tests/test_ssh_clock.py`, three in `tests/test_clock_repair_pass.py` and one each
  in three other test files set or read the moved keys. Their assertions stay; Task 2 changes how
  they build the settings.
- **Design 2, "`run_command` buffers a command's whole output ... with no cap."** True, and the
  design's remedy was to add the cap to `run_command`. `install-service` reads `systemctl` output
  through it too, so the cap goes into a second runner the speaker shell uses (decision D-1).

### Found while detailing and building M2

- **MID M2, "checked below `serve_stop_latency_s` at load."** `serve_stop_latency_s` is a function of
  the settings AND the site's waves of reads (`SiteWaves`), which a settings load cannot know. The
  load refuses `probe_s > intervals.pass_deadline_s` while sampling is on instead; the stop latency
  is never below the pass deadline, and the sampler's last wave runs while the pass finishes (D-15).
- **MID M2's settings list** carried `link_back_samples`, `report_at`, `report_days` and
  `import_jsonl`, keys nothing in M2 reads; a key shipped before its reader is a setting that does
  nothing. They come with M3 to M5 (D-13).
- **MID M2, `classify(returncode, *, host_key_changed, got_in)`.** An int alone cannot tell ssh's
  local timeout (124) from a remote command that exited 124 after ssh got in; M1's int sentinels
  needed a typed end (`RunEnd`) beside them first (Task 4, D-12).
- **MID M2, the stop "calls `executor.shutdown(wait=True, cancel_futures=True)`".** Built as waves:
  the stop is checked before each wave, so a stop waits for one wave by construction (D-20). Since
  D-31 one pool, every probe checking the stop before it starts.
- **MID M2, damage while `serve` runs: "a `sqlite3.DatabaseError`".** Application code may not import
  the adapter or `sqlite3` (import-linter), so it could not tell a busy file from a full disk from a
  damaged one. The store raises the domain's `WifiStoreError` naming a `StoreFault` (D-16).
- **MID M2, "moved aside as `watchdog.sqlite.corrupt-<UTC>`."** The state file's precedent names a
  moved file by epoch seconds (`<name>.corrupt-<epoch>`, `-1`, `-2` when taken); the database follows
  it (D-17).
- **MID M2's memory test, "peak RSS of the child".** Measured in process with `tracemalloc` (D-19).
  The brief's own figure, "8 capped buffers of 80 KiB", was false: `subprocess.Popen` gave each pipe
  a 128 KiB buffered reader the cap never saw; `run_bounded` now reads unbuffered (`bufsize=0`).
- **`SpeakerShell`'s constructor raised for an unusable state directory**, which would have taken
  the whole loop down at composition; it is now a `NOT_STARTABLE` result of the call (Task 4).
- **The keyword `shell=`** for the injected speaker shell trips bandit `B604` (a call with
  `shell=`); it is `speaker_shell=` (Task 4).
- **A first-contact test with one shell** cannot tell a process-wide lock from one per shell
  instance; the tests drive two shells (Task 5).
- **`build_sample` with seven parameters** (the brief) breaks `PLR0913`; the probe's results travel as
  one `ProbeResult` (Task 7).
- **A battery arm dropping `re.ASCII` from `wlan[0-9]`** is an equivalent mutant (`[0-9]` is an ASCII
  range either way); it was replaced by an arm writing `\d` (Task 7).
- **The planner's own brief said 45 does not divide 3600.** It does (80); the divisor rule was built
  from the arithmetic, not the brief (Task 6).
- **Opening the file `mode=rw` for `quick_check` deletes a `-wal` on close** after merging it into the
  damaged file (measured); the check sets `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`. A writer's
  `BEGIN IMMEDIATE` does not block `quick_check` (a WAL reader); the busy case is tested with an
  exclusive lock holder (Task 10).
- **`StoredState` has no optional fields:** every field is required, so `db_corrupt_notice` is too
  (Task 10).
- **Task 10's own first build** showed a never-blocking line as history (`earlier passes:`, `stood
  before:`) in `install-service`'s output; found when the open points of the build were read, fixed
  in the same task (D-18).
- **The reader's tests use `httpx2.MockTransport`** and a manual monotonic clock, not
  `pytest-httpserver`; and every regular pass reads every speaker, station passes included (Task
  11, D-21). `FakeClock` lives in `adapters/memory/site.py` (Task 12).
- **`origin/main` moved** while M2 was detailed, from `3bc535e` to `c5ed4c1`: `3ec7fb7` (a config
  key whose name looks secret must be listed in `not_sensitive.py`; no M2 key does, and the test
  pinning the masked set passes) and the registry alerts of backlog [52] (`ServiceReader.registry()`
  raises, `ServiceReading.registry_error`). Tasks 4 to 13 were rebased onto it: two conflicts, each
  two additions at one place (`CHANGELOG.md` at Task 6, `tests/test_cli_self_check.py` at Task 10,
  both sides kept); Task 11's pass step runs after `read_site` and reads no registry field. Every
  task's gate, battery, GREEN and RED were measured again at the rebased states, and the blocks
  below are generated from those.
- **Found by the lens review of the detailed tasks** (all three changed the built code, not only the
  text): MID M2 let the wait for another speaker's first contact count against a call's timeout
  AND read a not-got-in local timeout as `lost`, so a speaker that never reached ssh, or reached it
  with seconds left, was `lost` against D-5 (D-24, D-25); the set was only ever upserted, so a
  speaker that left the site was probed every minute for good, and its address, once reused, read
  as `hostkey` (D-26); and CP-2's rule judged only lost and slow, which the measured base rate
  barely produces in two days, and never coverage (Q8, D-23 unchanged).
- **The planner's own fix brief** placed `ShellResult` in `domain/shell.py` and `WifiProbe` in
  `application/`; both live in `adapters/speaker/` (`ssh.py`, `wifi_probe.py`). Its retirement
  rule had two gaps the build closed: an `unclear` answer stamps `seen_at`, and rows answered in the
  same record spare each other at a shared address (D-26).

## Decisions (autonomous)

- **D-1 (Task 1):** the cap lives in a new `run_bounded`, not in `run_command`. `run_command` serves
  `install-service`, whose `systemctl` output is bounded by systemd and whose failure costs a
  release; the speaker shell is the only caller that reads a remote, untrusted stream. The caps are
  one `OutputCaps` value, not two parameters: they always travel together, and the gate's
  five-parameter limit held the line.
- **D-2 (M4):** the mask is a step after the fold, beside `withheld`, not a change inside `_arm`
  (design 8.4's wording). The behaviour is the decided one: the streak and the confirm hold run on
  while masked, an alert owed before the mask is not taken back, and the alert falls due on the pass
  the mask ends. The difference: `withheld` already puts off a due alert while keeping its streak
  and hold, with tests; the fold's order of keys no longer decides whether a mask that begins in the
  same pass applies.
- **D-3 (Task 3):** an attempt stopped for printing past the cap (125) counts as one where ssh got
  in: only a session that got in prints that much (ssh's own messages are a few lines). It keeps the
  speaker's clock-repair window like any failed ntpd, so a speaker that floods is not retried every
  pass. Pinned by two test rows in `tests/test_clock_repair_plan.py`.
- **D-4 (M2):** the interface name from `/networkInfo` is used only when the whole value is
  `wlan[0-9]`: `re.fullmatch(r"wlan[0-9]", value, re.ASCII)`, the only constructor of an `Interface`
  newtype parsed at the `/networkInfo` boundary. `re.match` would accept `wlan0;reboot`, and a `$`
  anchor would accept `wlan0\n`. Any other value leaves the speaker out of the set with a warning
  naming the value's length, never the value (it reaches a root shell on the speaker as the last
  word of ssh's argv). The speaker address that reaches `user@<address>` and `ssh-keygen -F` is
  parsed with `ipaddress.ip_address` the same way, so a value starting with `-` never becomes an
  option.
- **D-5 (M2):** a remote `iw` that exits non-zero after ssh got in is `unusable` (link unknown), not
  `lost`: the design's 4.4 names exit 0 as `ok` and leaves this case open; lost must mean the link.
  "Got in" is read from the `===STATION===` marker in stdout, not from the exit status, because ssh
  passes the remote command's status through (a remote 255 is not ssh's 255).
- **D-6 (M4):** the routing guard of design 8.4 (the mask off, with a warning, where a notifier
  carries `unreachable` but mutes `wifi-link`) is kept as designed. It changes the decided rule only
  for a configuration that would otherwise hide a fault from that notifier. The owner may overrule.
- **D-7 (M3):** the report's memory is proven by the maximum RSS of a child process building it over
  1 and over 14 days, not by the `tracemalloc` peak of design 11: `tracemalloc` sees only Python's
  allocator, not SQLite's own C allocations, so a growth on SQLite's side would not show in it.
- **D-8 (M5, Q2 settled 2026-12-18):** stale samples in `self-check` are information plus a log
  warning, never a problem kind, departing from design 12 ("fails when it is older than five
  sample intervals"). A problem kind a site condition can raise (sampling off by mistake, every
  speaker down) makes `install-service` and the sites' automatic upgrade roll a sound release back;
  the report's `NO SAMPLES` subject and the `wifi-link` gaps already tell the owner. Reopen if the
  owner wants a dead sampler to block an upgrade.
- **D-9 (M2, M3):** three rules the design does not state, or states otherwise, added from the lens
  review of 2026-12-18. (a) The daily report is owed only while `[watchdog.wifi] enabled` is true;
  design 9.1's "no samples at all yesterday: the report still goes out" applies to a site that
  samples. Without it every site that does not sample would get a daily `NO SAMPLES` mail and the
  new `state.json` key. (b) An empty delivery record makes the first report owed at the next
  `report_at`, not at once: design 9.1's "sends the report on its first pass after starting" would
  otherwise mail a seven-day report of mostly gaps the minute sampling is first switched on. (c) An
  overrun episode logs one warning at its start and one with its count at its end, not one per
  overrun minute (design 4.1): a site permanently over its minute would log up to 1440 a day.
- **D-10 (Task 2, after the end reviews):** the refusal texts of `[watchdog.ssh] user`,
  `ntp_servers` and `fallback_server` come from one constant and state the rule the validator
  applies (letters, digits, `.` and `-`, starting with a letter or digit, at most 253 characters),
  in commit `8402262`. Task 2's blocks above still show the "not starting with '-'" text as it was
  first built; replaying Task 2 from this plan must take the text from `8402262`, not from the
  blocks.

- **D-11 (Task 6, carried M-7):** `ssh-missing` keeps failing an install, also when only the sampler
  needs ssh. The lesson on new problem kinds is that a kind a SITE condition can raise (a speaker
  down, sampling quiet) must not fail an install, since the 06:15 updater then rolls a sound release
  back. `ssh-missing` is a host condition no speaker raises: it appears when the owner's own
  configuration names an ssh the host lacks, at the owner's own deploy, and a release that cannot
  run what its configuration asks for should not stay installed.
- **D-12 (Task 4):** a remote exit 124, 126 or 127 after ssh got in keeps the clock repair's window,
  as D-3 keeps it for 125: only `RunEnd.TIMED_OUT`, `NOT_STARTABLE` and `NOT_FOUND` (local ends) and
  ssh's 255 mean ssh never got in.
- **D-13 (Task 6):** M2 ships only the `[watchdog.wifi]` keys M2 reads; the report's and the import's
  keys arrive with the milestone that reads them.
- **D-14 (Task 13):** with sampling off nothing opens, checks or creates `watchdog.sqlite`: no sampler,
  no start check, no set store. A site that never samples gets no file, and the start check never
  runs against a file nothing writes.
- **D-15 (Task 6):** one speaker's worst case (`tcp_timeout_s + ssh_timeout_s`) is refused at load
  when it reaches `sample_interval_s` (always) or passes `intervals.pass_deadline_s` (while sampling
  is on), not when it passes `serve_stop_latency_s`, which needs the site's size.
- **D-16 (Task 8):** `StoreFault` and `WifiStoreError` live in `domain/errors.py` beside the state
  file's errors; the adapter translates every `sqlite3.Error` but `ProgrammingError` (a bug, which no
  warning counter may absorb).
- **D-17 (Task 10):** a damaged database is moved to `watchdog.sqlite.corrupt-<epoch>` (the state
  file's naming), its `-wal` and `-shm` keeping their suffix after it and moved first; a second
  damage while a notice waits replaces it, logged. No directory `fsync` after the renames: a crash
  between them leaves the file under its old name, which the next start checks again.
- **D-18 (Task 10):** a never-blocking problem has its own field and label (`Judged.never_blocking`,
  `InstallOutcome.never_blocking`, text `never blocks:`, JSON `never_blocking`), taken from the last
  check made, never mixed into the history lines.
- **D-19 (Task 13):** the sampler's memory is proven in process with `tracemalloc` over a round of 1
  and of 8 flooding speakers, not by a child's RSS as D-7 does for the report: the probe's buffers
  are Python allocations, and SQLite holds one round of a few rows. The test found the buffered
  readers that `run_bounded` now goes without.
- **D-20 (Task 12; amended by D-31):** probes run in waves of `max_parallel` with the stop checked before each wave;
  the samples a stopped round gathered are written (they are measurements); a stopped round skips
  retention.
- **D-21 (Task 11):** site and station passes record the set (both read every speaker), rechecks do
  not. The sixth GET comes from `NetworkSpeakerReader`, a subclass built while sampling is on, not a
  flag argument (`FBT`, `PLR0913`). The set is written inside the pass's state lock, bounded by the
  store's 5 s busy timeout. Amended in the dedicated review (m-2): as design 6 says, a speaker on the
  exclude list is not asked for `/networkInfo`. The reader is given the exclude list and judges it
  after `/info`, on the identity the reading resolves to (`SpeakerReading.resolved`), the one the set
  judges it on, so a speaker the service lists by its address alone is matched by its own name and
  id; the rule is the set's own (`domain.wifi.excludes`: a name as written, a device id in any case,
  as the repair command takes an id). A refused set write is warned about once a wall-clock hour per
  store fault (design 12), by a `WifiSetRecorder` that lives as long as `serve`.
- **D-22 (Task 12):** a `hostkey` sample's error is the shell's whole fix sentence (`ssh-keygen -R
  <address> -f <known_hosts>`), not cut at the 200 characters of ssh's stderr tail: it is our own
  text, bounded by the state directory's path, and a cut command cannot be pasted.
- **D-23 (CP-2):** the comparison rule is fixed before the run: an address is alike when lost and
  slow each disagree on at most 2 plus 5 % of the minutes either side found; a minute the old
  sampler calls lost and the new one "no login" is counted apart. The owner may set another
  threshold before the run, not after it.
- **D-24 (Task 5, lens review I-1):** a call whose time went before ssh could start (the wait for
  another speaker's first contact took it all, or nothing was left) ends `RunEnd.NOT_STARTED`, no
  longer `TIMED_OUT`: classify read that as a timeout of ssh and so as `lost`, though ssh never ran,
  and `lost` must mean the link (D-5, design 4.4: any other local failure is `unusable`). Its exit
  stays 124, the call's own bound having run out as `timeout(1)` reports it, so the clock repair's
  `rc N` text does not change; only `end` tells it apart. The clock repair adds `NOT_STARTED` to the
  ends that never reached the speaker and keep no repair window.
- **D-25 (Tasks 5, 7, 9, lens review I-1):** a call that had to wait for another call's first
  contact (the lock was not free at once) carries `waited_for_first_contact`; if it then ends
  `TIMED_OUT` without getting in, classify reads `unusable`, since this host cut its time short and
  the timeout says nothing about the link. A waiting call that got a quick answer from ssh (255, any
  exit) keeps its normal reading: that end came from the speaker. The probe's error names the wait
  first, and the whole stays within design 4.3's 200 characters (`ERROR_CHARS`): the note stays whole
  and the start of ssh's line is cut, as the shell's own tail cuts it. Only a `hostkey` fix sentence
  may be longer (D-22). Without this, a speaker that waited for another's stalled first contact and got a few
  seconds of ssh was still `lost`, the second half of the reviewed scenario.
- **D-26 (Task 11, lens review I-2):** the set retires a departed speaker. Seen by a pass is a
  speaker the service's device list names, or one that answered a read; a speaker read only at its
  last-known address that did not answer gives no entry. Every entry stamps its row's `seen_at`
  (a new column of the unreleased schema v1, so no migration); `record_wifi_set` then deletes every
  row not seen for `SET_RETIRE_AFTER_S` = 3600 s, and a speaker that answered (Wi-Fi or wired) at an
  address deletes every other speaker's row at that address at once. Why an hour: it spans several
  site passes, so a list that misses a speaker for one pass never drops one that answers, and it
  bounds the minutes a departed speaker is probed (`lost` each) to 60. Why the address rule: a
  row left at an address DHCP gave to another speaker would make the sampler log in there and read
  the other speaker's key as `hostkey`. Two refinements the build needed: an `unclear` answer only
  stamps `seen_at` (else a listed speaker that answers with an unreadable `/networkInfo` would retire
  after an hour), and rows answered in the same record spare each other (the live test puts eight
  speakers on 127.0.0.1). A retired speaker's samples stay until retention ages them out.
- **D-27 (Task 6, lens review M-3; amended by D-30):** self-check looks up the `ssh-keygen` the shell will run
  (`keygen_beside`) wherever it looks up ssh; ssh found without it is `ssh-missing` naming
  `ssh-keygen`, since without it every call is a first contact and all of them run one at a time
  under the process-wide lock, which also feeds D-24 and D-25.
- **D-28 (Task 8, lens review M-4):** every connection sets `journal_size_limit` to `WAL_SIZE_LIMIT`
  = 4 MiB, one default autocheckpoint of 1000 4 KiB pages: `serve` keeps the sampler's connection for
  weeks, and without a limit the `-wal` stays at its high-water mark after a long reader (a
  report, the CP-2 script) held the checkpoint back. Tested by effect, since the pragma is per
  connection: another connection grows the `-wal` past 10 MiB, the store's next write cuts it to at
  most 4 MiB, on a fresh file and a reopened one.
- **D-29 (Task 12, lens review M-8), accepted:** damage found while `serve` runs is not checked
  again until the next start: on the sampler's open connection every round is dropped with one
  warning per wall-clock hour; an open that meets the damage raises `WifiStoreError(DAMAGED)` and
  ends the thread, which `ServeLoop` revives once per site pass, one error line each. No rounds are
  written until `serve` restarts, and the owner's notice (D-17) waits for that restart. Accepted because
  `quick_check` at every revival would read the whole file once per site pass while another
  connection may be writing, and the gaps are visible: M3's daily report shows the missing minutes.
  If the owner wants mid-run damage on a notice of its own, it is a change to the revival, not to
  the store.
- **D-30 (Task 6, final review I-1, amends D-27; decided by the controller):** a missing
  `ssh-keygen` is a self-check problem (part of `ssh-missing`) only while `[watchdog.wifi] enabled`
  is on. With sampling off, whatever the clock repair or `[watchdog.ssh] binary` says, it is logged
  as a warning and is never a problem, so a configuration the release before sampling accepts (a
  path-form `binary` with no `ssh-keygen` beside it, the clock repair live) cannot fail
  `install-service`, which the sites' daily updater would answer with a rollback. D-11's ground (a
  release that cannot run what its configuration asks for) does not hold there: at run time the
  clock repair is `serve`'s only ssh while sampling is off and sets one speaker at a time, so its
  call finds the first-contact lock free, takes it without waiting and gives ssh the whole
  `ssh_timeout_s`; the only cost is one failed start of the missing `ssh-keygen` per call. Pinned
  by `test_without_ssh_keygen_the_clock_repair_alone_runs_each_ssh_with_its_whole_timeout`. The
  `ssh-missing` message names Wi-Fi sampling only, since only the sampler's probes, which run side
  by side, pay for the serialised calls. Task 6's blocks above still show the self-check as first
  built, a missing `ssh-keygen` a problem whatever needs ssh; the note under Task 6's heading gives
  the text as it stands. Replaying Task 6 from this plan must take `self_check.py`, its test and the
  battery arm from `f0116a8`, and Task 12's round error line from `f0116a8` too (its M-2: the line
  passes through `without_url_secrets(describe_exception(...))`), not from the blocks.
- **D-31 (Task 12, dedicated performance review m-2, amends D-20; decided by the controller):** probes
  run on one pool of `max_parallel` workers for the round, each worker taking the next speaker as
  its probe ends, instead of waves. With waves, one stalled speaker held its whole wave and every
  later wave for up to `tcp_timeout_s + ssh_timeout_s`; on the pool it holds one worker. Every
  probe checks the stop as it is about to start and returns no sample once it is set, so a stop
  still waits for the probes already running only, and a round still takes at most
  `ceil(speakers / max_parallel)` worst cases, the waves' own bound, within its deadline. The
  samples keep the set's order. Pinned by
  `test_two_stalled_probes_among_more_than_the_cap_do_not_hold_the_others_back` (six speakers, three
  workers, two stalled: the other four end within 1 s, RED on the waves) and
  `test_a_stop_while_probes_stall_waits_only_for_the_running_ones_and_starts_none_queued` (the stop
  ends within 1 s of the running probes' release, no queued probe starts). The same review's m-1:
  `device_ids` reads the speakers by a skip scan of the primary key (one index search per id)
  instead of `SELECT DISTINCT`, which walked the whole table once an hour; the answer is pinned
  equal to `DISTINCT`'s.
- **D-32 (Task 8, failure-modes review m-2; decided by the fixer):** a writer's open asks for
  `journal_mode=WAL` again every 10 ms while SQLite answers it busy, until the connection's own
  busy timeout has passed since the first ask (`_enter_wal`). Two connections creating one new file
  at once (`serve`'s first start: the sampler's open and the first site pass's set write) both
  switch it to WAL, and SQLite answers one of them busy at once, without its busy handler, so
  design 7.1's 5 s `busy_timeout` never applied: about one such pair in two hundred failed (measured
  2 to 9 in 1000 two-process trials), ending the sampler thread until the next site pass or leaving
  the set unwritten for a pass. Asked again, the loser finds the file in WAL. Chosen over
  serialising the creation under a lock: a lock file is a second file in the state directory with
  its own mode, and every other writer (the migration's second opener, a later import) would have
  to take it too, while the retry keeps the bound every caller already has and touches nothing but
  the one statement SQLite answers without waiting. Every other statement of the open still waits
  through the busy handler, so an open that waited out the timeout is not retried. Pinned by
  `test_two_processes_creating_one_new_file_at_once_both_open_it`: two real processes, 1000 new
  files, 0 failures (RED on a single ask). The same review's m-1: a whole-number reading past
  SQLite's signed 64-bit INTEGER (a speaker printing a counter no driver keeps) is stored NULL in
  its sample, named in `RoundWritten.unstored`, and warned about once per speaker, reading and
  local day; before, sqlite3's `OverflowError` rolled back the whole round, every speaker's rows.
- **D-33 (Tasks 11 and 12, failure-modes review m-3; decided by the fixer):** two readings of time
  no longer take a wall-clock step for something else. (a) Whether a round overran is read from its
  duration on the monotonic clock (`SamplerPorts.monotonic`): the minutes up to where that duration
  took the round count as overrun, and the minutes the wall clock jumped beyond it are a forward
  step's gaps, left silently, as a step during the wait leaves them (design 12, "a jump forward
  leaves a gap"). The overrun warning named a slow round for a clock step; a warning of its own for
  the step was not added, since the step during the wait has none and two paths would then say
  different things about one event. (b) A row of the set is retired once it is unseen for
  `SET_RETIRE_AFTER_S` AND `SET_RETIRE_AFTER_PASSES` = 2 passes in a row missed it
  (`wifi_speaker.unseen_passes`, a new column of the unreleased schema v1, so no migration). With
  time alone, a wall clock stepped forward past the hour between two passes retired every speaker
  that one pass missed, D-26's "several passes" margin gone. Time AND passes rather than passes
  alone: the store does not know `site_pass_s`, and at its default the hour already spans six
  passes, so there the count decides only after such a step; at a `site_pass_s` over an hour two
  passes last longer than the hour, and the count decides every retirement. The test of D-26's three cases now records two
  unseen passes before the hour (`test_a_row_two_passes_and_over_an_hour_did_not_see_is_retired`),
  since one record after 3601 s is exactly the case this rule keeps. The same review's m-4: the
  set's refused-interface and unusable-address warnings come once per speaker and local day
  (`DailyCap`, the sampler's host-key cap made one type, now shared by both), so
  `wifi_set_entries` returns its notes beside the entries (`JudgedSet`) and logs nothing itself.
- **D-34 (Task 5, failure-modes review I-1, amends design 4.4; decided by the owner):** a probe
  whose ssh exits 255 with ssh's own refusal line, "ssh: connect to host <address> port <n>:
  Connection refused" or "<user>@<address>: Permission denied (<methods>).", is stored as
  `ssh_outcome = refused`, a "no login" outcome like `hostkey`: not link-informative, so a gap for
  the `wifi-link` rule, never lost. Owner decision "No login, warn daily" (EXECUTION-USER-REVIEW.md,
  2026-12-20 04:27): design 4.4 pinned every ssh 255 without getting in as lost, so a speaker with
  ssh disabled, or refusing the login, read as a lost link every minute (`reachable = 1`, no
  warning) and would raise a false `wifi-link` alert in M4. The sampler warns once per speaker and
  local day, naming it: "ssh refused: enable ssh on it or add it to [watchdog.wifi] exclude". The
  speaker shell matches the two lines whole (anchored, multi-line) in all of stderr, as the host-key
  refusal is read from stderr there (`ShellResult.login_refused`, `ShellResult.refusal`); the words
  alone can come from a remote command's stderr, and only ssh's own 255 without the marker counts.
  A connection timeout, an unreachable network, a reset and a host that does not answer stay lost
  (`test_real_ssh_to_a_host_that_does_not_answer_stays_lost`). `classify` takes one
  `SshRefusal | None` (`HOST_KEY`, `LOGIN`) in place of `host_key_changed`, so a host-key refusal
  beside a refused-login line cannot read as both. The schema v1 CHECK list gains 'refused' in
  place (unreleased, no migration), still pinned to `SshOutcome`. Consequence the owner accepted:
  a speaker whose sshd briefly refuses (a restart) shows a gap instead of a lost minute, so CP-2's
  lost counts can come out slightly lower than the old sampler's.

## Self-review record

Run against the design (sections 0 to 16) after the plan was written.

1. **Spec coverage:** every design section maps to a milestone (1-3 to M1/M2, 4-7 to M2, 8 to M4,
   9 to M3, 10 to M1 to M4, 11 to each milestone's memory line, 12 to M2/M5, 13 to Elephants and
   the questions, 14 to M5/CP-3, 15 to each milestone's verification, 16 to Global Constraints and
   the milestones). M2 to M5 carry no tasks by design (detail stops at CP-1).
2. **Placeholders:** none in Tasks 1 to 3; every code step is a generated block.
3. **Type consistency:** the names in MID M1 and each task's Interfaces were read off the built
   commits (`git show`), not written from memory.
4. **Absence checks:** Task 2's STOP grep matches whole words (`-w`) in `.py` and `.toml` files
   only (unfiltered, it also reports the `__pycache__` binaries); against the Task 2 tree it prints
   the three lines it names, and with the old read planted back in `self_check.py`
   (`settings.repair.clock.ssh_binary`) it prints that line as a fourth.
5. **Observable pass criteria:** each step's expected output is the line the tool prints
   (`14 passed`, `KILLED`, the bmk JSON line).
6. **Quoted user decisions:** decision 3 ("move and refuse") is Task 2; its clause "a message naming
   the new place" is asserted as the exact sentence per key.
7. **Memory bound:** `run_bounded` holds at most its caps plus one read; the test measures peak at 1
   MiB and 64 MiB of output and asserts both within half a cap of each other and under two caps
   above a quiet child. Time: a 16 MiB flood stops at the cap under 5 s with a 30 s timeout. M2 to
   M5 state what each holds; M3's proof measures RSS because SQLite allocates outside Python.
8. **Each task stands on its own:** each task's state was gated alone (the build record).
9. **Run the plan's code:** see the build and replay record.
10. **Platforms:** CI is `ubuntu-latest` only; the tests that start programs carry `os_linux`.
11. **Code against MID:** MID M1 was written from the built code.
12. **Tests that can show what they claim:** each task's assertion-level RED is its battery; the
    Task 2 RED was also run as written (`10 failed, 6 passed`).
13. **Text replaced by a pointer:** CONFIG.md's two clock rows moved whole into the new
    `[watchdog.ssh]` section, with the injection rule for `user`.
14. **Refusals that must fire:** the moved-key refusal's tests fail on the Task 1 state (they load
    the old keys without a refusal), shown in Step 2.
15. **Changelog:** Tasks 2 and 3 write their entries under `[Unreleased]`; M5 ends with the
    feature's own entries.

### M2 (Tasks 4 to 14)

Run against the design (sections 3 to 7, 11, 12, 15) and MID M2 after the tasks were written.

1. **Spec coverage:** design 3 (settings) Task 6; 4.1 to 4.4 (grid, pool, sample, outcomes) Tasks 7,
   9, 12; 5.1 to 5.3 (shell, first contact, host key) Tasks 4, 5, 12; 6 (`/networkInfo`, the set)
   Task 11; 7.1 to 7.6 (file, schema, migrations, newer file, retention, damage) Tasks 8, 10, 12, 13;
   11 (memory) Tasks 12 and 13; 12 (clock steps, collisions, full disk, damage) Tasks 8, 10, 12; 15
   (verification) each task's battery. The report, `wifi-link`, the import and the self-check sample
   lines are M3 to M5 by the HIGH plan.
2. **Placeholders:** none; every code step is a generated block, every expected output the line the
   tool printed at the built state.
3. **Type consistency:** each task's "Produces" is read off its commit's `__all__` with `ast`, and
   each "Consumes" names only what an earlier task's "Produces" lists; MID M2 was rewritten from the
   built code.
4. **Absence checks:** none prescribed (no task removes a name a grep must not find).
5. **Observable pass criteria:** CP-2's checks name what the build records: the file and its mode,
   a row count growing by the set's size each minute, and six exact journal lines taken from
   `sampler.py`, `wifi_set.py` and `serve.py`.
6. **Quoted user decisions:** Q1 (side-by-side run: CP-2 steps 1 to 5, "sampling switchable per
   site" is `enabled` per site's configuration, "comparable output" is the script keyed by address
   and minute); Q3 (one release with M1: Task 14 Step 3); Q5 (site cooldown) is M4's; P-1 (mute
   guard) M4's; P-2 (report due only while sampling is on) M3's, consistent with D-14.
7. **Memory bound:** caller-sized inputs and what each holds: a round (one `Sample` per Wi-Fi
   speaker, at most `max_parallel` probes of at most 80 KiB plus one copy each; measured at 1 and 8
   flooding speakers, Task 13); a speaker's output (cut at the caps, Task 4's `run_bounded`, now
   unbuffered); `/networkInfo` (the capped body reader); the set (one entry per speaker read);
   `wifi_speakers` (one row per Wi-Fi speaker; unparsable rows counted, not kept; a departed
   speaker's row retired within `SET_RETIRE_AFTER_S`, D-26); the `-wal` on disk (cut back to
   `WAL_SIZE_LIMIT`, D-28); the host-key
   warning memory (today's speakers only); the comparison script (the old log's minutes in the
   window, one small tuple each; the database streamed). Time: a flood stops at the cap; a stop waits
   one wave.
8. **Each task stands on its own:** each task's state was gated alone (build record).
9. **Run the plan's code:** see the build and replay record.
10. **Platforms:** CI is `ubuntu-latest` only; the tests that start programs or open sockets carry
    `os_linux`.
11. **Code against MID:** MID M2 was rewritten from the built code; where the earlier MID differed,
    "False premises" says so.
12. **Tests that can show what they claim:** each task's assertion-level RED is its battery (149
    arms); order and state constraints use observable doubles (the first-contact test records start
    and end per call; the stop test records which probes started; the grid tests read each wait).
13. **Text replaced by a pointer:** none.
14. **Refusals that must fire:** the load refusals of Task 6 fail at Task 5's state (`55 failed`); the
    newer-schema refusal is tested against a real version-2 file (Tasks 8 and 13).
15. **Changelog:** Tasks 4, 5, 6, 10, 11 and 13 write their entries under `[Unreleased]`; Task 13's
    states what a site with `enabled = true` and one with `false` get.
16. **Lens review of the detailed tasks** (three Important, eight Minor findings): the two that
    broke a rule the plan states were fixed in the code and the tasks rebuilt (I-1: D-24, D-25; I-2:
    D-26); the one that changes the pre-registered CP-2 rule went to the owner (Q8); of the Minor
    ones, the plan now obeys itself on the CP-2 interpreter (measured), the journal check, the
    `ssh-keygen` lookup (D-27), the `-wal` limit (D-28), Q6, the pause between tasks, the first
    rounds before the set exists, and mid-run damage (D-29, accepted).

## Build and replay record

- Built in a scratch clone of `29b95f6` (`git clone --no-local`), one commit per task:
  Task 1 `10ab203`, Task 2 `bc6406e`, Task 3 `638a89d`.
- `make test` at each of the three states: `{"result":"pass","stages":6,"scripts":15}`, about 3
  minutes each.
- Batteries, run with the tests of the same state: Task 1 six arms, Task 2 eight arms, Task 3 seven
  arms, every arm `KILLED`, baselines green first and last.
- RED as written: Task 2's Step 2 on the Task 1 state gave `10 failed, 6 passed`; Task 1's and Task
  3's give the import errors named in their Step 2.
- Replay: the script `replay.py` (scratch) cut each task's "Create", "Replace" and "Patch" blocks out of this file, applied them in order onto a fresh clone at `29b95f6`, and compared the tree with the built commit after each task: identical for Tasks 1, 2 and 3. Control: the same replay of a copy of this plan with one line changed inside Task 1's patch (`OVER_CAP = 126`) reported `process.py | 2 +-` against each commit.

### M2 (Tasks 4 to 13)

- Built in a scratch clone of `3bc535e` (`git clone --no-local`), one commit per task. Tasks 10 to
  12 were built in parallel from Task 9 and linearised (two conflicts, in `CHANGELOG.md` and
  `ServePorts`' field list, both sides kept); Task 10's install-label fix was folded into Task 10.
  Every state was gated there and every battery run there.
- Rebased onto `origin/main` at `c5ed4c1` (see "False premises"), the branch `plan31m2/m2d-onorigin2`:
  Task 4 `ad3c7d5`, Task 5 `7336332`, Task 6 `1e8a8f8`, Task 7 `5aea414`, Task 8 `d4e38d7`, Task 9
  `4ca417a`, Task 10 `ca3ce39`, Task 11 `42a5b39`, Task 12 `09e922a`, Task 13 `9caf643`.
- Rebuilt after the lens review (D-24 to D-28), the branch `plan31m2/m2fix` on the same Task 4:
  Task 5 `d9b9ac1`, Task 6 `83a22e0`, Task 7 `2c1e4f7`, Task 8 `d13ee46`, Task 9 `b08591e` (each fix
  folded into its task's commit), then Task 10 `c8a1bff`, Task 11 `e90bb89` (with D-26 folded in),
  Task 12 `02ad2f7` and Task 13 `a05d421` replayed on them (three conflicts, each two additions at
  one place: `CHANGELOG.md` at Task 10, the probe's error line at Task 12, the store's docstring and
  `__all__` at Task 13, both sides kept). The blocks below are generated from this branch.
- `make test` at each state of `plan31m2/m2fix`: `{"result":"pass","stages":6,"scripts":15}`; at the
  last one with this plan in the tree too.
- Batteries, each run at its own state of `plan31m2/m2fix`: Task 4 14 arms, Task 5 12, Task 6 9,
  Task 7 12, Task 8 31, Task 9 8, Task 10 21, Task 11 15, Task 12 14, Task 13 13: 149 arms, every
  one `KILLED` with pytest's exit 1 (an assertion), baselines green first and last.
- GREEN and RED as written (Steps 2 and 4) were run at each state of `plan31m2/m2fix` and its
  parent with the task's test files applied; the counts with names stubbed are the builders',
  measured at `3bc535e`.
- Replay: `replay_m2.py` (scratch) cut each task's "Create" and "Patch" blocks out of this file,
  applied them in order onto a fresh worktree at `c5ed4c1`, and compared the tree with the commit of
  `plan31m2/m2fix` after each task: identical for Tasks 4 to 13. Control: the same replay of a copy
  with one character changed inside Task 9's `wifi_probe.py` (in `_WAITED_NOTE`) reported Task 9
  `1 file changed, 1 insertion(+), 1 deletion(-)` and every other task identical.
- CP-2's comparison script: four tests green and a battery of four arms, every one killed.

## Questions for the owner

Each changes what M2 or the cut-over builds. Q1, Q3 and Q5 are the owner's, asked one at a time at
CP-1 with upsides, downsides and the recommendation below; answered there: Q1 yes (two days), Q3
with M2 in one release, Q5 the cooldown wins. Q6 and Q7 come from M2's tasks and Q8 from their
lens review: Q6 is settled by Q3, Q7 is asked at CP-2 and Q8 before its run. Q2 and Q4 were
settled on 2026-12-18 without asking, each by a rule the owner had already stated; the decision log
of the main checkout records the reasons, and either is reopened on the owner's word.

- **Q1. A side-by-side run before the cut-over?** After M2, run the new sampler for two days beside
  the old one at the site that samples today, and compare lost and slow minute by minute. Upside:
  the cut-over deletes the old sampler only after the new one is shown to count alike. Downside:
  each Wi-Fi speaker gets two ssh logins a minute for two days, and both start on the full minute.
  Recommended: yes, two days.
- **Q2. Stale samples in `self-check`: fail, or information?** SETTLED 2026-12-18: information
  plus a log warning, recorded as D-8 and built in M5. Design 12 makes `self-check` fail
  when the newest sample is older than five intervals. Upside: a dead sampler is caught by the
  check every deploy runs. Downside: a failing `self-check` makes `install-service` and the sites'
  automatic upgrade roll a release back, the reason the 0.3.1 presence history was made
  information only. Recommended: information plus a log warning, since the report's subject
  (`NO SAMPLES`) and the `wifi-link` gaps already tell the owner.
- **Q3. Release M1 alone, or with M2?** M1 refuses the two old ssh keys. Upside of alone: the capped
  ssh reaches the live clock repair early, in a small release. Downside: a config break shipped to
  every site the next morning for no feature of its own, and a second release with M2. Recommended:
  merge M1 to `main` without a release, and release with M2, after the CP-1 check of each site's
  configuration for the two keys.
- **Q4. The committed design names private hosts and rooms.** SETTLED 2026-12-18: redacted in
  place (`406fe30`, host and room names are placeholders), before the M1 merge. Merging any
  milestone publishes it.
  Upside of redacting it in place (placeholders for hosts, rooms and quoted host names; the
  verbatim quotes stay in the git-ignored decision log): the spec stays public beside the code.
  Upside of renaming it to a git-ignored `.local.md`, as the [140] design was: nothing private
  leaves the machine, but public readers lose the spec. Recommended: redact in place before the M1
  merge.
- **Q5. Site scope: does the site cooldown win over "follows at once"?** In site scope (one
  `unreachable` alert for all speakers, one cooldown), a speaker whose mask ends while the site key
  is cooling down from another speaker's alert waits for that cooldown (up to 6 h). Upside: one
  site alert per cooldown, which is what site scope means. Downside: the decided "the unreachable
  mail follows at once" does not hold then (design 13.2). Recommended: the cooldown wins, as
  designed.
- **Q6. How does M2 reach the sampling site for CP-2?** SETTLED 2026-12-20 by CP-1's Q3, "Merge to
  main, release with M2" (CP-2 step 1 follows it). The question as it was put: a release before M2
  refuses `[watchdog.wifi]` (exit 78), so the switch waits for a release that knows it. Upside of
  releasing M1 and M2 together after the merge (as Q3 decided), sampling off by default: the site
  gets M2 the normal way and no site changes until its owner switches sampling on. Downside: every
  site gets the release the next morning, before the side-by-side run has shown anything (with
  sampling off nothing of M2 runs there but the typed ssh results and the first-contact lock of the
  clock repair). Upside of installing the branch build by hand at that one site: nothing reaches the
  other sites before CP-2. Downside: the next 06:15 update may replace a hand-installed build with
  the latest release, which does not know the table (unverified: it depends on how the updater
  compares versions), so sampling would have to be switched off first or that update fails.
  Recommended: release M1 and M2 together after the merge, then switch on at that site.
- **Q7. After CP-2, does sampling stay on until the cut-over?** Upside of leaving it on: M3 is built
  against real samples, and the cut-over finds a populated database. Downside: two ssh logins a
  minute per Wi-Fi speaker continue until CP-3. Recommended: leave it on.
  **Answered 2026-12-21: switch it off** after the two days, on again at the cut-over.
- **Q8. Does CP-2's comparison rule (D-23) stay as it is? Asked before the CP-2 run starts.** The
  rule judges only lost and slow. The measured base rate (design section 2: 6 lost samples in 60894,
  three speakers, two weeks, about one in 10000 minutes; slow was not counted there) expects about
  0.3 lost minutes per address in the two days, so with 2 plus 5 % allowed every address is alike
  whatever the new sampler does, and the rule does not look at coverage: a new sampler that writes
  every other minute, or marks most minutes "no login", passes, and M3 and the cut-over would rest on
  a comparison that asserted nothing.
  (a) **Keep D-23.** Upside: nothing changes, the run starts once M2 is installed there. Downside:
  as above, alike is near certain and says little.
  (b) **Add a coverage floor and an "inconclusive" outcome:** per address the new side holds at
  least 99 % of the grid minutes the old log holds and at most 5 "no login" minutes, and an address
  with fewer than 5 lost-or-slow minutes on both sides together is "inconclusive" (not alike: the run
  is extended or judged by hand). Upside: gaps and local failures fail, and a quiet run says it was
  quiet. Downside: at the measured rate nearly every address is inconclusive after two days (5
  events would take weeks), so the run ends in an extension or a judgement by hand anyway; the
  script gains two rules and their arms.
  (c) **Add per-minute checks of the fields that have data every minute,** with (b)'s coverage floor
  but without its inconclusive outcome: on at least 99 % of the minutes both sides hold, `reachable`,
  `connected`, BSSID and frequency agree and the signal agrees within 6 dB (the two logins are
  seconds apart). Upside: about 2880 comparisons per address in two days, so the new sampler's
  parsing, interface choice and timing are checked against the old one's on every minute, not on
  0.3 events. Downside: the 6 dB is a guess (the jitter of two readings seconds apart was never
  measured), a disagreement can be timing rather than a defect, and the script gains the most code,
  tests and arms before the run.
  Recommended: (c), because only fields that have a value every minute can tell a working sampler
  from a broken one in two days at this base rate; D-23's lost and slow rule stays beside it.
  **Answered 2026-12-21: (c), with 8 dB instead of 6.** Measured on 14 days of the old log, readings
  a minute apart differ by more than 6 dB on up to 1.11 % of a speaker's minutes and by more than
  8 dB on up to 0.33 %; readings 1 to 40 seconds apart (45 per speaker) never differed by more than 6 dB.
