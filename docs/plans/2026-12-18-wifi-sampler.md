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
M5 adds the one-time import, the self-check lines, the docs and the cut-over description.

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
  while planning" and "Build and replay record") and then rebased onto `b07cca3`.
- The owner's earlier answers on [31] live in the git-ignored decision log of the main checkout.
  They are referred to by date here, not quoted: some name private hosts.

## Global Constraints

Each floor names what sets it.

- Python floor 3.15: `requires-python = ">=3.15"` and ruff `target-version = "py315"` in
  `pyproject.toml` at `87fcac9`.
- SQLite floor 3.30 (window functions and `FILTER`), set by the design section 7.1; the store's
  open refuses an older library by name (M2). The version the deployed interpreter links is not
  measured yet: a CP-1 read-only check.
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

HIGH and MID cover all five milestones. DETAILED covers milestone M1 (Tasks 1 to 3) and stops at
checkpoint CP-1. Milestones M2 to M5 get their tasks once CP-1 is decided: M2's shape depends on
three of the owner's answers below (Q1 to Q3) and on read-only facts from the sites that nobody has
measured yet (CP-1 facts). Task-level code written before them would be a stale brief.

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
  - **CP-2 (after M2):** if Q1 says so, the parallel run at the sampling site, then a
    minute-by-minute comparison of lost and slow against the old log; M3 starts on its result.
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

### M2: sampling (to be detailed after CP-1)

- **Settings** `WifiSettings` at `[watchdog.wifi]` in `68-watchdog-reachability.toml`: `enabled`,
  `exclude`, `sample_interval_s` (30..3600, a divisor of 3600), `tcp_timeout_s`, `ssh_timeout_s`,
  `max_parallel`, `retention_days`, `link_back_samples`, `report_at`, `report_days`
  (<= `retention_days`), `import_jsonl`. Refused at load: `tcp_timeout_s + ssh_timeout_s >=
  sample_interval_s`; `link_back_samples > 3600 / sample_interval_s`. The `known_hosts` path check
  and the ssh program lookup (`self-check`'s `ssh-missing`) apply while sampling is on as well as
  while the clock repair is live; the lookup's message names what needs ssh (the sampler, the clock
  repair, or both). Whether `ssh-missing` fails an install is decided with M2's tasks against
  `install_verdict`'s rule of 0.3.2 (today it fails, as every kind outside `HISTORY_KINDS` does).
  Test: sampling on, clock repair off, no ssh on `PATH` -> `ssh-missing` naming the sampler; both
  off -> no such problem.
- **Domain** `domain/wifi.py`: `SshOutcome` (`ok`, `lost`, `hostkey`, `unusable`) and
  `classify(returncode, *, host_key_changed, got_in)`. `got_in` is whether stdout holds the
  `===STATION===` marker line: only a session that got in prints it, and ssh passes the remote
  command's own exit status through, so a remote `iw` exiting 255 would otherwise read as lost.
  Got in: 0 ok, any other status unusable (decision D-5). Not got in: a changed key hostkey; 255 and
  124 lost; 125, 126, 127, 0 and any other status unusable. Tests: a stand-in ssh printing the
  marker and exiting 255 -> unusable; exiting 255 without it -> lost. `Interface`, a newtype whose
  only constructor parses a value accepted by `re.fullmatch(r"wlan[0-9]", value, re.ASCII)` (D-4);
  `SpeakerAddress`, whose only constructor parses with `ipaddress.ip_address`. Tests: `wlan0` and
  `wlan9` accepted; `wlan0;reboot`, `wlan0\n`, `wlan10`, `eth0`, `WLAN0` and an empty value
  refused; a mutation arm replacing `fullmatch` by `match` turns a test red; `192.0.2.5` accepted,
  `-oProxyCommand=x`, `192.0.2.5\n` and ` 192.0.2.5` refused. `Sample` (the design's table 4.3),
  `parse_iw_link`, `parse_station_dump`, `link_key(bssid, freq_mhz)`, all pure text.
- **Store** `adapters/store/sqlite.py`: `WatchdogDb.open(path, *, read_only)` with the design's
  pragmas, version floor and `MIGRATIONS`; schema v1 as design 7.2; `write_round(samples)` (one
  transaction, `INSERT OR IGNORE`, one warning per collision run), `prune(device_id, before)` then
  `PRAGMA incremental_vacuum`, `wifi_speakers()` and `record_wifi_set(...)`. A file of a newer
  version is left alone and sampling stays off for the run. Ports in `application/ports.py`:
  `SampleSink`, `WifiSetStore`.
  - Connections: each thread opens its own. Readers are opened with `autocommit=True`, so no
    transaction stays open between queries (a reader left inside one keeps its snapshot: it never
    sees new samples and the WAL cannot checkpoint). A writer runs each round in `BEGIN IMMEDIATE`,
    so `busy_timeout` applies to taking the write lock (a deferred read-then-write can return BUSY
    at once). Test: a reader that read once sees a row another connection committed after that
    read; a mutation arm opening the reader with `autocommit=False` turns it red.
  - Files: `watchdog.sqlite`, its `-wal` and its `-shm` are mode 0600 (design 7.1). Test: after the
    first round under a umask of 0022 all three stat as 0600.
  - Damage at start: `quick_check` at `serve` start; a damaged file and its `-wal`/`-shm` are moved
    aside as `watchdog.sqlite.corrupt-<UTC>` and a new one is created. The owner is told through a
    notice slot of its own, `StoredState.db_corrupt_notice` (`state.json` key `db_corrupt_notice`,
    left out while empty and removed once delivered, as `corrupt_notice` is), carried by the
    existing `corrupt_state` switch, worded for the database (the text, the `moved_to` path and the
    `self-check` message name the database, not the state file), with its own problem kind
    `db-corrupt-not-reported`. `install_verdict` never fails an install over that kind: a rollback
    cannot repair the database (the [56] class). The key widens Elephants 6's rollback hazard only
    while such a notice waits. Tests: `state.json` and `watchdog.sqlite` both damaged at one start
    -> two notices, each naming its own file; the database damaged at the first start after an
    upgrade, its notice undelivered (a failing notifier) -> `install-service` verifies, no
    rollback; a mutation arm leaving the kind to the default verdict turns that test red.
  - Damage while `serve` runs (an insert or a read raising `sqlite3.DatabaseError` that is neither
    busy nor a full disk): the round is dropped with a warning at most once an hour, sampling tries
    again each minute, and the file is checked and moved aside at the next start only. Test: the
    file overwritten under a running sampler -> rounds dropped, one warning per stepped hour, the
    passes unaffected.
  - Warning caps: a full disk (a refused insert) drops the round with a warning at most once an hour
    (design 12); a changed host key logs one warning per speaker and local day (design 5.3). Tests:
    the fault held while the stepped clock crosses two hours (two warnings) and two local days (two
    warnings per speaker).
- **Probe** `adapters/speaker/wifi_probe.py`: TCP connect to 8090 within `tcp_timeout_s`, then one
  `SpeakerShell.run` of `iw dev <if> link; echo ===STATION===; iw dev <if> station dump` within
  `ssh_timeout_s`. `<if>` is an `Interface` and the address a `SpeakerAddress`: the probe, the
  first-contact lock and `ssh-keygen -F` take no other type. First contact serialised: an address
  not yet in `known_hosts` (`ssh-keygen -F <address> -f <known_hosts>`, cached per process) is
  probed under one process-wide lock kept in `adapters/speaker/ssh.py`, which the clock repair
  shares. Any `hostkey` outcome for an address drops its cache entry, so the first contact after
  the owner ran the printed `ssh-keygen -R` runs under the lock again. Test: an address known, a
  `hostkey` outcome, its key removed from the file -> the next probe of it takes the lock. A
  sample's `error` is filled only for an outcome other than ok, and only from ssh's stderr (one
  line, at most 200 characters; `ShellResult` gains a `stderr_tail` for it), never from stdout,
  which holds the SSID and BSSID. Test: a stand-in ssh printing an SSID on stdout, nothing on
  stderr, exiting 1 -> the stored `error` holds no SSID.
- **`/networkInfo`** `adapters/speaker/parse.py` `parse_network_info` (lxml, the capped body
  reader) and a sixth GET in `HttpSpeakerReader` only while sampling is on. Its failure leaves the
  reading's `reachable` and every other field as the five reads made them. Fixtures: one Wi-Fi and
  one wired capture, MACs in `F0F0`, addresses 192.0.2.x, SSID a placeholder; the redaction gate
  learns `ssid="..."` attributes and text fixtures first.
- **Set** an application step after the pass's read writes `wifi_speaker` rows: Wi-Fi when the
  active interface parses as an `Interface` and is `NETWORK_WIFI_CONNECTED`; wired marks `wifi = 0`; a speaker
  that did not answer keeps its row, its address refreshed from the device list (decided Q4).
- **Sampler** `application/sampler.py`: a daemon thread started by `ServeLoop` after the start
  message and stopped with the stop signal. Waits on the monotonic clock for the next wall-clock
  grid minute; a round reads the set, probes on a `ThreadPoolExecutor(max_parallel)`, writes one
  transaction with `ts` = the grid minute; an overrun skips to the next minute, and an overrun
  episode logs one warning when it starts and one when a round fits again, naming the minutes
  skipped (D-9); any `Exception` in a round is logged and the next round runs; a dead thread is
  restarted at most once per site pass. Retention once an hour. Test: five overrunning rounds in a
  row, then one that fits -> two warnings, the second naming 5. Stop: the stop signal sets the
  sampler's flag and calls `executor.shutdown(wait=True, cancel_futures=True)`, so probes of later
  waves never start (without `cancel_futures` the executor's workers run every queued probe, also
  at interpreter exit). A stop therefore waits for one wave, bounded by one speaker's worst case
  (`tcp_timeout_s + ssh_timeout_s`), which is checked below `serve_stop_latency_s` at load. Test:
  three waves (`max_parallel` 1, three speakers, a sleeping stand-in ssh) stopped during the first
  -> the stop returns within one speaker's worst case and no second-wave probe starts; a mutation
  arm dropping `cancel_futures` turns it red.
- **Memory:** per round one `Sample` per speaker plus at most `OutputCaps` per running probe,
  `max_parallel` at once; the write holds one round. Test: a round of 8 speakers whose stand-in ssh
  floods 16 MiB keeps peak RSS of the child flat against a round of 1.
- **Verification:** real `sqlite3` in `tmp_path`, a real listening socket and a closed port, stand-in
  `ssh` programs, the stepped monotonic clock of `adapters/memory/serve.py`; batteries per design 15.

### M3: the daily report (to be detailed after CP-2)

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

## Questions for the owner

Each changes what M2 or the cut-over builds. Q1, Q3 and Q5 are the owner's, asked one at a time at
CP-1 with upsides, downsides and the recommendation below. Q2 and Q4 were settled on 2026-12-18
without asking, each by a rule the owner had already stated; the decision log of the main checkout
records the reasons, and either is reopened on the owner's word.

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
